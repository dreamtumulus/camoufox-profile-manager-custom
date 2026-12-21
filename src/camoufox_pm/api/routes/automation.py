"""Automation API: engine control, the three Claude flows, mail, monitoring, settings."""

from __future__ import annotations

import re
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from camoufox_pm.api.access import require_admin
from camoufox_pm.api.dependencies import get_storage_manager
from camoufox_pm.automation import config_files, mail, monitor
from camoufox_pm.automation.engine import engine, read_json
from camoufox_pm.core.app_settings import AppSettings
from camoufox_pm.core.database import StorageManager

router = APIRouter(dependencies=[Depends(require_admin)])

GLOBAL_SCRIPTS = {"domain_fill", "team_rotate", "register_mothers", "team_stage"}
PLATFORM_FLAGS = ("ccmax_s1", "suphive", "ccgateways", "distill5", "tmdapi")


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


BILLING_KEYS = ("name", "country", "address_line1", "city", "state", "postal_code")


def _readiness(storage: StorageManager) -> list[dict]:
    """What each step of the flow needs, and whether it is there. Reads config only; never starts the engine."""
    secrets = config_files.read_secrets()

    def filled(section: str, *keys: str) -> bool:
        values = secrets.get(section) or {}
        return all(str(values.get(key) or "").strip() for key in keys)

    cards_ok, cards_detail = False, "引擎没在运行，还不知道"
    if engine.running:
        try:
            view = engine.request("GET", "/api/cards") or {}
            cards = [card for card in view.get("cards") or [] if card.get("enabled") and not card.get("expired")]
            cards_ok = bool(cards) or bool(view.get("fallback"))
            cards_detail = f"能用的卡 {len(cards)} 张" if cards else ("用 [team_billing] 里那张卡" if cards_ok else "卡库是空的")
        except Exception as error:  # noqa: BLE001 - the checklist must still render
            cards_detail = f"没读到卡库：{str(error)[:80]}"
    billing_missing = [key for key in BILLING_KEYS if not filled("team_billing", key)]
    platforms = config_files.platform_sections()
    prefs = _prefs(storage)
    pool = [line for line in read_text_lines(engine.root / "config" / "member_proxies.txt") if line]
    return [
        {"key": "mailbox", "step": "register", "label": "取信邮箱", "ok": filled("mailbox", "url"), "href": "/mail/",
         "detail": (secrets.get("mailbox") or {}).get("url") or "没有取信接口，收不到 magic link"},
        {"key": "captcha", "step": "register", "label": "打码平台 token", "ok": filled("nocaptcha", "user_token"),
         "href": "/suite-settings/#login",
         "detail": "已填" if filled("nocaptcha", "user_token") else "没填：浏览器自己出码时登录验证那一步几乎必弹选图题"},
        {"key": "billing", "step": "pay", "label": "订阅账单地址", "ok": not billing_missing, "href": "/suite-settings/#pay",
         "detail": "已填全" if not billing_missing else f"缺 {len(billing_missing)} 项"},
        {"key": "cards", "step": "pay", "label": "付款的卡", "ok": cards_ok, "href": "/suite-settings/#pay", "detail": cards_detail},
        {"key": "idp", "step": "sso", "label": "SSO 身份源（authentik）", "ok": filled("authentik", "base", "token"),
         "href": "/suite-settings/#sso",
         "detail": "已填" if filled("authentik", "base", "token") else "没填地址和令牌，配不了 SSO"},
        {"key": "idp_password", "step": "sso", "label": "成员的 SSO 默认密码", "ok": filled("authentik", "default_password"),
         "href": "/suite-settings/#sso",
         "detail": "已填" if filled("authentik", "default_password") else "没填，成员用 SSO 登录不了"},
        {"key": "dns", "step": "sso", "label": "域名解析（Cloudflare 令牌）", "ok": filled("cloudflare", "token"),
         "href": "/suite-settings/#sso",
         "detail": "已填" if filled("cloudflare", "token") else "没填，验证域名的 TXT 记录写不了"},
        {"key": "platforms", "step": "onboard", "label": "上架平台账号", "ok": bool(platforms), "href": "/suite-settings/#platforms",
         "detail": "、".join(item["name"] for item in platforms) or "一个都没配，成员进队后没处上架"},
        {"key": "member_proxies", "step": "onboard", "label": "成员代理池", "ok": bool(pool), "optional": True,
         "href": "/suite-settings/#platforms", "detail": f"{len(pool)} 条" if pool else "空的：成员走各自身份上的代理或本机网络"},
        {"key": "telegram", "step": "monitor", "label": "Telegram 告警", "optional": True, "href": "/suite-settings/#monitor",
         "ok": prefs.get("telegram_enabled") == "1" and bool(prefs.get("telegram_bot_token")),
         "detail": "已开" if prefs.get("telegram_enabled") == "1" else "没开：平台账号出问题只在监控页能看到"},
    ]


