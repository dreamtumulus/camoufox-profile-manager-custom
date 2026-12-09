# -*- coding: utf-8 -*-
"""Read-only current proxy occupancy exporter (no panel/API dependencies).

once             scan and atomically save locally, NEVER sends by default
once --push      explicitly send only if enabled, pinned endpoint and token configured
run              optional foreground 15s scans / changed-content sends / 300s heartbeat
resume           explicitly clear durable pause; does not scan or send

Machine-only config: config/proxy_occupancy.json (gitignored). Never log config,
URLs, exception text, group names, identity names, HTTP bodies or credentials.
A missing group.txt means ungrouped (identity_store.set_group convention);
other group read errors fail the whole scan. Skip only .deleting-* tombstones,
as identity_store.list/delete_identity do. No identities are ever written.
"""
from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import math
import os
import re
import ssl
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import (Request, build_opener, HTTPRedirectHandler,
                            HTTPErrorProcessor, HTTPSHandler, ProxyHandler)

PROJECT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT / 'config' / 'proxy_occupancy.json'
LAST_PATH = PROJECT / 'logs' / 'proxy_occupancy_last.json'
STATE_PATH = PROJECT / 'logs' / 'proxy_occupancy_state.json'
DEFAULT_IDENTITIES = PROJECT / 'identities'
GROUP_FILTER = '操作台'
MAX_BODY = 2 * 1024 * 1024
SNAPSHOT_PATH = '/proxies/api/snapshot/'
PERMANENT_HTTP = {400, 401, 403, 413, 415}
DEFAULT_CONFIG = dict(url='', expected_endpoint='', token='', enabled=False,
                      scan_interval_seconds=15, heartbeat_seconds=300,
                      identities_root='')


class SafeError(Exception):
    """Only constant codes and numeric counts may cross logging boundaries."""
    def __init__(self, code: str, *, status: int | None = None, permanent=False):
        super().__init__(code)
        self.code, self.status, self.permanent = code, status, permanent


class ScanError(SafeError):
    def __init__(self, counts):
        super().__init__('scan_failed')
        self.counts = dict(counts)


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding='utf-8-sig'))
            if not isinstance(data, dict):
                raise ValueError
            cfg.update(data)
        if type(cfg['enabled']) is not bool:
            raise ValueError
        for name in ('url', 'expected_endpoint', 'token', 'identities_root'):
            if not isinstance(cfg[name], str):
                raise ValueError
        for name, minimum in (('scan_interval_seconds', 15), ('heartbeat_seconds', 300)):
            if type(cfg[name]) is not int or cfg[name] < minimum:
                raise ValueError
    except Exception:
        raise SafeError('config_invalid', permanent=True) from None
    return cfg


def identities_root(cfg):
    return Path(cfg['identities_root']) if cfg.get('identities_root') else DEFAULT_IDENTITIES


def canonical_host(value: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError
    if any(c in value for c in '@/%\\?#') or any(c.isspace() for c in value):
        raise ValueError
    try:
        address = ipaddress.ip_address(value)
        # Stable RFC5952-style hex for mapped IPv6 across Python versions.
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
            low = int(address.ipv4_mapped)
            return f'::ffff:{low >> 16:x}:{low & 65535:x}'
        return address.compressed.lower()
    except ValueError:
        if ':' in value or re.fullmatch(r'[0-9.]+', value):
            raise ValueError from None
    host = value.removesuffix('.').encode('idna').decode('ascii').lower()
    if len(host) > 253 or not host:
        raise ValueError
    for label in host.split('.'):
        if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label):
            raise ValueError
    return host


def valid_port(value) -> int:
    if isinstance(value, bool) or not re.fullmatch(r'[0-9]{1,5}', str(value)):
        raise ValueError
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError
    return port


def host_port(proxy: Any):
    if proxy is None or proxy == '':
        return None
    if not isinstance(proxy, str):
        raise ValueError
    text = proxy.strip()
    if not text:
        return None
    if any(c in text for c in '\r\n\t'):
        raise ValueError
    if '://' not in text:
        # Legacy host:port:user:pass; do not mistake bracketed IPv6 for this form.
        if '@' not in text and not text.startswith('['):
            pieces = text.split(':')
            if len(pieces) == 4:
                if not pieces[2] or not pieces[3]:
                    raise ValueError
                text = pieces[0] + ':' + pieces[1]
        text = 'http://' + text
    p = urlsplit(text)
    if (p.scheme.lower() not in {'http', 'https', 'socks5', 'socks5h'}
            or p.path not in ('', '/') or p.query or p.fragment or not p.hostname):
        raise ValueError
    host = canonical_host(p.hostname)
    # urlsplit.port validates syntax/range; require an explicit nonzero port.
    port = valid_port(p.port)
    hp = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
    return host, port, hp


