"""Local-only proxy inventory and read-only occupancy, no outbound requests.

Inventory intentionally refuses credentials: protected secret storage is NOT
implemented. The existing identity store and push configuration are never written.
"""
from __future__ import annotations

import ipaddress
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from tools.push_proxy_occupancy import (
    ScanError, atomic_json, build_snapshot, canonical_host, valid_port,
)

MAX_BODY = 2 * 1024 * 1024
MAX_ITEMS = 10000
_LOCK = threading.RLock()
DEFAULT_SETTINGS = {"notify_days": 3, "endpoint_limit": None, "ip_limit": None}
ASSETS = {"/proxies/": ("index.html", "text/html; charset=utf-8"),
          "/proxies/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/proxies/style.css": ("style.css", "text/css; charset=utf-8")}
API = {"/api/proxies/summary", "/api/proxies/inventory", "/api/proxies/settings"}


class Invalid(ValueError):
    """Constant error text only; never reflect input or parse exceptions."""


def normalized_host(value):
    host = canonical_host(value)
    try:
        address = ipaddress.ip_address(host)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            return str(address.ipv4_mapped)
    except ValueError:
        pass
    return host


def host_port(host, port):
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def expiry(value):
    if not isinstance(value, str) or len(value) > 40:
        raise Invalid("invalid_expiry")
    # Require a full ISO8601 timestamp with zone; avoid ambiguous date-only input.
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", value):
        raise Invalid("invalid_expiry")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.utcoffset() is None:
            raise ValueError
        return dt.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        raise Invalid("invalid_expiry") from None


def validate_items(items):
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise Invalid("invalid_inventory")
    records, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or not {"host", "port", "expires_at"} <= set(item) or set(item) - {"host", "port", "expires_at", "protocol", "note"}:
            raise Invalid("metadata_only_no_credentials")
        try:
            host = normalized_host(item["host"])
            port = valid_port(item["port"])
        except (ValueError, TypeError, AttributeError, UnicodeError):
            raise Invalid("invalid_endpoint") from None
        key = host_port(host, port)
        if key in seen:
            raise Invalid("duplicate_endpoint")
        seen.add(key)
        protocol, note = item.get("protocol", "http"), item.get("note", "")
        if protocol not in ("http", "https", "socks5", "socks5h"):
            raise Invalid("invalid_protocol")
        # Notes are deliberately restricted metadata, not a backdoor secret store.
        if (not isinstance(note, str) or len(note) > 300 or
                any(c in note for c in "@:\r\n\t") or
                re.search(r"(?i)password|passwd|secret|credential|token|账密|密码|口令", note)):
            raise Invalid("metadata_only_no_credentials")
        records.append(dict(host=host, port=port, host_port=key,
                            expires_at=expiry(item["expires_at"]), protocol=protocol, note=note))
    return records


def validate_settings(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULT_SETTINGS):
        raise Invalid("invalid_settings")
    for key, number in value.items():
        if key != "notify_days" and number is None:
            continue
        low, high = (0, 365) if key == "notify_days" else (1, 1000000)
        if type(number) is not int or not low <= number <= high:
            raise Invalid("invalid_settings")
    return dict(value)


def _load(root):
    path = root / "logs" / "proxy_inventory" / "inventory.json"
    if not path.exists():
        return path, [], dict(DEFAULT_SETTINGS)
    try:
        raw = path.read_bytes()
        if len(raw) > MAX_BODY * 4:
            raise ValueError
        data = json.loads(raw)
        if set(data) != {"items", "settings"}:
            raise ValueError
        # host_port is derived, not trusted storage input.
        items = validate_items([{k: v for k, v in x.items() if k != "host_port"} for x in data["items"]])
        return path, items, validate_settings(data["settings"])
    except Exception:
        raise Invalid("inventory_unavailable") from None


def update_inventory(root, data):
    if not isinstance(data, dict) or set(data) != {"items"}:
        raise Invalid("metadata_only_no_credentials")
    additions = validate_items(data["items"])
    with _LOCK:
        path, items, settings = _load(root)
        merged = {x["host_port"]: x for x in items}
        merged.update({x["host_port"]: x for x in additions})
        if len(merged) > MAX_ITEMS:
            raise Invalid("invalid_inventory")
        atomic_json(path, dict(items=sorted(merged.values(), key=lambda x: x["host_port"]), settings=settings))
    return {"ok": True, "imported": len(additions), "inventory_count": len(merged)}


def update_settings(root, data):
    settings = validate_settings(data)
    with _LOCK:
        path, items, _ = _load(root)
        atomic_json(path, dict(items=items, settings=settings))
    return {"ok": True, "settings": settings}


def capacity(occupied, limit):
    return dict(limit=limit, remaining=None if limit is None else max(0, limit - occupied),
                status="unset" if limit is None else "over" if occupied > limit else "full" if occupied == limit else "ok")