def read_text_lines(path) -> list[str]:
    try:
        return [line.strip() for line in path.read_text("utf-8").splitlines() if line.strip() and not line.startswith("#")]
    except OSError:
        return []


@router.get("/automation/overview")
async def overview(storage: StorageManager = Depends(get_storage_manager)) -> dict:
    """Everything the suite's home page shows: is it set up, and where is each team."""
    checks = _readiness(storage)
    mothers = {"total": 0, "registered": 0, "failed": 0}
    rotating: dict[str, str] = {}
    if engine.running:
        try:
            for item in engine.request("GET", "/api/identities", timeout=120.0) or []:
                note, group = str(item.get("note") or ""), str(item.get("group") or "")
                if not (note.startswith("母号") or group == "母号"):
                    continue
                mothers["total"] += 1
                mothers["registered"] += note.startswith("母号·已注册")
                mothers["failed"] += note.startswith("母号·注册失败")
            for item in engine.request("GET", "/api/task/instances", params={"script": "team_rotate"}) or []:
                rotating[str(item.get("instance") or "")] = str(item.get("state") or "")
        except Exception:  # noqa: BLE001 - counts are a nicety, the page still renders
            pass
    team_rows = []
    for row in teams():
        team_rows.append({**row, "rotate": rotating.get(row["domain"], "")})
    return {
        "engine": engine.status(),
        "checks": checks,
        "ready": {step: all(c["ok"] for c in checks if c["step"] == step and not c.get("optional"))
                  for step in ("register", "pay", "sso", "onboard")},
        "mothers": mothers,
        "teams": team_rows,
    }


@router.post("/automation/engine/start")
def engine_start() -> dict:
    try:
        return engine.start()
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(error)) from error


@router.post("/automation/engine/stop")
def engine_stop() -> dict:
    return engine.stop()


@router.post("/automation/engine/restart")
def engine_restart() -> dict:
    try:
        return engine.restart()
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=str(error)) from error


_PROXY_PARAMS = ("proxy_fixed", "proxy")
_USERINFO = re.compile(r"://[^/@\s]+@")


def _scrub(payload: Any, depth: int = 0) -> Any:
    """Take proxy credentials out of task parameters before they reach the page.

    A proxy picked from the library is handed to the engine as a full address; the engine echoes a
    task's parameters in its status, and the pages poll that status.
    """
    if depth > 3:
        return payload
    if isinstance(payload, list):
        return [_scrub(item, depth + 1) for item in payload]
    if not isinstance(payload, dict):
        return payload
    out = {key: _scrub(value, depth + 1) for key, value in payload.items()}
    params = out.get("params")
    if isinstance(params, dict):
        for key in _PROXY_PARAMS:
            if isinstance(params.get(key), str):
                params[key] = _USERINFO.sub("://***@", params[key])
    return out


def _engine_call(method: str, path: str, **kwargs):
    try:
        return _scrub(engine.request(method, path, **kwargs))
    except Exception as error:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=str(error)) from error


@router.get("/automation/identities")
def identities() -> list:
    return _engine_call("GET", "/api/identities", timeout=120.0)


