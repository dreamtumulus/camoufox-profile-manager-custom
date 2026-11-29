"""What the RPA onboarding page keeps between visits.

The platform's address and a key, which systems are ticked, and what is filled
in for each. The address and key are one row in a table of its own rather than keys in `app_settings`: the key is a
credential, and nothing that lists settings should ever come across it.
"""

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from ..crypto import decrypt, encrypt

if TYPE_CHECKING:
    from ..database import StorageManager

_ENCRYPTED = "enc:"


def initialize_tables(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS rpa_onboarding_connection (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            url TEXT NOT NULL,
            key TEXT NOT NULL,
            preview TEXT NOT NULL,
            key_name TEXT,
            read_at TIMESTAMP NOT NULL,
            refused_at TIMESTAMP
        )
    """)
    # A tick is kept whether or not the platform has the system just now: one it
    # closes, or that goes away for a while, comes back ticked.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS rpa_onboarding_picked (
            code TEXT PRIMARY KEY,
            picked_at TIMESTAMP NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS rpa_onboarding_params (
            code TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )
    """)


def preview_of(key: str) -> str:
    """A key as it may be shown: its first twelve characters and its last four.

    A short key shows less, and a very short one nothing, so that what is
    shown never comes to most of the key.
    """
    if len(key) >= 24:
        return f"{key[:12]}…{key[-4:]}"
    if len(key) >= 12:
        return f"{key[:4]}…{key[-2:]}"
    return "…"


@dataclass(frozen=True)
class Connection:
    """The saved address and key as they may be shown: never the key itself."""

    url: str
    preview: str
    # What the platform calls the key; None when it did not say.
    key_name: str | None
    read_at: str
    # When the platform last refused the key; None while it is accepted.
    refused_at: str | None
    # False when the installation has no CPM_SECRET_KEY, so the key is kept as it was typed.
    encrypted: bool


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class RpaStore:
    def __init__(self, storage: "StorageManager"):
        self.connection = storage.db._connection

    def saved(self) -> Connection | None:
        row = self.connection.execute(
            "SELECT url, key, preview, key_name, read_at, refused_at FROM rpa_onboarding_connection"
        ).fetchone()
        if row is None:
            return None
        return Connection(
            url=row["url"],
            preview=row["preview"],
            key_name=row["key_name"],
            read_at=row["read_at"],
            refused_at=row["refused_at"],
            encrypted=str(row["key"]).startswith(_ENCRYPTED),
        )

    def credentials(self) -> tuple[str, str] | None:
        """The address and the key itself, for a request to the platform and for nothing else."""
        row = self.connection.execute("SELECT url, key FROM rpa_onboarding_connection").fetchone()
        return None if row is None else (str(row["url"]), decrypt(str(row["key"])))

    def save(self, url: str, key: str, key_name: str | None) -> None:
        """Keep an address and a key the platform has just accepted, in place of any other."""
        with self.connection:
            self.connection.execute(
                "INSERT INTO rpa_onboarding_connection (id, url, key, preview, key_name, read_at, "
                "refused_at) VALUES (1, ?, ?, ?, ?, ?, NULL) "
                "ON CONFLICT(id) DO UPDATE SET url = excluded.url, key = excluded.key, "
                "preview = excluded.preview, key_name = excluded.key_name, "
                "read_at = excluded.read_at, refused_at = NULL",
                (url, encrypt(key), preview_of(key), key_name, _now()),
            )

    def accepted(self, key_name: str | None) -> None:
        """The platform answered for the saved key: note when, and what it calls it."""
        with self.connection:
            self.connection.execute(
                "UPDATE rpa_onboarding_connection SET key_name = ?, read_at = ?, refused_at = NULL",
                (key_name, _now()),
            )

    def refused(self) -> None:
        """The platform no longer accepts the saved key. It stays, to be replaced."""
        with self.connection:
            self.connection.execute(
                "UPDATE rpa_onboarding_connection SET refused_at = ?", (_now(),)
            )

    # --- the systems chosen, and what is filled in for each -------------------------

    def picked(self) -> set[str]:
        """The codes of the systems ticked to onboard to."""
        return {
            str(row["code"])
            for row in self.connection.execute("SELECT code FROM rpa_onboarding_picked")
        }

    def set_picked(self, code: str, picked: bool) -> None:
        with self.connection:
            if picked:
                self.connection.execute(
                    "INSERT INTO rpa_onboarding_picked (code, picked_at) VALUES (?, ?) "
                    "ON CONFLICT(code) DO NOTHING",
                    (code, _now()),
                )
            else:
                self.connection.execute("DELETE FROM rpa_onboarding_picked WHERE code = ?", (code,))

    def values(self) -> dict[str, dict[str, str]]:
        """What is filled in for every system: { system: { parameter: value } }."""
        found: dict[str, dict[str, str]] = {}
        for row in self.connection.execute("SELECT code, value FROM rpa_onboarding_params"):
            try:
                value = json.loads(row["value"])
            except ValueError:
                continue
            if isinstance(value, dict):
                found[str(row["code"])] = {str(k): str(v) for k, v in value.items()}
        return found

    def save_values(self, code: str, values: dict[str, str]) -> None:
        """Keep what is filled in for one system, in place of what was."""
        with self.connection:
            self.connection.execute(
                "INSERT INTO rpa_onboarding_params (code, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(code) DO UPDATE SET value = excluded.value, "
                "updated_at = excluded.updated_at",
                (code, json.dumps(values, ensure_ascii=False), _now()),
            )