def _read_stable(path: Path) -> str:
    before = path.stat()
    value = path.read_text(encoding='utf-8-sig')
    after = path.stat()
    if (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, after.st_size):
        raise OSError
    return value


def build_snapshot(root: Path, checked_at: str | None = None) -> dict:
    counts = Counter()
    records = {}
    observed = {}
    total = empty = 0
    try:
        dirs = sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith('.deleting-'))
    except Exception:
        raise ScanError({'root_read': 1}) from None
    for d in dirs:
        try:
            group_path = d / 'group.txt'
            stamp = group_path.stat()
            observed[group_path] = (stamp.st_mtime_ns, stamp.st_size)
            group = _read_stable(group_path).strip()
        except FileNotFoundError:
            # Absent group.txt is the project's representation of ungrouped.
            # A directory disappearing during scanning is NOT a valid empty group.
            existed = group_path in observed
            observed[group_path] = None
            if existed or not d.is_dir() or group_path.exists():
                counts['group_read'] += 1
            continue
        except Exception:
            counts['group_read'] += 1
            continue
        if GROUP_FILTER not in group:
            continue  # In particular, never open non-matching identity.json.
        try:
            meta_path = d / 'identity.json'
            stamp = meta_path.stat()
            observed[meta_path] = (stamp.st_mtime_ns, stamp.st_size)
            meta = json.loads(_read_stable(meta_path))
            if not isinstance(meta, dict) or 'proxy' not in meta:
                raise ValueError
        except Exception:
            counts['identity_read'] += 1
            continue
        try:
            parsed = host_port(meta['proxy'])
        except Exception:
            counts['invalid_proxy'] += 1
            continue
        total += 1
        if parsed is None:
            empty += 1
            continue
        host, port, hp = parsed
        rec = records.setdefault(hp, dict(host=host, port=port, host_port=hp, occupied=0, groups=set()))
        rec['occupied'] += 1
        rec['groups'].add(group)
    try:
        after = sorted(d for d in root.iterdir() if d.is_dir() and not d.name.startswith('.deleting-'))
        if dirs != after:
            counts['directory_changed'] += 1
    except Exception:
        counts['root_read'] += 1
    for path, expected in observed.items():
        try:
            stat = path.stat()
            actual = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            actual = None
        except Exception:
            counts['file_recheck'] += 1
            continue
        if actual != expected:
            counts['file_changed'] += 1
    if counts:
        raise ScanError(counts)
    proxies = []
    for r in sorted(records.values(), key=lambda r: (-r['occupied'], r['host_port'])):
        proxies.append(dict(r, groups=sorted(r['groups'])))
    # Timestamp only after the complete successful scan, with microseconds + zone.
    return dict(checked_at=checked_at or datetime.now().astimezone().isoformat(timespec='microseconds'),
                group_filter=GROUP_FILTER, identity_count=total, empty_proxy_count=empty, proxies=proxies)