@router.get("/automation/identities/delta")
def identities_delta(since: int = 0) -> dict:
    return _engine_call("GET", "/api/identities/delta", params={"since": since})


@router.get("/automation/scripts")
def scripts() -> list:
    return _engine_call("GET", "/api/scripts")


@router.get("/automation/platforms")
def platforms() -> list:
    return _engine_call("GET", "/api/platforms")


@router.get("/automation/platforms/refresh")
def platforms_refresh() -> list:
    _engine_call("POST", "/api/platforms/refresh", json_body={})
    return _engine_call("GET", "/api/platforms")


# --------------------------------------------------------------------------- global scripts


class GlobalStart(BaseModel):
    script: str
    params: dict[str, Any] = Field(default_factory=dict)
    instance: str = ""


@router.get("/automation/script-defaults")
def script_defaults(script: str) -> dict:
    return _engine_call("GET", "/api/script/defaults", params={"script": script})


class TaskRun(BaseModel):
    names: list[str]
    script: str
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("/automation/task/run")
def task_run(body: TaskRun) -> Any:
    if len(body.names) > 100:
        raise HTTPException(status_code=400, detail="一次最多 100 个身份")
    return _engine_call("POST", "/api/task/run", json_body={"names": body.names, "script": body.script, "params": body.params})


@router.get("/automation/task/log")
def task_log(name: str) -> Any:
    return _engine_call("GET", "/api/task/log", params={"name": name})


@router.get("/automation/global/status")
def global_status(script: str, instance: str = "") -> Any:
    return _engine_call("GET", "/api/task/global", params={"script": script, "instance": instance})


@router.get("/automation/global/instances")
def global_instances(script: str) -> list:
    return _engine_call("GET", "/api/task/instances", params={"script": script})


@router.get("/automation/global/log")
def global_log(script: str, instance: str = "", offset: int = 0) -> dict:
    return _engine_call("GET", "/api/flow/log", params={"script": script, "instance": instance, "offset": str(offset)})


@router.post("/automation/global/start")
def global_start(body: GlobalStart) -> Any:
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
def global_cancel(body: GlobalAction) -> Any:
    return _engine_call("POST", "/api/task/global", json_body={"script": body.script, "instance": body.instance, "cancel": True})


@router.post("/automation/global/update")
def global_update(body: GlobalAction) -> Any:
    return _engine_call(
        "POST",
        "/api/task/global",
        json_body={"script": body.script, "instance": body.instance, "update": True, "params": body.params or {}},
    )


@router.post("/automation/global/forget")
def global_forget(body: GlobalAction) -> Any:
    return _engine_call("POST", "/api/task/global", json_body={"script": body.script, "instance": body.instance, "forget": True})


# --------------------------------------------------------------------------- mother registration


class RegisterMothers(BaseModel):
    emails: list[str]
    proxy_template: str = ""
    captcha: Literal["browser", "nocaptcha"] = "browser"
    concurrency: int = Field(default=2, ge=1, le=6)
    group: str = "母号"


@router.post("/automation/register-mothers")
def register_mothers(body: RegisterMothers) -> Any:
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
    rotate_threshold: int = 95
    console_credits: bool = False
    close_admin: bool = False
    dry_run: bool = False
    resume: str = ""


@router.post("/automation/team/open")
def team_open(body: TeamOpen) -> Any:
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


def _library_proxy(proxy_id: str) -> str:
    """One entry of the proxy library (浏览器配置 → 代理库) as the full address the engine takes.

    The password is read here and handed to the engine only; it never goes back to the page.
    """
    from urllib.parse import quote

    from camoufox_pm.api.dependencies import get_profile_manager
    from camoufox_pm.core.proxy_inventory import (
        ProxyCredentialsUnavailable,
        ProxyInventory,
        ProxyNotFound,
    )

    try:
        config = ProxyInventory(get_profile_manager())._secret_config(proxy_id)
    except ProxyNotFound as error:
        raise HTTPException(status_code=404, detail="代理库里没有这一条代理了（可能被删了），重新选一条") from error
    except ProxyCredentialsUnavailable as error:
        raise HTTPException(status_code=409, detail=f"这条代理的密码读不出来：{error}") from error
    kind = getattr(config.type, "value", config.type)
    auth = ""
    if config.username:
        auth = quote(config.username, safe="") + (":" + quote(config.password, safe="") if config.password else "") + "@"
    return f"{kind}://{auth}{config.server}"


