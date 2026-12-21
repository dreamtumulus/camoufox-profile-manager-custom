"""Accounts of the account library, put straight into its table.

For the tests of what reads the library, RPA onboarding above all. No proxy is
checked and no fingerprint resolved: a row is written as adding the account
would have left it, with a small invented machine.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from camoufox_pm.core.account_library import FOLDER
from camoufox_pm.core.models import email_key, generate_short_id

# The machine every account put here is: a Mac, with a screen and a card of its own.
PIN = {
    "navigator.userAgent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:158.0) Gecko/20100101 Firefox/158.0"
    ),
    "navigator.platform": "MacIntel",
    "navigator.hardwareConcurrency": 8,
    "screen.width": 1920,
    "screen.height": 1080,
    "window.outerWidth": 1280,
    "webGl:renderer": "Apple M1, or similar",
    "fonts": ["Arial", "Menlo"],
}


def put(
    manager: Any,
    group: str,
    email: str,
    *,
    proxy: str = "http://192.0.2.1:8000",
    username: str | None = None,
    exit_ip: str | None = "203.0.113.18",
    ok: bool = True,
    zone: str | None = None,
    proxy_zone: str | None = "America/New_York",
    languages: str = "en-US, en",
    webrtc: str = "replace",
) -> dict[str, str]:
    """Add one account to a group and return its id, address and group.

    `manager` is anything with the storage and the data directory. `ok` is
    whether the proxy's last check passed, `exit_ip` where it came out then,
    `zone` the timezone chosen for the account (None: it follows the proxy)
    and `proxy_zone` the one that check found.
    """
    account_id = generate_short_id()
    kind, server = proxy.split("://", 1)
    now = datetime.now(timezone.utc).isoformat()
    connection = manager.storage.db._connection
    order = connection.execute(
        "SELECT COALESCE(MAX(proxy_order), 0) + 1 FROM account_library WHERE group_name = ?",
        (group,),
    ).fetchone()[0]
    with connection:
        connection.execute(
            "INSERT INTO account_library (id, group_name, email, email_key, proxy_order, "
            "proxy_type, proxy_server, proxy_username, proxy_password, os, fingerprint_source, "
            "languages, timezone, webrtc_mode, data_dir, fingerprint, identity_key, "
            "browser_major, hardware_concurrency, max_touch_points, exit_ip, country, "
            "proxy_timezone, latency_ms, proxy_ok, proxy_error, checked_at, created_at, "
            "updated_at) VALUES (" + ",".join("?" * 29) + ")",
            (
                account_id,
                group,
                email,
                email_key(email),
                order,
                kind,
                server,
                username,
                None,
                "macos",
                "fpgen",
                languages,
                zone,
                webrtc,
                f"{FOLDER}/account_{account_id}",
                json.dumps(PIN),
                f"test:{account_id}",
                158,
                8,
                0,
                exit_ip,
                "US" if exit_ip else None,
                proxy_zone,
                42 if exit_ip else None,
                1 if ok else 0,
                None if ok else "The proxy did not answer in time.",
                now,
                now,
                now,
            ),
        )
    (Path(manager.data_dir) / FOLDER / f"account_{account_id}").mkdir(parents=True, exist_ok=True)
    return {"id": account_id, "email": email, "group": group, "name": ""}


def remove(manager: Any, account_id: str) -> None:
    """Take an account out of the library, as deleting it on its page does to the row."""
    connection = manager.storage.db._connection
    with connection:
        connection.execute("DELETE FROM account_library WHERE id = ?", (account_id,))


def holder(manager: Any, account_id: str) -> str | None:
    """Who has the account's row just now: None when nobody has."""
    row = manager.storage.db._connection.execute(
        "SELECT locked_by FROM account_library WHERE id = ? "
        "AND julianday(lock_expires) >= julianday('now')",
        (account_id,),
    ).fetchone()
    return None if row is None else row["locked_by"]