def assert_clean(snapshot: dict) -> bytes:
    try:
        if set(snapshot) != {'checked_at', 'group_filter', 'identity_count', 'empty_proxy_count', 'proxies'}:
            raise ValueError
        ts = datetime.fromisoformat(snapshot['checked_at'])
        if ts.tzinfo is None or ts.utcoffset() is None or snapshot['group_filter'] != GROUP_FILTER:
            raise ValueError
        for k in ('identity_count', 'empty_proxy_count'):
            if type(snapshot[k]) is not int or snapshot[k] < 0:
                raise ValueError
        if not isinstance(snapshot['proxies'], list):
            raise ValueError
        seen = set()
        for rec in snapshot['proxies']:
            if set(rec) != {'host', 'port', 'host_port', 'occupied', 'groups'}:
                raise ValueError
            host = canonical_host(rec['host'])
            port = valid_port(rec['port'])
            hp = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
            if rec['host'] != host or type(rec['port']) is not int or rec['host_port'] != hp or hp in seen:
                raise ValueError
            seen.add(hp)
            if type(rec['occupied']) is not int or rec['occupied'] < 1:
                raise ValueError
            if not isinstance(rec['groups'], list) or not rec['groups']:
                raise ValueError
            if any(not isinstance(g, str) or GROUP_FILTER not in g for g in rec['groups']):
                raise ValueError
        if sum(r['occupied'] for r in snapshot['proxies']) + snapshot['empty_proxy_count'] != snapshot['identity_count']:
            raise ValueError
        body = json.dumps(snapshot, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(body) > MAX_BODY:
            raise ValueError
        return body
    except Exception:
        raise SafeError('snapshot_invalid', permanent=True) from None


def content_key(snapshot):
    data = {k: v for k, v in snapshot.items() if k != 'checked_at'}
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def write_last(snapshot):
    assert_clean(snapshot)
    atomic_json(LAST_PATH, snapshot)


def endpoint(value):
    try:
        if not isinstance(value, str) or not value or value != value.strip():
            raise ValueError
        if any(c.isspace() for c in value) or '\\' in value or '?' in value or '#' in value:
            raise ValueError
        p = urlsplit(value)
        if (p.scheme != 'https' or not p.netloc or p.username is not None or p.password is not None
                or p.path != SNAPSHOT_PATH or p.query or p.fragment):
            raise ValueError
        host = canonical_host(p.hostname)
        # Receiver must be an explicitly configured DNS hostname, not IP/localhost.
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError
        if host == 'localhost' or p.port is None or p.port == 18080:
            raise ValueError
        return host, valid_port(p.port), p.path
    except Exception:
        raise SafeError('endpoint_invalid', permanent=True) from None


def can_push(cfg):
    if cfg.get('enabled') is not True:
        return False, 'disabled'
    if not isinstance(cfg.get('token'), str) or not cfg['token'].strip():
        return False, 'token_missing'
    if any(c.isspace() for c in cfg['token']):
        raise SafeError('token_invalid', permanent=True)
    if endpoint(cfg.get('url')) != endpoint(cfg.get('expected_endpoint')):
        raise SafeError('endpoint_mismatch', permanent=True)
    return True, 'ready'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SafeError('redirect_blocked', status=code, permanent=True)


class No30x(HTTPErrorProcessor):
    def http_response(self, request, response):
        if 300 <= response.code < 400:
            response.close()
            raise SafeError('redirect_blocked', status=response.code, permanent=True)
        return super().http_response(request, response)
    https_response = http_response


def make_opener():
    # Explicit verified TLS context; no trust-all fallback or environment proxy.
    context = ssl.create_default_context()
    return build_opener(ProxyHandler({}), HTTPSHandler(context=context), NoRedirect(), No30x())


def push_snapshot(cfg, snapshot):
    ok, reason = can_push(cfg)
    if not ok:
        raise SafeError(reason, permanent=True)
    body = assert_clean(snapshot)
    request = Request(cfg['url'], data=body, method='POST', headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + cfg['token']})
    try:
        with make_opener().open(request, timeout=30) as resp:
            status = resp.status
            if status != 202:
                raise SafeError('http_error', status=status,
                                permanent=status in PERMANENT_HTTP or 300 <= status < 400)
            raw = resp.read(65537)
            if len(raw) > 65536:
                raise SafeError('ack_invalid', permanent=True)
    except HTTPError as exc:
        code = exc.code
        exc.close()  # Deliberately never read the error body or include exception text.
        raise SafeError('http_error', status=code,
                        permanent=code in PERMANENT_HTTP or 300 <= code < 400) from None
    except SafeError:
        raise
    except Exception:
        raise SafeError('network_error') from None
    try:
        data = json.loads(raw)
        if (not isinstance(data, dict) or data.get('accepted') is not True
                or data.get('checked_at') != snapshot['checked_at']
                or type(data.get('proxy_count')) is not int
                or data['proxy_count'] != len(snapshot['proxies'])):
            raise ValueError
    except Exception:
        raise SafeError('ack_invalid', permanent=True) from None
    # Never return arbitrary receiver fields (which may contain secrets).
    return dict(accepted=True, checked_at=snapshot['checked_at'], proxy_count=len(snapshot['proxies']))


def summarize(snapshot):
    return (f"checked_at={snapshot['checked_at']} identity_count={snapshot['identity_count']} "
            f"empty_proxy_count={snapshot['empty_proxy_count']} proxy_count={len(snapshot['proxies'])} "
            f"occupied_sum={sum(p['occupied'] for p in snapshot['proxies'])}")