class TeamBatch(BaseModel):
    emails: list[str]
    count: int = Field(default=0, ge=0, le=200)
    seats: int = Field(default=2, ge=0, le=50)
    seats_standard: int = Field(default=0, ge=0, le=50)
    join_mode: Literal["sso", "invite"] = "sso"
    member_emails: list[str] = Field(default_factory=list)
    spare: int = Field(default=1, ge=0, le=10)
    platforms: list[str] = Field(default_factory=list)
    proxy_template: str = ""
    # an entry of the proxy library: every mother of this batch goes through exactly this proxy
    proxy_id: str = ""
    member_proxy: str = ""
    idp_password: str = ""
    dry_run: bool = False


@router.post("/automation/team/batch")
async def team_batch(body: TeamBatch) -> Any:
    """One flow per mother email: register -> create the team and pay -> SSO -> members join (-> onboard)."""
    emails = [email.strip().lower() for email in body.emails if email.strip()]
    if not emails:
        raise HTTPException(status_code=400, detail="母号邮箱列表是空的")
    if body.seats + body.seats_standard < 2:
        raise HTTPException(status_code=400, detail="每个母号的席位加起来至少要 2 个")
    params: dict[str, Any] = {
        "emails": "\n".join(emails),
        "count": body.count,
        "seats": body.seats,
        "seats_standard": body.seats_standard,
        "join_mode": body.join_mode,
        "member_emails": "\n".join(email.strip().lower() for email in body.member_emails if email.strip()),
        "spare": body.spare,
        "proxy_template": body.proxy_template.strip(),
        "proxy_fixed": _library_proxy(body.proxy_id.strip()) if body.proxy_id.strip() else "",
        "member_proxy": body.member_proxy.strip(),
        "dry_run": body.dry_run,
    }
    if body.idp_password.strip():
        params["idp_password"] = body.idp_password.strip()
    for flag in PLATFORM_FLAGS:
        params[flag] = flag in body.platforms
    # The proxy library is read above on the event loop (the database connection belongs to that thread);
    # only the call to the engine goes to a worker thread.
    return await run_in_threadpool(
        _engine_call, "POST", "/api/task/global", json_body={"script": "team_batch", "params": params}
    )


class Takeover(BaseModel):
    name: str


@router.post("/automation/takeover")
def takeover(body: Takeover) -> Any:
    """Hand one identity's browser to the user: a headless one is closed and reopened with a window."""
    if not body.name.strip():
        raise HTTPException(status_code=400, detail="要给母号邮箱")
    return _engine_call("POST", "/api/takeover", json_body={"name": body.name.strip()})


@router.get("/automation/takeover")
def takeover_status(name: str) -> Any:
    return _engine_call("GET", "/api/takeover", params={"name": name})


@router.get("/automation/teams")
def teams() -> list:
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
                "state": _team_state(latest),
                "complete": _team_complete(latest),
                "status": latest.get("status") or "",
                "org": latest.get("org") or "",
                "progress": _team_progress(latest),
                "admin": latest.get("admin") or "",
                "seats": latest.get("seats") or {},
                "members": latest.get("members") or [],
                "member_status": latest.get("member_status") or {},
                "sso": latest.get("sso") or {},
                "join_mode": latest.get("join_mode") or "",
                "spare_members": latest.get("spare_members") or [],
                "member_list": latest.get("member_list") or [],
                "member_source": latest.get("member_source") or "",
                "pool": _member_pool(latest),
            }
        )
    return sorted(out, key=lambda item: item.get("updated") or "", reverse=True)


