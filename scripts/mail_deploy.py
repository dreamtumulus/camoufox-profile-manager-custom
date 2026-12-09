#!/usr/bin/env python3
"""赵露思上号系统 — 邮箱系统部署 / 域名池管理。

只用 Cloudflare 官方 API（不依赖 wrangler / node）。做三件事：

  deploy    建 D1 库（可选）、建表、上传 Worker、写 secret、开 workers.dev 地址
  status    Worker / 数据库 / 域名池的现状
  domain    域名池：加一个域名（开 Email Routing + MX/TXT + catch-all→Worker）／停用／列表

凭证（按顺序取，先到先得）：
  CLOUDFLARE_MAILBOX_TOKEN  →  专用 token（推荐，权限见 --help）
  CLOUDFLARE_API_TOKEN      →  账号级 token
  ~/.cloudflare/env         →  上面两个变量名
  CLOUDFLARE_ACCOUNT_ID     →  账号 ID（env 或 ~/.cloudflare/env）

两次部署之间是幂等的：库在就不建、表在就不加、Worker 直接覆盖、secret 值不变就不重写。

用法：
  python3 scripts/mail_deploy.py deploy --db zls_mailbox --worker zls-mailbox
  python3 scripts/mail_deploy.py status
  python3 scripts/mail_deploy.py domain add example.com
  python3 scripts/mail_deploy.py domain disable example.com
  python3 scripts/mail_deploy.py domain list
  python3 scripts/mail_deploy.py test hello@example.com --api-key ...
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

API = "https://api.cloudflare.com/client/v4"
ROOT = Path(__file__).resolve().parent.parent
MAIL_DIR = ROOT / "automation" / "mail"
WORKER_ENTRY = MAIL_DIR / "worker" / "dist" / "index.js"
SCHEMA = MAIL_DIR / "schema.sql"
KEYS_FILE = MAIL_DIR / ".keys.json"
ENV_FILES = [Path.home() / ".cloudflare" / "env"]
DEFAULT_DB = "zls_mailbox"
DEFAULT_HOSTNAME = "mailbox.lusizhao.app"   # Worker 的自定义域名（workers.dev 在账号级 token 上被拒时用这个）
DEFAULT_WORKER = "zls-mailbox"
DEFAULT_RETENTION_DAYS = 14


# --------------------------------------------------------------------------- 基础


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for line in path.read_text("utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    except OSError:
        pass
    return values


def load_credentials() -> tuple[str, str]:
    """返回 (api_token, account_id)。环境变量优先，其次 ~/.cloudflare/env。"""
    files: dict[str, str] = {}
    for path in ENV_FILES:
        files = {**_read_env_file(path), **files}

    token = (
        os.environ.get("CLOUDFLARE_MAILBOX_TOKEN")
        or files.get("CLOUDFLARE_MAILBOX_TOKEN")
        or os.environ.get("CLOUDFLARE_API_TOKEN")
        or files.get("CLOUDFLARE_API_TOKEN")
        or ""
    ).strip()
    account = (os.environ.get("CLOUDFLARE_ACCOUNT_ID") or files.get("CLOUDFLARE_ACCOUNT_ID") or "").strip()
    if not token:
        raise SystemExit(
            "没有 Cloudflare token。把 CLOUDFLARE_MAILBOX_TOKEN（或 CLOUDFLARE_API_TOKEN）写进 "
            "~/.cloudflare/env，或设成环境变量。"
        )
    if not account:
        raise SystemExit("没有 CLOUDFLARE_ACCOUNT_ID（env 或 ~/.cloudflare/env）。")
    return token, account


class CloudflareError(RuntimeError):
    def __init__(self, message: str, status: int = 0, errors: list | None = None):
        super().__init__(message)
        self.status = status
        self.errors = errors or []


class Cloudflare:
    def __init__(self, token: str, account_id: str):
        self.token = token
        self.account_id = account_id

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        content_type: str = "application/json",
        raw: bytes | None = None,
        timeout: float = 90,
    ) -> Any:
        url = path if path.startswith("http") else API + path
        data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": content_type},
        )
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=timeout) as response:
                    payload = response.read()
                break
            except urllib.error.HTTPError as error:
                raw_body = error.read()[:2000].decode("utf-8", "replace")
                try:
                    parsed = json.loads(raw_body)
                except ValueError:
                    raise CloudflareError(
                        f"{method} {path} → HTTP {error.code}: {raw_body[:300]}", error.code
                    ) from None
                detail = "; ".join(
                    f"{item.get('code')}: {item.get('message')}" for item in parsed.get("errors") or []
                ) or raw_body[:300]
                raise CloudflareError(
                    f"{method} {path} → HTTP {error.code}: {detail}", error.code, parsed.get("errors") or []
                ) from None
            except (urllib.error.URLError, TimeoutError, OSError) as error:
                if attempt == 2:
                    raise CloudflareError(f"{method} {path} 连不上：{error}") from error
                time.sleep(2 * (attempt + 1))
        if not payload:
            return {}
        parsed = json.loads(payload)
        if parsed.get("success") is False:
            errors = parsed.get("errors") or []
            message = "; ".join(f"{item.get('code')}: {item.get('message')}" for item in errors) or "请求失败"
            raise CloudflareError(f"{method} {path} → {message}", 0, errors)
        return parsed.get("result")

    # ---- D1

    def list_databases(self) -> list[dict]:
        return self.request("GET", f"/accounts/{self.account_id}/d1/database") or []

    def ensure_database(self, name: str, dry_run: bool = False) -> dict:
        for database in self.list_databases():
            if database.get("name") == name:
                return database
        if dry_run:
            return {"name": name, "uuid": "(dry-run)"}
        return self.request("POST", f"/accounts/{self.account_id}/d1/database", {"name": name})

    def d1_query(self, database_id: str, sql: str, params: list | None = None) -> dict:
        return self.request(
            "POST",
            f"/accounts/{self.account_id}/d1/database/{database_id}/query",
            {"sql": sql, "params": params or []},
        )

    # ---- Worker

    def worker_exists(self, name: str) -> bool:
        scripts = self.request("GET", f"/accounts/{self.account_id}/workers/scripts") or []
        return any(script.get("id") == name for script in scripts)

    def upload_worker(
        self,
        name: str,
        source: bytes,
        database_id: str,
        retention_days: int,
        dry_run: bool = False,
    ) -> None:
        if dry_run:
            print(f"[dry-run] 上传 Worker {name}（{len(source)} 字节，绑定 DB={database_id}）")
            return
        metadata = {
            "main_module": "index.js",
            "compatibility_date": "2026-01-01",
            "bindings": [
                {"type": "d1", "name": "DB", "id": database_id},
                {"type": "plain_text", "name": "RETENTION_DAYS", "text": str(retention_days)},
            ],
            "observability": {"enabled": True},
        }
        boundary = "----zls" + uuid.uuid4().hex
        body = (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"metadata\"\r\n\r\n"
            f"{json.dumps(metadata, ensure_ascii=False)}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"index.js\"; filename=\"index.js\"\r\n"
            f"Content-Type: application/javascript+module\r\n\r\n"
        ).encode() + source + f"\r\n--{boundary}--\r\n".encode()
        self.request(
            "PUT",
            f"/accounts/{self.account_id}/workers/scripts/{name}",
            raw=body,
            content_type=f"multipart/form-data; boundary={boundary}",
        )

    def put_secret(self, worker: str, key: str, value: str, dry_run: bool = False) -> None:
        if dry_run:
            print(f"[dry-run] 写 secret {worker}.{key}")
            return
        self.request(
            "PUT",
            f"/accounts/{self.account_id}/workers/scripts/{worker}/secrets",
            {"name": key, "text": value, "type": "secret_text"},
        )

    def enable_workers_dev(self, worker: str, dry_run: bool = False) -> str:
        subdomain = ""
        try:
            payload = self.request("GET", f"/accounts/{self.account_id}/workers/subdomain") or {}
            subdomain = payload.get("subdomain") or ""
        except CloudflareError:
            subdomain = ""
        if dry_run:
            return f"{worker}.{subdomain or '<account>'}.workers.dev"
        self.request(
            "PUT",
            f"/accounts/{self.account_id}/workers/scripts/{worker}/subdomain",
            {"enabled": True, "previews_enabled": True},
        )
        return f"{worker}.{subdomain}.workers.dev" if subdomain else f"{worker}.workers.dev"

    def attach_custom_domain(self, worker: str, hostname: str, dry_run: bool = False) -> str:
        """把 Worker 挂到一个自定义域名（Cloudflare 自动建 DNS + 证书）。已挂过就是空操作。"""
        if dry_run:
            print(f"[dry-run] 挂自定义域名 {hostname} → {worker}")
            return hostname
        existing = self.request("GET", f"/accounts/{self.account_id}/workers/domains") or []
        for item in existing:
            if str(item.get("hostname", "")).lower() == hostname.lower() and item.get("service") == worker:
                return hostname
            if str(item.get("hostname", "")).lower() == hostname.lower() and item.get("service") != worker:
                raise CloudflareError(f"{hostname} 已经挂在 {item.get('service')} 上，先摘掉")
        zone_name = ".".join(hostname.split(".")[-2:])
        zone = self.zone(zone_name)
        self.request(
            "PUT",
            f"/accounts/{self.account_id}/workers/domains",
            {"environment": "production", "hostname": hostname, "service": worker, "zone_id": zone["id"]},
        )
        return hostname

    # ---- Email Routing

    def zone(self, name: str) -> dict:
        zones = self.request("GET", f"/zones?name={urllib.parse.quote(name)}") or []
        for zone in zones:
            if str(zone.get("name", "")).lower() == name.lower():
                return zone
        raise CloudflareError(f"这个账号里没有 zone「{name}」（或者 token 没有 Zone:Read）")

    def routing(self, zone_id: str) -> dict:
        return self.request("GET", f"/zones/{zone_id}/email/routing") or {}

    def enable_routing(self, zone_id: str, dry_run: bool = False) -> dict:
        state = self.routing(zone_id)
        if state.get("enabled"):
            return state
        if dry_run:
            print("[dry-run] 开启 Email Routing")
            return {**state, "enabled": True}
        for path in (f"/zones/{zone_id}/email/routing/enable", f"/zones/{zone_id}/email/routing/dns"):
            try:
                self.request("POST", path, {})
                break
            except CloudflareError as error:
                last = error
        else:
            raise CloudflareError(f"开启 Email Routing 失败：{last}")
        # MX/TXT（已经配过就是空操作）
        try:
            self.request("POST", f"/zones/{zone_id}/email/routing/dns", {"skip_wizard": True})
        except CloudflareError:
            pass
        return self.routing(zone_id)

    def catch_all(self, zone_id: str) -> dict:
        return self.request("GET", f"/zones/{zone_id}/email/routing/rules/catch_all") or {}

    def set_catch_all(self, zone_id: str, worker: str, enabled: bool = True, dry_run: bool = False) -> dict:
        body = {
            "name": f"{worker} catch-all",
            "enabled": enabled,
            "matchers": [{"type": "all"}],
            "actions": [{"type": "worker", "value": [worker]}] if enabled else [],
        }
        if dry_run:
            print(f"[dry-run] catch-all → worker {worker}（enabled={enabled}）")
            return body
        return self.request("PUT", f"/zones/{zone_id}/email/routing/rules/catch_all", body)


def domain_status(cf: Cloudflare, name: str, worker: str) -> dict:
    try:
        zone = cf.zone(name)
    except CloudflareError as error:
        return {"domain": name, "ok": False, "error": str(error)}
    zone_id = zone["id"]
    state: dict[str, Any] = {"domain": name, "zone_id": zone_id, "account": (zone.get("account") or {}).get("name")}
    try:
        routing = cf.routing(zone_id)
        state["routing"] = bool(routing.get("enabled"))
        state["routing_status"] = routing.get("status")
    except CloudflareError as error:
        state.update(routing=False, error=str(error))
        return state
    try:
        catch = cf.catch_all(zone_id)
        actions = catch.get("actions") or []
        state["catch_all"] = bool(catch.get("enabled"))
        state["worker"] = (actions[0].get("value") or [""])[0] if actions and actions[0].get("type") == "worker" else ""
        state["ok"] = bool(state["routing"] and state["catch_all"] and state["worker"] == worker)
    except CloudflareError as error:
        state.update(ok=False, error=str(error))
    return state


# --------------------------------------------------------------------------- 命令


def read_keys() -> dict:
    try:
        return json.loads(KEYS_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def write_keys(values: dict) -> None:
    KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp = KEYS_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(values, ensure_ascii=False, indent=2), "utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, KEYS_FILE)


def apply_schema(cf: Cloudflare, database_id: str, dry_run: bool = False) -> int:
    statements = [part.strip() for part in SCHEMA.read_text("utf-8").split(";") if part.strip()]
    count = 0
    for statement in statements:
        if statement.upper().startswith("--"):
            continue
        if dry_run:
            print(f"[dry-run] D1: {statement.splitlines()[0][:90]}")
            continue
        cf.d1_query(database_id, statement)
        count += 1
    return count


def command_deploy(args: argparse.Namespace) -> int:
    cf = Cloudflare(*load_credentials())
    worker_entry = WORKER_ENTRY
    if not worker_entry.is_file():
        raise SystemExit(f"缺少 Worker 产物 {worker_entry}；先在 automation/mail/worker 里 npm i && npm run build")
    source = worker_entry.read_bytes()

    print(f"账号 {cf.account_id} · Worker {args.worker} · D1 {args.db}")
    database = cf.ensure_database(args.db, dry_run=args.dry_run)
    database_id = database.get("uuid") or database.get("id")
    print(f"D1: {args.db} ({database_id})")

    applied = apply_schema(cf, database_id, dry_run=args.dry_run)
    print(f"D1 表结构：执行 {applied} 条语句")

    cf.upload_worker(args.worker, source, database_id, args.retention_days, dry_run=args.dry_run)
    print("Worker 上传完成")

    keys = read_keys()
    keys.setdefault("worker", args.worker)
    keys.setdefault("database", args.db)
    keys.setdefault("database_id", database_id)
    api_key = args.api_key or keys.get("api_key") or ("mbx_" + secrets.token_urlsafe(24))
    ingest_key = args.ingest_key or keys.get("ingest_key") or ("ik_" + secrets.token_urlsafe(24))
    cf.put_secret(args.worker, "API_KEY", api_key, dry_run=args.dry_run)
    cf.put_secret(args.worker, "INGEST_KEY", ingest_key, dry_run=args.dry_run)
    host = ""
    try:
        host = cf.enable_workers_dev(args.worker, dry_run=args.dry_run)
        print(f"workers.dev：{host}")
    except CloudflareError as error:
        print(f"workers.dev 开不了（{str(error)[:80]}），改用自定义域名")
    custom = ""
    if args.hostname:
        custom = cf.attach_custom_domain(args.worker, args.hostname, dry_run=args.dry_run)
        print(f"自定义域名：https://{custom}")
    base = custom or host
    if not base:
        raise SystemExit("没有可用的访问地址：给 --hostname 或检查 workers.dev 权限")
    keys.update({"api_key": api_key, "ingest_key": ingest_key, "base_url": f"https://{base}"})
    if not args.dry_run:
        write_keys(keys)
    print(f"API 地址：https://{base}/api/v1/mailbox/<email>/latest?wait=50")
    print(f"API Key：{api_key[:10]}…（完整值在 {KEYS_FILE}，0600）")
    print(f"Ingest Key：{ingest_key[:8]}…")
    return 0


def command_status(args: argparse.Namespace) -> int:
    cf = Cloudflare(*load_credentials())
    result: dict[str, Any] = {"account": cf.account_id, "worker": args.worker, "database": args.db}
    result["worker_exists"] = cf.worker_exists(args.worker)
    database = None
    for item in cf.list_databases():
        if item.get("name") == args.db:
            database = item
            break
    result["database_id"] = (database or {}).get("uuid")
    if database:
        try:
            row = cf.d1_query(database["uuid"], "SELECT COUNT(*) AS n FROM messages")
            result["messages"] = ((row.get("results") or [{}])[0] or {}).get("n", 0)
        except CloudflareError as error:
            result["messages_error"] = str(error)
    subdomain = ""
    try:
        subdomain = (cf.request("GET", f"/accounts/{cf.account_id}/workers/subdomain") or {}).get("subdomain", "")
    except CloudflareError:
        pass
    result["base_url"] = f"https://{args.worker}.{subdomain}.workers.dev" if subdomain else ""
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"账号        {result['account']}")
        print(f"Worker      {args.worker} {'在' if result['worker_exists'] else '不在'}")
        print(f"D1          {result['database_id'] or '不在'}  邮件 {result.get('messages', '?')} 封")
        print(f"API         {result['base_url'] or '(workers.dev 未开)'}")
        print(f"本地密钥    {KEYS_FILE if KEYS_FILE.exists() else '(没部署过)'}")
    return 0


def command_domain(args: argparse.Namespace) -> int:
    cf = Cloudflare(*load_credentials())
    action = args.action
    if action == "list":
        domains = []
        for name in args.names or []:
            domains.append(domain_status(cf, name, args.worker))
        if args.json:
            print(json.dumps(domains, ensure_ascii=False, indent=2))
        else:
            for item in domains:
                state = "✅" if item.get("ok") else ("⚠️" if item.get("routing") else "❌")
                extra = item.get("worker") or item.get("error") or "未开"
                print(f"{state} {item['domain']:<32} routing={item.get('routing')} catch-all={item.get('catch_all')} → {extra}")
        return 0

    if not args.names:
        raise SystemExit("要给域名：domain add <域名>")
    if action not in {"add", "disable"}:
        raise SystemExit(f"不认识的 domain 操作 {action}（add / disable / list）")
    for name in args.names:
        name = name.strip().lower().rstrip(".")
        zone = cf.zone(name)
        zone_id = zone["id"]
        if action == "add":
            routing = cf.enable_routing(zone_id, dry_run=args.dry_run)
            print(f"{name}: Email Routing enabled={routing.get('enabled')} status={routing.get('status')}")
            cf.set_catch_all(zone_id, args.worker, enabled=True, dry_run=args.dry_run)
            state = domain_status(cf, name, args.worker)
            print(f"{name}: catch-all → {args.worker} {'✅' if state.get('ok') else '⚠️ ' + str(state)}")
        else:
            cf.set_catch_all(zone_id, args.worker, enabled=False, dry_run=args.dry_run)
            print(f"{name}: catch-all 已停用（Email Routing 保持开着，MX 不动）")
    return 0


def command_test(args: argparse.Namespace) -> int:
    keys = read_keys()
    base = (args.base or keys.get("base_url") or "").rstrip("/")
    api_key = args.api_key or keys.get("api_key") or ""
    ingest_key = args.ingest_key or keys.get("ingest_key") or ""
    if not base:
        raise SystemExit("没有 API 地址：先 deploy，或 --base https://....workers.dev")
    email = args.email
    if not email:
        raise SystemExit("给一个收件地址：test you@example.com")
    subject = "zls-mailbox self test"
    text = "验证码 123456\nhttps://claude.ai/magic-link#probe:test\n"
    body = json.dumps(
        {"to": email, "from": "probe@zls.local", "subject": subject, "text": text, "message_id": f"probe-{int(time.time())}"}
    ).encode()
    request = urllib.request.Request(
        base + "/api/v1/ingest",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json", "X-Ingest-Key": ingest_key, "User-Agent": "ZLS-Mailbox/1.0"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        print("ingest:", response.status, response.read().decode())
    latest = base + f"/api/v1/mailbox/{urllib.parse.quote(email)}/latest?wait=5"
    request = urllib.request.Request(latest, headers={"X-API-Key": api_key, "User-Agent": "ZLS-Mailbox/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            payload = json.loads(response.read())
        print("latest:", payload.get("subject"), payload.get("codes"), len(payload.get("links") or []), "links")
    except urllib.error.HTTPError as error:
        raise SystemExit(
            f"latest 失败：HTTP {error.code} {error.read()[:200].decode('utf-8', 'replace')}"
        ) from None
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ZLS mailbox deploy / domain pool")
    parser.add_argument("--worker", default=DEFAULT_WORKER)
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--json", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    deploy = sub.add_parser("deploy", help="建库 + 建表 + 上传 Worker + 写 secret")
    deploy.add_argument("--retention-days", type=int, default=DEFAULT_RETENTION_DAYS)
    deploy.add_argument("--hostname", default=DEFAULT_HOSTNAME, help="Worker 自定义域名（留空 = 只用 workers.dev）")
    deploy.add_argument("--api-key", default="")
    deploy.add_argument("--ingest-key", default="")
    deploy.add_argument("--dry-run", action="store_true")
    deploy.set_defaults(func=command_deploy)

    status = sub.add_parser("status", help="现状")
    status.set_defaults(func=command_status)

    domain = sub.add_parser("domain", help="域名池")
    domain.add_argument("action", choices=["add", "disable", "list"])
    domain.add_argument("names", nargs="*")
    domain.add_argument("--dry-run", action="store_true")
    domain.set_defaults(func=command_domain)

    test = sub.add_parser("test", help="自测：投递一封再取回来")
    test.add_argument("email", nargs="?")
    test.add_argument("--base", default="")
    test.add_argument("--api-key", default="")
    test.add_argument("--ingest-key", default="")
    test.set_defaults(func=command_test)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
