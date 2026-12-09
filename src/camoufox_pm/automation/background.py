"""Background platform monitoring while the app is open.

Checks the engine for each identity's platform status on the interval saved in
the settings, records a sample, and pushes level regressions to Telegram. Does
nothing while the engine is not running: monitoring never starts the engine by
itself, so an idle app stays idle.
"""

from __future__ import annotations

import asyncio

from loguru import logger

from camoufox_pm.automation import monitor
from camoufox_pm.automation.engine import engine
from camoufox_pm.core.app_settings import AppSettings


def _interval(prefs: AppSettings) -> int:
    try:
        return max(30, min(3600, int(prefs.get("monitor_interval_seconds") or 120)))
    except (TypeError, ValueError):
        return 120


async def monitor_loop(storage) -> None:
    prefs = AppSettings(storage)
    monitor.ensure_tables(storage.db._connection)
    while True:
        interval = _interval(prefs)
        try:
            if engine.running:
                delta = await asyncio.to_thread(
                    engine.request, "GET", "/api/identities/delta", params={"since": 0}
                )
                identities = list((delta or {}).get("items") or [])
                connection = storage.db._connection
                rows = monitor.collect(identities)
                changes = monitor.changes(connection, rows)
                monitor.store(connection, rows)
                if changes and prefs.get("telegram_enabled") == "1":
                    token = prefs.get("telegram_bot_token") or ""
                    chat = prefs.get("telegram_chat_id") or ""
                    if token and chat:
                        result = await monitor.send_telegram(token, chat, monitor.telegram_text(changes))
                        if not result.get("ok"):
                            logger.warning(f"Telegram alert failed: {result.get('description')}")
        except Exception as exc:  # noqa: BLE001 - monitoring must never kill the app
            logger.warning(f"Platform monitor pass failed: {exc}")
        await asyncio.sleep(interval)