class TeamStage(BaseModel):
    stage: Literal[
        "auto", "pay", "upgrade", "login", "link", "inspect", "domain", "admin", "sso", "members", "add_members", "import",
        "onboard",
    ]
    admin_email: str
    domain: str = ""
    member_emails: list[str] = Field(default_factory=list)
    # stage "import" (a team that is already paid for and has SSO): members that wait as replacements, taking no seat
    spare_emails: list[str] = Field(default_factory=list)
    join_mode: Literal["sso", "invite"] = "sso"
    count: int = 0
    # stage "add_members": how many members to add to the team's list (0 = fill the list up to 8)
    add: int = Field(default=0, ge=0, le=8)
    seats: int = 2
    seats_standard: int = 0
    start: int = 1
    stop: int = 11
    phase: Literal["all", "setup", "finish"] = "all"
    platforms: list[str] = Field(default_factory=list)
    suphive_pool: str = ""
    dry_run: bool = False
    proxy: str = ""
    # an entry of the proxy library: this mother goes through exactly this proxy, also when its identity exists
    proxy_id: str = ""
    member_proxy: str = ""
    assume_sso: bool = False
    pay_again: bool = False
    hc_nocaptcha: bool = False
    idp_password: str = ""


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
        "spare_emails": "\n".join(email.strip().lower() for email in body.spare_emails if email.strip()),
        "join_mode": body.join_mode,
        "count": body.count,
        "add": body.add,
        "seats": body.seats,
        "seats_standard": body.seats_standard,
        "start": body.start,
        "stop": body.stop,
        "phase": body.phase,
        "suphive_pool": body.suphive_pool,
        "dry_run": body.dry_run,
        "proxy": _library_proxy(body.proxy_id.strip()) if body.proxy_id.strip() else body.proxy,
        "proxy_force": bool(body.proxy_id.strip()),
        "member_proxy": body.member_proxy,
        "clear_data": body.start == 1,
        "assume_sso": body.assume_sso,
        "pay_again": body.pay_again,
        "hc_nocaptcha": body.hc_nocaptcha,
    }
    if body.stage in {"auto", "pay"} and body.seats + body.seats_standard < 2:
        raise HTTPException(status_code=400, detail="席位加起来至少要 2 个")
    if body.idp_password:
        params["idp_password"] = body.idp_password
    for flag in PLATFORM_FLAGS:
        params[flag] = flag in body.platforms
    return await run_in_threadpool(
        _engine_call, "POST", "/api/task/global", json_body={"script": "team_stage", "params": params}
    )


MEMBER_POOL = 8  # members on one team's list: the engine allows one domain 9 identities = mother + 8 members


def _member_pool(team: dict) -> dict:
    """How many members a team has lined up: who holds a seat, who waits as a spare, who has been swapped out."""
    status = team.get("member_status") or {}
    members = [name for name in team.get("members") or [] if isinstance(name, str)]
    spare = [name for name in team.get("spare_members") or [] if isinstance(name, str)]

    def state(name: str) -> str:
        return (status.get(name) or {}).get("state") or ""

    listed = len({*members, *spare, *(e for e in team.get("member_list") or [] if isinstance(e, str))})
    return {
        "max": MEMBER_POOL,
        "listed": listed,
        "joined": sum(1 for name in members if state(name) in {"joined", "leaving"}),
        "out": sum(1 for name in members if state(name) in {"kicked", "left"}),
        # spares, plus members lined up that have not had their turn to log in yet
        "waiting": len(spare) + sum(1 for name in members if not state(name)),
        "room": max(0, MEMBER_POOL - listed),
    }