class Runner:
    """One step is independently testable; no background thread or automatic startup."""
    def __init__(self, cfg, *, state_path=None, clock=None, scan=None, push=None, writer=None):
        self.cfg = cfg
        self.state_path = Path(state_path) if state_path is not None else STATE_PATH
        self.clock = clock or time.time
        self.scan = scan or build_snapshot
        self.push = push or push_snapshot
        self.writer = writer or write_last
        self.state = dict(paused=False, reason='', failures=0, retry_at=0.0,
                          last_key=None, last_sent=None)
        try:
            if self.state_path.exists():
                data = json.loads(self.state_path.read_text(encoding='utf-8'))
                if not isinstance(data, dict) or set(data) != set(self.state):
                    raise ValueError
                if (type(data['paused']) is not bool or data['reason'] not in
                        {'', 'http_error', 'redirect_blocked', 'ack_invalid', 'endpoint_invalid',
                         'endpoint_mismatch', 'token_invalid', 'snapshot_invalid', 'token_missing', 'disabled'}
                        or type(data['failures']) is not int or not 0 <= data['failures'] <= 30
                        or type(data['retry_at']) not in (int, float)
                        or not math.isfinite(data['retry_at']) or data['retry_at'] < 0
                        or (data['last_sent'] is not None and type(data['last_sent']) not in (int, float))
                        or (data['last_sent'] is not None and
                            (not math.isfinite(data['last_sent']) or data['last_sent'] < 0))
                        or (data['last_key'] is not None and
                            (not isinstance(data['last_key'], str) or
                             not re.fullmatch('[0-9a-f]{64}', data['last_key'])))):
                    raise ValueError
                self.state.update(data)
        except Exception:
            raise SafeError('state_invalid', permanent=True) from None

    def save(self):
        atomic_json(self.state_path, self.state)

    def resume(self):
        self.state.update(paused=False, reason='', failures=0, retry_at=0.0)
        self.save()
        print('resumed_no_send')

    def step(self, *, force=False):
        try:
            snap = self.scan(identities_root(self.cfg))
            assert_clean(snap)
            self.writer(snap)
        except ScanError as exc:
            print('scan_failed ' + ' '.join(f'{k}={v}' for k, v in sorted(exc.counts.items())))
            return False
        except Exception:
            print('scan_or_write_failed count=1')
            return False
        if self.state['paused']:
            print('paused_no_send')
            return False
        try:
            ok, reason = can_push(self.cfg)
            if not ok:
                print('not_sent ' + reason)
                return False
            now = self.clock()
            if now < self.state['retry_at']:
                return False
            key = content_key(snap)
            last = self.state['last_sent']
            due = last is None or now - last >= self.cfg.get('heartbeat_seconds', 300)
            if not (force or key != self.state['last_key'] or due):
                return False
            self.push(self.cfg, snap)
        except SafeError as exc:
            if exc.permanent:
                self.state.update(paused=True, reason=exc.code)
            else:
                failures = min(self.state['failures'] + 1, 30)
                delay = min(300, 15 * 2 ** min(failures - 1, 5))
                self.state.update(failures=failures, retry_at=self.clock() + delay)
            self.save()
            suffix = f' status={exc.status}' if type(exc.status) is int else ''
            print(f'push_failed code={exc.code}{suffix} paused={self.state["paused"]}')
            return False
        except Exception:
            # Unknown failures are temporary, but never print their possibly secret text.
            failures = min(self.state['failures'] + 1, 30)
            self.state.update(failures=failures,
                              retry_at=self.clock() + min(300, 15 * 2 ** min(failures - 1, 5)))
            self.save()
            print('push_failed code=unexpected')
            return False
        # Only a validated 202 advances successful-send state.
        self.state.update(last_key=key, last_sent=self.clock(), failures=0, retry_at=0.0)
        self.save()
        print('accepted=true ' + summarize(snap))
        return True


def cmd_once(cfg, do_push=False):
    if do_push:
        return 0 if Runner(cfg).step(force=True) else 1
    snap = build_snapshot(identities_root(cfg))
    write_last(snap)
    print(summarize(snap))
    print('local_only_no_send')
    return 0


def cmd_run(cfg):
    runner = Runner(cfg)
    interval = max(15, cfg.get('scan_interval_seconds', 15))
    while True:
        started = time.monotonic()
        runner.step()
        time.sleep(max(0, interval - (time.monotonic() - started)))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('once', 'run', 'resume'))
    parser.add_argument('--config')
    parser.add_argument('--push', action='store_true')
    args = parser.parse_args(argv)
    global CONFIG_PATH
    if args.config:
        CONFIG_PATH = Path(args.config)
    try:
        cfg = load_config()
        if args.command == 'resume':
            Runner(cfg).resume()  # No scan and no network; explicit operator action.
            return 0
        if args.command == 'once':
            return cmd_once(cfg, args.push)
        return cmd_run(cfg)
    except ScanError as exc:
        print('scan_failed ' + ' '.join(f'{k}={v}' for k, v in sorted(exc.counts.items())))
    except KeyboardInterrupt:
        return 130
    except Exception:
        print('operation_failed count=1', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())