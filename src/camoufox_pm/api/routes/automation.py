"""Automation API: engine control, the three Claude flows, mail, monitoring, settings."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from camoufox_pm.api.access import require_admin
from camoufox_pm.api.dependencies import get_storage_manager
from camoufox_pm.automation import config_files, mail, monitor
from camoufox_pm.automation.engine import engine, read_json
from camoufox_pm.core.app_settings import AppSettings
from camoufox_pm.core.database import StorageManager

router = APIRouter(dependencies=[Depends(require_admin)])

GLOBAL_SCRIPTS = {"domain_fill", "team_rotate", "register_mothers", "team_stage"}
PLATFORM_FLAGS = ("ccmax_s1", "suphive", "ccgateways", "distill5")


def _prefs(storage: StorageManager) -> AppSettings:
    return AppSettings(storage)


def _masked(value: str) -> str:
    if not value:
        return ""
    return f"…{value[-4:]}" if len(value) > 4 else "已设置"


def _connection(storage: StorageManager):
    return storage.db._connection


# --------------------------------------------------------------------------- status


@router.get("/automation/status")
async def automation_status(storage: StorageManager = Depends(get_storage_manager)) -> dict:
    prefs = _prefs(storage)
    return {
        "engine": engine.status(),
        "engine_files": {"root": str(engine.root)},
        "mail": {
            "base_url": prefs.get("mail_base_url") or mail.DEFAULT_BASE_URL,
            "has_api_key": bool(prefs.get("mail_api_key")),
            "worker": prefs.get("mail_worker") or mail.DEFAULT_WORKER,
            "has_cf": bool(mail.settings(storage)["cf_token"]),
        },
        "telegram": {"enabled": prefs.get("telegram_enabled") == "1", "has_token": bool(prefs.get("telegram_bot_token"))},
    }


@router.post("/automation/engine/start")
async def engine_start() -> dict:
    try:
        return engine.start()
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(error)) from error


@router.post("/automation/engine/stop")
async def engine_stop() -> dict:
    return engine.stop()


@router.post("/automation/engine/restart")
async def engine_restart() -> dict:
    try:
        return engine.restart()
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(error)) from error


def _engine_call(method: str, path: str, **kwargs):
    try:
        return engine.request(method, path, **kwargs)
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(error)) from error


@router.get("/automation/identities")
async def identities() -> list:
    return _engine_call("GET", "/api/identities", timeout=120.0)


@router.get("/automation/identities/delta")
async def identities_delta(since: int = 0) -> dict:
    return _engine_call("GET", "/api/identities/delta", params={"since": since})


@router.get("/automation/scripts")
async def scripts() -> list:
    return _engine_call("GET", "/api/scripts")


@router.get("/automation/platforms")
async def platforms() -> list:
    return _engine_call("GET", "/api/platforms")


@router.get("/automation/platforms/refresh")
async def platforms_refresh() -> list:
    _engine_call("POST", "/api/platforms/refresh", json_body={})
    return _engine_call("GET", "/api/platforms")


# --------------------------------------------------------------------------- global scripts


class GlobalStart(BaseModel):
    script: str
    params: dict[str, Any] = Field(default_factory=dict)
    instance: str = ""


@router.get("/automation/script-defaults")
async def script_defaults(script: str) -> dict:
    return _engine_call("GET", "/api/script/defaults", params={"script": script})


class TaskRun(BaseModel):
    names: list[str]
    script: str
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("/automation/task/run")
async def task_run(body: TaskRun) -> Any:
    if len(body.names) > 100:
        raise HTTPException(status_code=400, detail="一次最多 100 个身份")
    return _engine_call("POST", "/api/task/run", json_body={"names": body.names, "script": body.script, "params": body.params})


@router.get("/automation/task/log")
async def task_log(name: str) -> Any:
    return _engine_call("GET", "/api/task/log", params={"name": name})


@router.get("/automation/global/status")
async def global_status(script: str, instance: str = "") -> Any:
    return _engine_call("GET", "/api/task/global", params={"script": script, "instance": instance})


@router.get("/automation/global/instances")
async def global_instances(script: str) -> list:
    return _engine_call("GET", "/api/task/instances", params={"script": script})


@router.get("/automation/global/log")
async def global_log(script: str, instance: str = "", offset: int = 0) -> dict:
    return _engine_call("GET", "/api/flow/log", params={"script": script, "instance": instance, "offset": str(offset)})


@router.post("/automation/global/start")
async def global_start(body: GlobalStart) -> Any:
    if body.script not in GLOBAL_SCRIPTS:
        raise HTTPException(status_code=400, detail=f"不支持从这个页面启动 {body.script}")
    payload: dict[str, Any] = {"script": body.script, "params": body.params}
    if body.instance:
        payload["instance"] = body.instance
    return _engine_call("POST", "/api/task/global", json_body=payload)


class GlobalAction(BaseModel):
    script: str
    instance: str = ""
    params: dict[str, Any] | None = None


@router.post("/automation/global/cancel")
async def global_cancel(body: GlobalAction) -> Any:
    return _engine_call("POST", "/api/task/global", json_body={"script": body.script, "instance": body.instance, "cancel": True})


@router.post("/automation/global/update")
async def global_update(body: GlobalAction) -> Any:
    return _engine_call(
        "POST",
        "/api/task/global",
        json_body={"script": body.script, "instance": body.instance, "update": True, "params": body.params or {}},
    )


@router.post("/automation/global/forget")
async def global_forget(body: GlobalAction) -> Any:
    return _engine_call("POST", "/api/task/global", json_body={"script": body.script, "instance": body.instance, "forget": True})


# --------------------------------------------------------------------------- mother registration


class RegisterMothers(BaseModel):
    emails: list[str]
    proxy_template: str = ""
    captcha: Literal["browser", "nocaptcha"] = "browser"
    concurrency: int = Field(default=2, ge=1, le=6)
    group: str = "母号"


@router.post("/automation/register-mothers")
async def register_mothers(body: RegisterMothers) -> Any:
    emails = [email.strip().lower() for email in body.emails if email.strip()]
    if not emails:
        raise HTTPException(status_code=400, detail="邮箱列表是空的")
    params = {
        "emails": "\n".join(emails),
        "proxy_template": body.proxy_template,
        "hc_nocaptcha": body.captcha == "nocaptcha",
        "concurrency": body.concurrency,
        "group": body.group or "母号",
    }
    return _engine_call("POST", "/api/task/global", json_body={"script": "register_mothers", "params": params})


# --------------------------------------------------------------------------- team


class TeamOpen(BaseModel):
    admin_email: str
    member_emails: list[str] = Field(default_factory=list)
    seats: int = Field(default=3, ge=2, le=50)
    seats_standard: int = Field(default=0, ge=0, le=50)
    platforms: list[str] = Field(default_factory=list)
    member_proxies: str = ""
    join_mode: Literal["sso", "invite"] = "sso"
    rotate: bool = False
    rotate_interval: int = 20
    rotate_threshold: int = 98
    console_credits: bool = False
    close_admin: bool = False
    dry_run: bool = False
    resume: str = ""


@router.post("/automation/team/open")
async def team_open(body: TeamOpen) -> Any:
    if not body.admin_email.strip():
        raise HTTPException(status_code=400, detail="要填母号邮箱")
    if not body.member_emails:
        raise HTTPException(status_code=400, detail="成员邮箱列表是空的")
    if body.seats + body.seats_standard < 2:
        raise HTTPException(status_code=400, detail="席位加起来至少要 2 个")
    params: dict[str, Any] = {
        "admin_first": body.admin_email.strip().lower(),
        "member_emails": "\n".join(email.strip().lower() for email in body.member_emails if email.strip()),
        "seats": body.seats,
        "seats_standard": body.seats_standard,
        "teams": 1,
        "team_parallel": 1,
        "join_mode": body.join_mode,
        "identity_kind": "any",
        "members": 0,
        "member_parallel": True,
        "rebuild_old": True,
        "clear_data": True,
        "admin_use_proxy": False,
        "close": body.close_admin,
        "dry_run": body.dry_run,
        "resume": body.resume,
        "rotate": body.rotate,
        "rotate_interval": body.rotate_interval,
        "rotate_threshold": body.rotate_threshold,
        "rotate_max": 7,
        "rotate_admin_last": True,
        "console_credits": body.console_credits,
        "console_amount": "20",
        "console_auto_reload": False,
    }
    for flag in PLATFORM_FLAGS:
        params[flag] = flag in body.platforms
    if body.member_proxies.strip():
        params["member_proxies"] = body.member_proxies
        params["member_proxies_sync"] = True
    return _engine_call("POST", "/api/task/global", json_body={"script": "domain_fill", "params": params})


def _teams() -> dict:
    data = read_json(engine.root / "config" / "domain_flow.json", {}) or {}
    if not isinstance(data, dict):
        return {}
    return data


@router.get("/automation/teams")
async def teams() -> list:
    out = []
    for domain, entry in _teams().items():
        if not isinstance(entry, dict):
            continue
        teams_list = entry.get("teams") if isinstance(entry.get("teams"), list) else []
        latest = teams_list[-1] if teams_list else {}
        out.append(
            {
                "domain": domain,
                "updated": entry.get("updated") or latest.get("time") or "",
                "teams": len(teams_list),
                "state": latest.get("state") or "",
                "admin": latest.get("admin") or "",
                "seats": latest.get("seats") or {},
                "members": latest.get("members") or [],
                "member_status": latest.get("member_status") or {},
                "sso": latest.get("sso") or {},
                "join_mode": latest.get("join_mode") or "",
                "spare_members": latest.get("spare_members") or [],
                "member_source": latest.get("member_source") or "",
            }
        )
    return sorted(out, key=lambda item: item.get("updated") or "", reverse=True)


class TeamStage(BaseModel):
    stage: Literal["auto", "login", "link", "inspect", "domain", "admin", "sso", "members", "onboard"]
    admin_email: str
    domain: str = ""
    member_emails: list[str] = Field(default_factory=list)
    join_mode: Literal["sso", "invite"] = "sso"
    count: int = 0
    seats: int = 3
    seats_standard: int = 0
    start: int = 1
    stop: int = 11
    phase: Literal["all", "setup", "finish"] = "all"
    platforms: list[str] = Field(default_factory=list)
    suphive_pool: str = ""
    dry_run: bool = False
    proxy: str = ""
    assume_sso: bool = False


@router.post("/automation/teams/{domain}/stage")
async def team_stage_run(domain: str, body: TeamStage) -> Any:
    admin = body.admin_email.strip().lower()
    if not admin:
        raise HTTPException(status_code=400, detail="要填母号邮箱")
    target = (body.domain or domain or admin.rsplit("@", 1)[-1]).strip().lower().lstrip("@").rsplit("@", 1)[-1]
    params: dict[str, Any] = {
        "stage": body.stage,
        "admin": admin,
        "domain": target,
        "member_emails": "\n".join(email.strip().lower() for email in body.member_emails if email.strip()),
        "join_mode": body.join_mode,
        "count": body.count,
        "seats": body.seats,
        "seats_standard": body.seats_standard,
        "start": body.start,
        "stop": body.stop,
        "phase": body.phase,
        "suphive_pool": body.suphive_pool,
        "dry_run": body.dry_run,
        "proxy": body.proxy,
        "clear_data": body.start == 1,
        "assume_sso": body.assume_sso,
    }
    for flag in PLATFORM_FLAGS:
        params[flag] = flag in body.platforms
    return _engine_call("POST", "/api/task/global", json_body={"script": "team_stage", "params": params})


@router.get("/automation/teams/{domain}/stages")
async def team_stages(domain: str) -> dict:
    domain = domain.strip().lower()
    entry = _teams().get(domain) or {}
    teams_list = entry.get("teams") if isinstance(entry.get("teams"), list) else []
    team = teams_list[-1] if teams_list else None
    instances = _engine_call("GET", "/api/task/instances", params={"script": "team_stage"}) or []
    stage_status = next((item for item in instances if (item.get("instance") or "") == domain), None)
    if not team:
        return {"domain": domain, "team": None, "stages": [], "instance": stage_status}
    status = team.get("member_status") or {}
    joined = [name for name, info in status.items() if (info or {}).get("state") == "joined"]
    onboarded = [name for name, info in status.items() if (info or {}).get("onboarded")]
    seats = int((team.get("seats") or {}).get("premium") or 0) + int((team.get("seats") or {}).get("standard") or 0)
    stages = [
        {"key": "admin", "label": "母号登录 / 建队 / 订阅", "done": team.get("status") in {"subscribed", "done"},
         "detail": f"状态 {team.get('status') or '—'}，组织 {team.get('org') or '—'}"},
        {"key": "sso", "label": "配置 SSO", "done": bool((team.get("sso") or {}).get("ok")),
         "detail": "已配好" if (team.get("sso") or {}).get("ok") else "没配"},
        {"key": "members", "label": "拉成员进队", "done": bool(seats and len(joined) >= seats),
         "detail": f"已进队 {len(joined)} / 席位 {seats or '—'}；备用 {len(team.get('spare_members') or [])}"},
        {"key": "onboard", "label": "上架平台", "done": bool(onboarded),
         "detail": f"已上架 {len(onboarded)} 个"},
        {"key": "rotate", "label": "团队轮换", "done": False,
         "detail": "在轮换页启动/查看"},
    ]
    return {"domain": domain, "team": team, "stages": stages, "instance": stage_status}


@router.get("/automation/teams/{domain}")
async def team_detail(domain: str) -> dict:
    entry = _teams().get(domain.lower())
    if not entry:
        raise HTTPException(status_code=404, detail="没有这一队")
    return entry


class RotateStart(BaseModel):
    domain: str
    interval: int = 20
    threshold: int = 98
    max_members: int = 7
    admin_last: bool = True
    platforms: list[str] = Field(default_factory=list)
    dry_run: bool = False
    afk: bool = False


@router.post("/automation/rotate/start")
async def rotate_start(body: RotateStart) -> Any:
    domain = body.domain.strip().lower().rsplit("@", 1)[-1]
    if not domain:
        raise HTTPException(status_code=400, detail="要填队伍域名")
    if not any(flag in body.platforms for flag in PLATFORM_FLAGS):
        raise HTTPException(status_code=400, detail="轮换要至少勾一个上架平台（用量从平台读）")
    params: dict[str, Any] = {
        "domain": domain,
        "interval": body.interval,
        "threshold": body.threshold,
        "max_members": body.max_members,
        "admin_last": body.admin_last,
        "rebuild_old": True,
        "clear_data": True,
        "parallel": True,
        "dry_run": body.dry_run,
        "afk": body.afk,
    }
    for flag in PLATFORM_FLAGS:
        params[flag] = flag in body.platforms
    return _engine_call("POST", "/api/task/global", json_body={"script": "team_rotate", "params": params})


@router.post("/automation/rotate/stop")
async def rotate_stop(body: GlobalAction) -> Any:
    return _engine_call(
        "POST", "/api/task/global", json_body={"script": "team_rotate", "instance": body.instance, "cancel": True}
    )


# --------------------------------------------------------------------------- monitor


class MonitorSettings(BaseModel):
    enabled: bool = True
    interval_seconds: int = Field(default=120, ge=30, le=3600)
    telegram_enabled: bool = False
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None


@router.get("/automation/monitor")
async def monitor_view(storage: StorageManager = Depends(get_storage_manager)) -> dict:
    monitor.ensure_tables(_connection(storage))
    delta = _engine_call("GET", "/api/identities/delta", params={"since": 0})
    identities = list(delta.get("items") or [])
    view = monitor.summary(_connection(storage), identities)
    view["changes"] = monitor.changes(_connection(storage), view["rows"])
    monitor.store(_connection(storage), view["rows"])
    return view


@router.get("/automation/monitor/history")
async def monitor_history(email: str, limit: int = 50, storage: StorageManager = Depends(get_storage_manager)) -> list:
    monitor.ensure_tables(_connection(storage))
    return monitor.history(_connection(storage), email, limit)


@router.post("/automation/monitor/telegram/test")
async def telegram_test(storage: StorageManager = Depends(get_storage_manager)) -> dict:
    prefs = _prefs(storage)
    token, chat = prefs.get("telegram_bot_token") or "", prefs.get("telegram_chat_id") or ""
    if not token or not chat:
        raise HTTPException(status_code=400, detail="先填 bot token 和 chat id")
    result = await monitor.send_telegram(token, chat, "赵露思上号系统 · 测试消息")
    return {"ok": bool(result.get("ok")), "result": result}


# --------------------------------------------------------------------------- settings


class MailDomainRequest(BaseModel):
    name: str


@router.get("/automation/settings")
async def settings(storage: StorageManager = Depends(get_storage_manager)) -> dict:
    prefs = _prefs(storage)
    secrets = config_files.read_secrets()
    return {
        "mail": {
            "base_url": prefs.get("mail_base_url") or mail.DEFAULT_BASE_URL,
            "api_key": _masked(prefs.get("mail_api_key") or ""),
            "worker": prefs.get("mail_worker") or mail.DEFAULT_WORKER,
            "cf_token": _masked(mail.settings(storage)["cf_token"]),
            "cf_account": mail.settings(storage)["cf_account"],
        },
        "telegram": {
            "enabled": prefs.get("telegram_enabled") == "1",
            "bot_token": _masked(prefs.get("telegram_bot_token") or ""),
            "chat_id": prefs.get("telegram_chat_id") or "",
        },
        "monitor": {"interval_seconds": int(prefs.get("monitor_interval_seconds") or 120)},
        "domains_text": "\n".join(config_files.read_domains()),
        "platforms": config_files.platform_sections(),
        "secrets": {
            section: {
                key: (
                    _masked(value)
                    if any(word in key.lower() for word in ("token", "password", "card_number", "card_cvc"))
                    else value
                )
            }
            for section, items in secrets.items()
            if not section.startswith("platform.")
            for key, value in items.items()
        },
        "engine_root": str(engine.root),
    }


class SettingsUpdate(BaseModel):
    mail_base_url: str | None = None
    mail_api_key: str | None = None
    mail_worker: str | None = None
    cf_token: str | None = None
    cf_account: str | None = None
    telegram_enabled: bool | None = None
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None
    monitor_interval_seconds: int | None = None
    domains_text: str | None = None
    platforms: list[dict[str, Any]] | None = None
    remove_platforms: list[str] | None = None
    secrets: dict[str, dict[str, str]] | None = None


@router.put("/automation/settings")
async def settings_update(body: SettingsUpdate, storage: StorageManager = Depends(get_storage_manager)) -> dict:
    prefs = _prefs(storage)
    mapping = {
        "mail_base_url": body.mail_base_url,
        "mail_api_key": body.mail_api_key,
        "mail_worker": body.mail_worker,
        "cf_token": body.cf_token,
        "cf_account": body.cf_account,
        "telegram_bot_token": body.telegram_bot_token,
        "telegram_chat_id": body.telegram_chat_id,
    }
    for key, value in mapping.items():
        if value is not None and not value.startswith("…"):
            prefs.set(key, value.strip())
    if body.telegram_enabled is not None:
        prefs.set("telegram_enabled", "1" if body.telegram_enabled else "0")
    if body.monitor_interval_seconds:
        prefs.set("monitor_interval_seconds", str(body.monitor_interval_seconds))
    if body.domains_text is not None:
        config_files.write_domains(body.domains_text)
    for platform in body.platforms or []:
        name = str(platform.get("name") or "").strip()
        if not name:
            continue
        values = {str(key): str(value) for key, value in (platform.get("values") or {}).items() if value != ""}
        if values:
            config_files.save_platform(name, values)
    for name in body.remove_platforms or []:
        config_files.delete_platform(name)
    if body.secrets:
        clean = {}
        for section, items in body.secrets.items():
            values = {key: value for key, value in items.items() if value and not str(value).startswith("…")}
            if values:
                clean[section] = values
        if clean:
            config_files.write_secrets(clean)
    return await settings(storage)


@router.get("/automation/mail/domains")
async def mail_domains(storage: StorageManager = Depends(get_storage_manager)) -> dict:
    connection = _connection(storage)
    mail.ensure_tables(connection)
    rows = [dict(row) for row in connection.execute("SELECT * FROM mail_domains ORDER BY added_at DESC")]
    return {"domains": rows, "configured": bool(mail.settings(storage)["cf_token"])}


@router.post("/automation/mail/domains")
async def mail_domain_add(body: MailDomainRequest, storage: StorageManager = Depends(get_storage_manager)) -> dict:
    name = body.name.strip().lower().rstrip(".")
    if "." not in name:
        raise HTTPException(status_code=400, detail="域名格式不对")
    connection = _connection(storage)
    mail.ensure_tables(connection)
    try:
        state = await mail.enable_domain(mail.settings(storage), name)
    except Exception as error:  # noqa: BLE001
        connection.execute(
            "INSERT INTO mail_domains(name, enabled, status, worker, detail, added_at, checked_at) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled, status=excluded.status, detail=excluded.detail, checked_at=excluded.checked_at",
            (name, 1, "error", "", str(error)[:300], mail._now(), mail._now()),
        )
        connection.commit()
        raise HTTPException(status_code=502, detail=str(error)) from error
    connection.execute(
        "INSERT INTO mail_domains(name, enabled, status, worker, detail, added_at, checked_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(name) DO UPDATE SET enabled=1, status=excluded.status, worker=excluded.worker, detail='', checked_at=excluded.checked_at",
        (name, 1, "ok" if state.get("routing") and state.get("catch_all") else "incomplete", state.get("worker") or "",
         "", mail._now(), mail._now()),
    )
    connection.commit()
    config_files.write_domains("\n".join(dict.fromkeys([*config_files.read_domains(), name])))
    return {"name": name, "state": state}


@router.post("/automation/mail/domains/disable")
async def mail_domain_disable(body: MailDomainRequest, storage: StorageManager = Depends(get_storage_manager)) -> dict:
    name = body.name.strip().lower().rstrip(".")
    connection = _connection(storage)
    mail.ensure_tables(connection)
    try:
        await mail.disable_domain(mail.settings(storage), name)
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(error)) from error
    connection.execute(
        "UPDATE mail_domains SET enabled=0, status='disabled', checked_at=? WHERE name=?", (mail._now(), name)
    )
    connection.commit()
    remaining = [domain for domain in config_files.read_domains() if domain != name]
    config_files.write_domains("\n".join(remaining))
    return {"name": name, "enabled": False}


@router.post("/automation/mail/domains/refresh")
async def mail_domain_refresh(storage: StorageManager = Depends(get_storage_manager)) -> dict:
    connection = _connection(storage)
    mail.ensure_tables(connection)
    keys = mail.settings(storage)
    out = []
    for row in connection.execute("SELECT name, enabled FROM mail_domains").fetchall():
        name = row["name"]
        try:
            state = await mail.domain_state(keys, name) if row["enabled"] else {"ok": False, "catch_all": False, "worker": ""}
            status = "ok" if state.get("ok") else ("disabled" if not row["enabled"] else "incomplete")
            detail = ""
        except Exception as error:  # noqa: BLE001
            state, status, detail = {}, "error", str(error)[:300]
        connection.execute(
            "UPDATE mail_domains SET status=?, worker=?, detail=?, checked_at=? WHERE name=?",
            (status, state.get("worker") or "", detail, mail._now(), name),
        )
        out.append({"name": name, "status": status, "worker": state.get("worker") or "", "detail": detail})
    connection.commit()
    return {"domains": out}


class MailTest(BaseModel):
    email: str
    wait: int = 0


@router.post("/automation/mail/test")
async def mail_test(body: MailTest, storage: StorageManager = Depends(get_storage_manager)) -> dict:
    keys = mail.settings(storage)
    client = mail.MailClient(keys["base_url"], keys["api_key"])
    try:
        health = await client.health()
        latest = await client.latest(body.email, min(body.wait, 20))
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(error)) from error
    return {"health": health, "latest": latest}


@router.get("/automation/mail/inbox")
async def mail_inbox(email: str, limit: int = 20, storage: StorageManager = Depends(get_storage_manager)) -> list:
    keys = mail.settings(storage)
    client = mail.MailClient(keys["base_url"], keys["api_key"])
    try:
        return await client.inbox(email, min(max(1, limit), 100))
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(error)) from error


# --------------------------------------------------------------------------- cards (proxy to engine)


@router.get("/automation/cards")
async def cards() -> dict:
    return _engine_call("GET", "/api/cards")


@router.post("/automation/cards")
async def cards_action(body: dict[str, Any]) -> Any:
    return _engine_call("POST", "/api/cards", json_body=body)


@router.get("/automation/member-proxies")
async def member_proxies() -> dict:
    return _engine_call("GET", "/api/member_proxies")


@router.post("/automation/member-proxies")
async def member_proxies_action(body: dict[str, Any]) -> Any:
    return _engine_call("POST", "/api/member_proxies", json_body=body)