def _team_progress(team: dict) -> list[dict]:
    """The four things a team goes through, in order, with whether each is done."""
    status = team.get("member_status") or {}
    joined = [name for name, info in status.items() if (info or {}).get("state") == "joined"]
    # two writers: the staged flow sets "onboarded", the member-join flow records {"onboard": {platform: {"ok": …}}}
    onboarded = [name for name, info in status.items()
                 if (info or {}).get("onboarded")
                 or any((result or {}).get("ok") for result in ((info or {}).get("onboard") or {}).values())]
    seats = int((team.get("seats") or {}).get("premium") or 0) + int((team.get("seats") or {}).get("standard") or 0)
    paid = team.get("status") in {"subscribed", "done"}
    sso_ok = bool((team.get("sso") or {}).get("ok"))
    invite = team.get("join_mode") == "invite" and not sso_ok
    idp_users = int((team.get("idp_users") or {}).get("count") or 0)
    sso_detail = "已配好" + (f"；SSO 用户 {idp_users} 个已建好" if idp_users else "；SSO 用户还没建")
    return [
        # a team that has paid has a registered mother, whichever flow registered it
        {"key": "register", "label": "注册母号", "done": paid or bool(team.get("registered_at")),
         "detail": str(team.get("registered_at") or ("已注册" if paid else "还没注册"))},
        {"key": "pay", "label": "建队付款", "done": paid, "detail": _pay_detail(team)},
        {"key": "sso", "label": "配置 SSO", "done": sso_ok or invite,
         "detail": sso_detail if sso_ok else ("成员走邀请链接，不用配" if invite else "没配")},
        {"key": "members", "label": "成员进队", "done": bool(seats and len(joined) >= seats),
         "detail": f"已进队 {len(joined)} / 席位 {seats or '—'}；备用 {len(team.get('spare_members') or [])}"},
        # done = every member who is in the team has been put on a platform (one out of three is not "done")
        {"key": "onboard", "label": "上架平台", "done": bool(joined) and set(joined) <= set(onboarded),
         "detail": f"已上架 {len(onboarded)} / 已进队 {len(joined)}"},
    ]


def _team_state(team: dict) -> str:
    """One word for the lists: where this team is now."""
    if not team:
        return ""
    steps = _team_progress(team)
    pending = next((step for step in steps if not step["done"]), None)
    if pending is None:
        return "全部完成"
    if pending["key"] == "onboard":
        return "成员已进队，没上架"
    return f"待{pending['label']}"


def _team_complete(team: dict) -> bool:
    """Registered, paid, SSO (when used) and seats filled. Putting members on a platform is optional."""
    return bool(team) and all(step["done"] for step in _team_progress(team) if step["key"] != "onboard")


def _pay_detail(team: dict) -> str:
    pay = team.get("pay") if isinstance(team.get("pay"), dict) else {}
    text = f"状态 {team.get('status') or '—'}，组织 {team.get('org') or '—'}"
    if pay.get("paid"):
        text += f"；{pay.get('at') or ''} 付了 ${pay.get('amount')}"
        want = team.get("seats_upgrade_to") if isinstance(team.get("seats_upgrade_to"), dict) else None
        if team.get("seats_upgraded_at"):
            text += f"；席位已升级{('，补差价 ' + str(team['seats_upgrade_paid'])) if team.get('seats_upgrade_paid') else ''}"
        elif want:
            text += f"；席位还没升级到 高级 {want.get('premium', 0)} + 标准 {want.get('standard', 0)}"
        if pay.get("stopped_at"):
            text += "，付款之后的步骤没做完（再点一次「母号付款」接着做，不会重复扣款）"
    elif team.get("stopped_at"):
        text += f"；上次停在第 {team['stopped_at']}"
    return text


@router.get("/automation/payment/ready")
def payment_ready(premium: int = 2, standard: int = 0) -> Any:
    """Whether the mother account can pay on its own: billing address filled in and a usable card for these seats."""
    return _engine_call("GET", "/api/payment/ready", params={"premium": premium, "standard": standard})


