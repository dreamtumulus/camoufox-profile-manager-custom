"""The browser of an account of the account library.

RPA onboarding opens it; nothing else does. Everything it is started with is
in the account's own row: its proxy, its data folder, its languages, timezone
and WebRTC mode, and the machine it is, resolved when the account was added.
No profile is read or written.

The row is taken while its browser runs, in its own `locked_by` and
`lock_expires`, by the holder that takes the leases of this process's
profiles: the session manager renews and hands back both alike (see
`renew_lease` and `release_lease` in core/database.py). An account whose row
is taken is shown as being onboarded and cannot be deleted.

A proxy is not checked before its account is onboarded. The browser is placed
by where the proxy comes out now, as a profile's is; when that cannot be
learned, by where it came out when it was last checked, and it is opened all
the same.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from camoucore.ip import valid_ipv4, valid_ipv6
from loguru import logger

from camoufox_pm.config import get_settings

from . import fingerprint_store, host_device, profile_cache, proxy_check
from .account_library import FOLDER
from .leases import ProfileLocked
from .models import BrowserSettings, Profile, ProxyConfig
from .proxy_inventory import _clear_password


class AccountNotFound(ValueError):
    """The account is not in the library: deleted, or never there."""

    def __init__(self, account_id: str):
        super().__init__(f"Account {account_id} is not in the account library")


@dataclass(frozen=True)
class Account:
    """What onboarding needs to know of an account: which row, and whose address."""

    id: str
    group: str
    email: str
    # Records and the onboarding trail have a place for what a profile was
    # called. An account is called by its address alone.
    name: str = ""


def _connection(manager: Any) -> sqlite3.Connection:
    return manager.storage.db._connection


def find(manager: Any, account_id: str) -> Account | None:
    row = (
        _connection(manager)
        .execute("SELECT id, group_name, email FROM account_library WHERE id = ?", (account_id,))
        .fetchone()
    )
    return None if row is None else Account(row["id"], row["group_name"], row["email"])


def data_folder(manager: Any, account_id: str) -> Path | None:
    """Where an account's browser data is; None for an id that is no account's.

    Only ever the folder this library made for the row: a stored path is not
    trusted to say where.
    """
    row = (
        _connection(manager)
        .execute("SELECT data_dir FROM account_library WHERE id = ?", (account_id,))
        .fetchone()
    )
    if row is None:
        return None
    root = (Path(manager.data_dir) / FOLDER).resolve()
    folder = (Path(manager.data_dir) / row["data_dir"]).resolve()
    if folder.parent != root or folder.name != f"account_{account_id}":
        raise ValueError("An account's browser data must be inside the account library's folder")
    return folder


def _proxy(row: sqlite3.Row) -> ProxyConfig:
    return ProxyConfig(
        type=row["proxy_type"],
        server=row["proxy_server"],
        username=row["proxy_username"],
        password=_clear_password(row["proxy_password"]),
    )


def launch_options(row: sqlite3.Row, folder: Path) -> dict[str, Any]:
    """What the browser of this row is started with, before it is placed.

    The options of a profile with the row's settings, as they were when the
    machine was resolved, under the machine itself: the row's own settings
    win, as a profile's do.
    """
    settings = BrowserSettings(
        os=row["os"],
        languages=[tag.strip() for tag in row["languages"].split(",") if tag.strip()],
        timezone=row["timezone"],
        webrtc_mode=row["webrtc_mode"],
        hardware_concurrency=row["hardware_concurrency"],
        max_touch_points=row["max_touch_points"] or 0,
        fingerprint_source=row["fingerprint_source"],
        fingerprint_preset_id=row["fingerprint_preset_id"],
    )
    profile = Profile(
        id=row["id"],
        name=row["email"],
        browser_settings=settings,
        proxy=_proxy(row),
        storage_path=str(folder),
    )
    options = profile.to_camoufox_launch_options()
    from .browser_defaults import apply_launch_defaults

    apply_launch_defaults(options)
    options["headless"] = False
    profile_cache.limit_disk_cache(options, get_settings().browser_cache_mb)
    pinned = fingerprint_store.normalize_screen_origin(json.loads(row["fingerprint"]))
    options["config"] = {**pinned, **options.get("config", {})}
    return options


async def place(row: sqlite3.Row, proxy: ProxyConfig, options: dict[str, Any]) -> None:
    """Give the browser its timezone, location and WebRTC address.

    From where the proxy comes out now. A proxy that does not answer is not a
    reason to refuse: the browser is then placed by the exit address the row
    holds from its last check, or, when that cannot be placed either, by the
    timezone that check found, with that address as the one WebRTC shows.
    """
    try:
        await proxy_check.prepare_proxy_geoip(proxy, options)
        await proxy_check.fill_what_geoip_would_have(proxy, options)
        return
    except ConnectionError as exc:
        logger.warning(f"Account {row['id']}: placed by its last check, not by its proxy: {exc}")
    config = options.setdefault("config", {})
    ip = row["exit_ip"]
    if ip and options.get("geoip") is True:
        try:
            await asyncio.to_thread(proxy_check.locate, ip)
            options["geoip"] = ip
            return
        except proxy_check.LocationUnavailable:
            pass
    options["geoip"] = False
    if "timezone" not in config and row["proxy_timezone"]:
        config["timezone"] = row["proxy_timezone"]
    # With geoip off nothing says which address WebRTC shows, and it would be
    # this computer's own. The exit address of the last check is given, as geoip
    # would have given it; with none known, WebRTC is off for this launch.
    if options.get("block_webrtc") or "webrtc:ipv4" in config or "webrtc:ipv6" in config:
        return
    if ip and valid_ipv4(ip):
        config["webrtc:ipv4"] = ip
        options.setdefault("firefox_user_prefs", {})["network.dns.disableIPv6"] = True
    elif ip and valid_ipv6(ip):
        config["webrtc:ipv6"] = ip
    else:
        options["block_webrtc"] = True


def _take(manager: Any, account_id: str) -> bool:
    connection = _connection(manager)
    # One statement whose WHERE carries the decision, as for a profile's lease:
    # free, run out, or ours already.
    taken = connection.execute(
        "UPDATE account_library SET locked_by = ?, "
        "lock_expires = datetime('now', '+' || ? || ' seconds') "
        "WHERE id = ? AND (locked_by IS NULL OR locked_by = ? "
        "OR julianday(lock_expires) < julianday('now'))",
        (manager.lease_holder, get_settings().lease_ttl, account_id, manager.lease_holder),
    ).rowcount
    connection.commit()
    return taken > 0


def _hand_back(manager: Any, account_id: str) -> None:
    try:
        connection = _connection(manager)
        connection.execute(
            "UPDATE account_library SET locked_by = NULL, lock_expires = NULL "
            "WHERE id = ? AND locked_by = ?",
            (account_id, manager.lease_holder),
        )
        connection.commit()
    except Exception as exc:  # noqa: BLE001 - never in the way of the error being handled
        logger.warning(f"Could not hand back account {account_id}: {exc}")


async def open(manager: Any, account_id: str) -> dict[str, Any]:  # noqa: A001 - open/close, as said
    """Start the account's browser, with a window, and take its row.

    `already_running` when this process has it open. Raises `AccountNotFound`
    for an id that is no account's, and `ProfileLocked` when another instance
    has the row.
    """
    from .browser_install import ensure_browser_ready

    ensure_browser_ready()
    sessions = manager.browser_sessions
    if not _take(manager, account_id):
        row = (
            _connection(manager)
            .execute("SELECT locked_by FROM account_library WHERE id = ?", (account_id,))
            .fetchone()
        )
        if row is None:
            raise AccountNotFound(account_id)
        raise ProfileLocked(account_id, row["locked_by"])
    # From here to a started browser the row is taken; whatever goes wrong, it
    # is handed back unless a browser of this row is up or coming up.
    try:
        if sessions.is_running(account_id):
            return {
                "status": "already_running",
                "process_id": sessions.active_sessions[account_id].process_id,
            }
        row = (
            _connection(manager)
            .execute("SELECT * FROM account_library WHERE id = ?", (account_id,))
            .fetchone()
        )
        folder = data_folder(manager, account_id)
        if row is None or folder is None:
            raise AccountNotFound(account_id)
        folder.mkdir(parents=True, exist_ok=True)
        options = launch_options(row, folder)
        # The screen is the machine's of the row, which tells it from another
        # account; its window fits this computer's display, in the middle of
        # it. On its own system the graphics card is this computer's: see
        # host_device.
        host_device.remember_gpu(manager.data_dir)
        pinned_os = fingerprint_store.pinned_os(options["config"])
        host_device.keep_its_screen(
            options,
            pinned_os,
            keep_gpu=host_device.has_supported_hardware_gpu(options["config"], pinned_os),
        )
        proxy = _proxy(row)
        await place(row, proxy, options)
        session = await sessions.launch(account_id, options)
    except (Exception, asyncio.CancelledError):
        if not sessions.is_live(account_id):
            _hand_back(manager, account_id)
        raise
    return {"status": "launched", "process_id": session.process_id}


async def close(manager: Any, account_id: str) -> bool:
    """Close the account's browser and hand its row back; False when none was open."""
    return bool(await manager.browser_sessions.close_and_release(account_id))
