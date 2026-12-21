"""Mailbox service: reading codes and managing the catch-all domain pool.

Reading uses the Worker API this repository deploys (``scripts/mail_deploy.py``);
the contract is the one the engine's ``mailbox.py`` already speaks:
``GET /api/v1/mailbox/<email>/latest?wait=N`` → JSON or 404 ``no message``.

The domain pool lives in this app's database. Enabling a domain calls
Cloudflare: turn Email Routing on, create MX/TXT, point catch-all at the
worker. Nothing here touches a domain that was not added by hand.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

DEFAULT_BASE_URL = "https://mailbox.lusizhao.app"
DEFAULT_WORKER = "zls-mailbox"
CF_API = "https://api.cloudflare.com/client/v4"
ENV_FILE = Path.home() / ".cloudflare" / "env"

SCHEMA = """
CREATE TABLE IF NOT EXISTS mail_domains (
    name TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT '',
    worker TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL,
    checked_at TEXT NOT NULL DEFAULT ''
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _env_file() -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        for line in ENV_FILE.read_text("utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    except OSError:
        pass
    return values


def settings(storage) -> dict[str, str]:
    from camoufox_pm.core.app_settings import AppSettings

    prefs = AppSettings(storage)
    keys = {
        "base_url": prefs.get("mail_base_url") or DEFAULT_BASE_URL,
        "api_key": prefs.get("mail_api_key") or "",
        "cf_token": prefs.get("cf_token") or "",
        "cf_account": prefs.get("cf_account") or "",
        "worker": prefs.get("mail_worker") or DEFAULT_WORKER,
    }
    if not keys["cf_token"] or not keys["cf_account"]:
        env = _env_file()
        keys["cf_token"] = keys["cf_token"] or env.get("CLOUDFLARE_MAILBOX_TOKEN") or env.get("CLOUDFLARE_API_TOKEN") or ""
        keys["cf_account"] = keys["cf_account"] or env.get("CLOUDFLARE_ACCOUNT_ID") or ""
    if not keys["cf_token"]:
        # One Cloudflare token is enough: the one the SSO step uses (engine secrets.ini) also configures mail.
        from camoufox_pm.automation import config_files

        keys["cf_token"] = (config_files.read_secrets().get("cloudflare") or {}).get("token", "").strip()
    return keys


def ensure_tables(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA)
    connection.commit()


# --------------------------------------------------------------------------- reading


class MailClient:
    def __init__(self, base_url: str, api_key: str = ""):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": "ZLS-Suite/1.0"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        return headers

    async def latest(self, email: str, wait: int = 0) -> dict | None:
        url = f"{self.base_url}/api/v1/mailbox/{email}/latest"
        async with httpx.AsyncClient(timeout=90.0) as client:
            response = await client.get(url, params={"wait": max(0, min(50, wait))}, headers=self._headers())
        if response.status_code == 404:
            return None
        response.raise_for_status()
        return response.json()

    async def inbox(self, email: str, limit: int = 20) -> list[dict]:
        url = f"{self.base_url}/api/v1/mailbox/{email}/messages"
        async with httpx.AsyncClient(timeout=45.0) as client:
            response = await client.get(url, params={"limit": limit}, headers=self._headers())
        if response.status_code == 404:
            return []
        response.raise_for_status()
        return list(response.json().get("messages") or [])

    async def health(self) -> dict:
        async with httpx.AsyncClient(timeout=20.0) as client:
            response = await client.get(f"{self.base_url}/api/v1/health", headers=self._headers())
        response.raise_for_status()
        return response.json()


# --------------------------------------------------------------------------- Cloudflare


class CloudflareError(RuntimeError):
    pass


async def _cf(method: str, path: str, token: str, body: Any = None, timeout: float = 60.0) -> Any:
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.request(
            method, CF_API + path, headers={"Authorization": f"Bearer {token}"}, json=body
        )
    try:
        payload = response.json()
    except ValueError:
        raise CloudflareError(f"{method} {path} → HTTP {response.status_code}") from None
    if payload.get("success") is False:
        detail = "; ".join(f"{item.get('code')}: {item.get('message')}" for item in payload.get("errors") or [])
        raise CloudflareError(f"{method} {path} → {detail or response.status_code}")
    return payload.get("result")


async def _zone_id(token: str, name: str) -> str:
    zones = await _cf("GET", f"/zones?name={name}", token) or []
    for zone in zones:
        if str(zone.get("name", "")).lower() == name.lower():
            return str(zone["id"])
    raise CloudflareError(f"账号里没有 zone「{name}」（或 token 没有 Zone:Read）")


async def _routing(token: str, zone_id: str) -> dict:
    """The zone's Email Routing switch. ``enabled`` is None when the token may not read it.

    A token scoped to routing rules only gets ``10000: Authentication error`` here while it can
    still read and write the catch-all rule, so an unreadable switch must not fail the whole call.
    """
    try:
        return await _cf("GET", f"/zones/{zone_id}/email/routing", token) or {}
    except CloudflareError as error:
        if "10000" in str(error) or "Authentication" in str(error):
            return {"enabled": None, "status": "unknown"}
        raise


async def _catch_all(token: str, zone_id: str) -> dict:
    return await _cf("GET", f"/zones/{zone_id}/email/routing/rules/catch_all", token) or {}


async def enable_domain(keys: dict, name: str) -> dict:
    """Email Routing on + MX/TXT + catch-all → worker."""
    token, worker = keys["cf_token"], keys["worker"]
    if not token:
        raise CloudflareError("还没有 Cloudflare token：在设置里填，或写进 ~/.cloudflare/env")
    zone_id = await _zone_id(token, name)
    state = await _routing(token, zone_id)
    if state.get("enabled") is False:
        try:
            await _cf("POST", f"/zones/{zone_id}/email/routing/enable", token, {})
        except CloudflareError:
            await _cf("POST", f"/zones/{zone_id}/email/routing/dns", token, {})
        try:
            await _cf("POST", f"/zones/{zone_id}/email/routing/dns", token, {"skip_wizard": True})
        except CloudflareError:
            pass
        state = await _routing(token, zone_id)
    await _cf(
        "PUT",
        f"/zones/{zone_id}/email/routing/rules/catch_all",
        token,
        {
            "name": f"{worker} catch-all",
            "enabled": True,
            "matchers": [{"type": "all"}],
            "actions": [{"type": "worker", "value": [worker]}],
        },
    )
    catch = await _catch_all(token, zone_id)
    actions = catch.get("actions") or []
    return {
        "routing": state.get("enabled") is not False,
        "catch_all": bool(catch.get("enabled")),
        "worker": (actions[0].get("value") or [""])[0] if actions and actions[0].get("type") == "worker" else "",
    }


async def disable_domain(keys: dict, name: str) -> dict:
    token = keys["cf_token"]
    if not token:
        raise CloudflareError("还没有 Cloudflare token")
    zone_id = await _zone_id(token, name)
    await _cf(
        "PUT",
        f"/zones/{zone_id}/email/routing/rules/catch_all",
        token,
        {"name": "disabled", "enabled": False, "matchers": [{"type": "all"}], "actions": []},
    )
    return {"routing": True, "catch_all": False, "worker": ""}


async def domain_state(keys: dict, name: str) -> dict:
    token, worker = keys["cf_token"], keys["worker"]
    if not token:
        raise CloudflareError("还没有 Cloudflare token")
    zone_id = await _zone_id(token, name)
    state = await _routing(token, zone_id)
    catch = await _catch_all(token, zone_id)
    actions = catch.get("actions") or []
    hooked = (actions[0].get("value") or [""])[0] if actions and actions[0].get("type") == "worker" else ""
    return {
        "routing": state.get("enabled") is not False,
        "routing_status": state.get("status") or "",
        "catch_all": bool(catch.get("enabled")),
        "worker": hooked,
        "ok": bool(state.get("enabled") is not False and catch.get("enabled") and hooked == worker),
    }