def summary(root, now=None):
    with _LOCK:
        _, items, settings = _load(root)
    # Failure propagates; never publish partial counts as a fresh complete view.
    snapshot = build_snapshot(root / "identities")
    now = now or datetime.now(timezone.utc)
    endpoints = {}
    for item in items:
        endpoints[item["host_port"]] = dict(item, imported=True, occupied=0, groups=[])
    for record in snapshot["proxies"]:
        host = normalized_host(record["host"])
        hp = host_port(host, record["port"])
        item = endpoints.setdefault(hp, dict(host=host, port=record["port"], host_port=hp,
                  protocol=None, note="", expires_at=None, imported=False, occupied=0, groups=[]))
        item["occupied"] += record["occupied"]
        item["groups"] = sorted(set(item["groups"]) | set(record["groups"]))
    hosts = {}
    for item in endpoints.values():
        item["capacity"] = capacity(item["occupied"], settings["endpoint_limit"])
        if item["expires_at"] is None:
            item["expiry_status"] = "unknown"
        else:
            seconds = (datetime.fromisoformat(item["expires_at"]) - now).total_seconds()
            item["expiry_status"] = "expired" if seconds <= 0 else "soon" if seconds <= settings["notify_days"] * 86400 else "ok"
        host = item["host"]
        row = hosts.setdefault(host, dict(host=host, occupied=0, ports=[], groups=[]))
        row["occupied"] += item["occupied"]
        row["ports"].append(item["port"])
        row["groups"] = sorted(set(row["groups"]) | set(item["groups"]))
    for row in hosts.values():
        row["ports"] = sorted(row["ports"])
        row["capacity"] = capacity(row["occupied"], settings["ip_limit"])
    return dict(checked_at=snapshot["checked_at"], group_filter=snapshot["group_filter"],
                identity_count=snapshot["identity_count"], empty_proxy_count=snapshot["empty_proxy_count"],
                settings=settings, credentials_supported=False,
                endpoints=sorted(endpoints.values(), key=lambda x: (-x["occupied"], x["host_port"])),
                hosts=sorted(hosts.values(), key=lambda x: (-x["occupied"], x["host"])))


def _json_body(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise Invalid("invalid_json")
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except Exception:
        raise Invalid("invalid_json") from None


def handle(handler, root):
    """Return True only for this module's exact routes; no legacy route changes."""
    path = handler.path
    is_route = path in ASSETS or path == "/proxies" or path in API
    # Queries/trailing API slashes are never accepted; consume our namespace safely.
    if not is_route and not path.startswith(("/proxies", "/api/proxies")):
        return False

    def send(code, data, content_type="application/json; charset=utf-8"):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8")
        handler.send_response(code)
        for key, value in {"Content-Type": content_type, "Content-Length": str(len(body)),
                           "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                           "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                           "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'"}.items():
            handler.send_header(key, value)
        # Rejected bodies are not reused as the next request on a keep-alive socket.
        handler.send_header("Connection", "close")
        handler.close_connection = True
        handler.end_headers()
        try:
            handler.wfile.write(body)
        except (ConnectionError, OSError):
            pass

    port = handler.server.server_port
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    # HTTP default port may be explicitly or implicitly represented.
    if port == 80:
        hosts.update({"127.0.0.1", "localhost"})
    host_headers = handler.headers.get_all("Host") or []
    origin_headers = handler.headers.get_all("Origin") or []
    host = host_headers[0] if len(host_headers) == 1 else ""
    origin = origin_headers[0] if len(origin_headers) == 1 else None
    fetch_site = handler.headers.get("Sec-Fetch-Site")
    if (host not in hosts or len(origin_headers) > 1 or
            (origin is not None and origin != f"http://{host}") or
            fetch_site not in (None, "none", "same-origin")):
        send(403, {"error": "same_origin_required"}); return True
    if not is_route:
        send(404, {"error": "not_found"}); return True
    if handler.command == "GET":
        try:
            if path in ("/proxies", "/proxies/"):
                name, ct = ASSETS["/proxies/"]
                send(200, (root / "proxy_panel_assets" / name).read_bytes(), ct)
            elif path in ASSETS:
                name, ct = ASSETS[path]
                send(200, (root / "proxy_panel_assets" / name).read_bytes(), ct)
            elif path == "/api/proxies/summary":
                send(200, summary(root))
            elif path == "/api/proxies/settings":
                with _LOCK:
                    _, _, settings = _load(root)
                send(200, settings)
            else:
                send(405, {"error": "method_not_allowed"})
        except (ScanError, Invalid, OSError, ValueError, TypeError):
            send(503, {"error": "data_unavailable_no_partial_counts"})
        return True
    if handler.command != "POST" or path not in {"/api/proxies/inventory", "/api/proxies/settings"}:
        send(405, {"error": "method_not_allowed"}); return True
    if origin != f"http://{host}":
        send(403, {"error": "same_origin_required"}); return True
    if handler.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
        send(415, {"error": "json_required"}); return True
    lengths = handler.headers.get_all("Content-Length") or []
    if handler.headers.get_all("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,8}", lengths[0]):
        send(400, {"error": "invalid_length"}); return True
    size = int(lengths[0])
    if not 0 < size <= MAX_BODY:
        send(413, {"error": "body_too_large"}); return True
    try:
        handler.connection.settimeout(5)
        raw = handler.rfile.read(size)
        if len(raw) != size:
            raise Invalid("invalid_length")
        data = _json_body(raw)
        result = update_inventory(root, data) if path.endswith("inventory") else update_settings(root, data)
        send(200, result)
    except Invalid as exc:
        send(400, {"error": str(exc)})
    except (OSError, ValueError, TypeError, UnicodeError):
        send(503, {"error": "storage_or_request_unavailable"})
    return True