@router.get("/automation/teams/{domain}/stages")
def team_stages(domain: str) -> dict:
    domain = domain.strip().lower()
    entry = _teams().get(domain) or {}
    teams_list = entry.get("teams") if isinstance(entry.get("teams"), list) else []
    team = teams_list[-1] if teams_list else None
    instances = _engine_call("GET", "/api/task/instances", params={"script": "team_stage"}) or []
    stage_status = next((item for item in instances if (item.get("instance") or "") == domain), None)
    if not team:
        return {"domain": domain, "team": None, "stages": [], "instance": stage_status}
    return {"domain": domain, "team": team, "stages": _team_progress(team), "instance": stage_status}


@router.get("/automation/teams/{domain}")
def team_detail(domain: str) -> dict:
    entry = _teams().get(domain.lower())
    if not entry:
        raise HTTPException(status_code=404, detail="没有这一队")
    return entry


class RotateStart(BaseModel):
    domain: str
    interval: int = 20
    threshold: int = 95
    max_members: int = 7
    admin_last: bool = True
    # a member whose platform account is dead (banned, authorisation or subscription gone) is replaced like a used-up one
    replace_dead: bool = True
    platforms: list[str] = Field(default_factory=list)
    dry_run: bool = False
    afk: bool = False


@router.post("/automation/rotate/start")
def rotate_start(body: RotateStart) -> Any:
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
        "replace_dead": body.replace_dead,
        "rebuild_old": True,
        "clear_data": True,
        "parallel": True,
        "dry_run": body.dry_run,
        "afk": body.afk,
    }
    for flag in PLATFORM_FLAGS:
        params[flag] = flag in body.platforms
    return _engine_call("POST", "/api/task/global", json_body={"script": "team_rotate", "params": params})


class RotateUpdate(BaseModel):
    instance: str
    # change the kick threshold of the running rotation
    threshold: int | None = Field(default=None, ge=1, le=100)
    # swap these members out now, whatever their usage ("all" = everyone in a seat); a spare takes each seat
    swap: list[str] | None = None
    # swap out this many seats, fullest first
    swap_top: int | None = Field(default=None, ge=1, le=500)


@router.post("/automation/rotate/update")
def rotate_update(body: RotateUpdate) -> Any:
    """Change a running rotation: only parameters the script re-reads every round."""
    params: dict[str, Any] = {}
    if body.threshold is not None:
        params["threshold"] = body.threshold
    names = [name.strip().lower() for name in body.swap or [] if name.strip()]
    if body.swap_top:
        names.append(f"top:{body.swap_top}")
    if names:
        # the request id makes two identical requests in a row count as two
        params["swap_now"] = f"{time.time_ns()}|{','.join(names)}"
    if not params:
        raise HTTPException(status_code=400, detail="没有要改的内容")
    return _engine_call(
        "POST",
        "/api/task/global",
        json_body={"script": "team_rotate", "instance": body.instance, "update": True, "params": params},
    )


@router.post("/automation/rotate/stop")
def rotate_stop(body: GlobalAction) -> Any:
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
                for key, value in items.items()
            }
            for section, items in secrets.items()
            if not section.startswith("platform.")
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
    # The team flow configures mail for a mother's domain by itself (engine mail_routing); list those
    # domains here too, so this page shows every domain that receives mail and "refresh" checks them.
    known = {row["name"] for row in connection.execute("SELECT name FROM mail_domains")}
    fresh = [name for name in _teams() if "." in name and name not in known]
    for name in fresh:
        connection.execute(
            "INSERT OR IGNORE INTO mail_domains(name, enabled, status, worker, detail, added_at, checked_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (name, 1, "auto", "", "开队时自动配置；点「刷新」看现在的状态", mail._now(), ""),
        )
    if fresh:
        connection.commit()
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
def cards() -> dict:
    return _engine_call("GET", "/api/cards")


@router.post("/automation/cards")
def cards_action(body: dict[str, Any]) -> Any:
    return _engine_call("POST", "/api/cards", json_body=body)


@router.get("/automation/member-proxies")
def member_proxies() -> dict:
    return _engine_call("GET", "/api/member_proxies")


@router.post("/automation/member-proxies")
def member_proxies_action(body: dict[str, Any]) -> Any:
    return _engine_call("POST", "/api/member_proxies", json_body=body)
