"""What the RPA onboarding page keeps between visits.

The platform's address and a key, which systems are ticked, what is filled in
for each, the group chosen as the configuration scope, which accounts are on
which system, and the record of every onboarding. The address and key are one row in a table of its own rather
than keys in `app_settings`: the key is a credential, and nothing that lists
settings should ever come across it.
"""

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from ..crypto import decrypt, encrypt
from .scope import account_of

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
    # One scope for every system: a group. Kept even when the group is gone or
    # has nothing to list any more; whoever reads it decides what to show then.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS rpa_onboarding_scope (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            group_id TEXT NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )
    """)
    # An account is on a system or not: one row for each system it is on. The
    # address is kept in lower case. `profile_id`, here and in the tables below,
    # is the id of the account's row in the account library; in what was written
    # before onboarding read the library it is a profile's, with the address the
    # profile had, and those rows are kept as they are.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS rpa_onboarding_onboarded (
            profile_id TEXT NOT NULL,
            email TEXT NOT NULL,
            system TEXT NOT NULL,
            order_no TEXT,
            onboarded_at TIMESTAMP NOT NULL,
            PRIMARY KEY (profile_id, email, system)
        )
    """)
    # One row for each onboarding of one account to one system, and what came of
    # it. A record says what things were called then, so that it still reads
    # after the profile is renamed or deleted, or the system leaves the platform.
    # Rows are only ever added, so their ids run in the order they happened.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS rpa_onboarding_record (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TIMESTAMP NOT NULL,
            profile_id TEXT NOT NULL,
            profile_name TEXT NOT NULL,
            email TEXT NOT NULL,
            system TEXT NOT NULL,
            system_name TEXT NOT NULL,
            order_no TEXT,
            result TEXT NOT NULL CHECK (result IN ('done', 'failed', 'unknown')),
            reason TEXT
        )
    """)
    _records_with_reason(connection)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS rpa_onboarding_record_profile "
        "ON rpa_onboarding_record (profile_id, id)"
    )
    # An order taken on the platform for one account and one system, and how far
    # it has come here: "fetching" its link, "opened" in a tab, "submitting" its
    # code, then "succeeded", "create_failed" or "unknown"; or "failed" before a
    # code was handed over. The number is what the later steps go on with.
    # Neither the authorize link nor the code is kept, here or anywhere.
    _orders_without_state_check(connection)
    connection.execute(_ORDERS)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS rpa_onboarding_order_profile "
        "ON rpa_onboarding_order (profile_id, id)"
    )
    # The auto-onboarding queue: one run and its rows, kept so that a restart
    # continues where it stopped instead of losing the list. The run names the
    # group it was started from; the rows are the accounts, in list order.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS rpa_onboarding_queue_run (
            id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            pause_reason TEXT,
            scope_group_id TEXT NOT NULL DEFAULT '',
            owner_instance TEXT,
            heartbeat_at TIMESTAMP,
            created_at TIMESTAMP NOT NULL,
            started_at TIMESTAMP,
            finished_at TIMESTAMP,
            last_error TEXT
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS rpa_onboarding_queue_row (
            run_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            profile_id TEXT NOT NULL,
            email TEXT NOT NULL,
            state TEXT NOT NULL,
            reason TEXT,
            started_at TIMESTAMP,
            finished_at TIMESTAMP,
            PRIMARY KEY (run_id, position)
        )
    """)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS rpa_onboarding_queue_row_state "
        "ON rpa_onboarding_queue_row (run_id, state)"
    )
    # The log of one onboarding, waiting to be handed to the platform (`log_upload`):
    # "pending" with the request's body, then "uploaded" or "abandoned" with the
    # body emptied. The row stays for as long as the run is in the trail's files,
    # so that a start does not take a run already dealt with for one cut short.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS rpa_onboarding_log_upload (
            log_id TEXT PRIMARY KEY,
            state TEXT NOT NULL,
            body TEXT,
            created_at TIMESTAMP NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            next_try_at TIMESTAMP,
            last_error TEXT,
            finished_at TIMESTAMP
        )
    """)
    connection.execute(
        "CREATE INDEX IF NOT EXISTS rpa_onboarding_log_upload_due "
        "ON rpa_onboarding_log_upload (state, next_try_at)"
    )


_ORDERS = """
    CREATE TABLE IF NOT EXISTS rpa_onboarding_order (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TIMESTAMP NOT NULL,
        updated_at TIMESTAMP NOT NULL,
        profile_id TEXT NOT NULL,
        email TEXT NOT NULL,
        system TEXT NOT NULL,
        order_no TEXT,
        state TEXT NOT NULL,
        reason TEXT
    )
"""


def _orders_without_state_check(connection: sqlite3.Connection) -> None:
    """Rebuild a table of orders made while it held its states to a list of three.

    The first version of the table checked `state` against the states it knew
    then. The states are the code's to keep, so the check is gone: later ones
    need no rebuild. Every row is carried over as it is.
    """
    row = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'rpa_onboarding_order'"
    ).fetchone()
    if row is None or "CHECK" not in str(row[0]):
        return
    with connection:
        connection.execute("ALTER TABLE rpa_onboarding_order RENAME TO rpa_onboarding_order_old")
        connection.execute("DROP INDEX IF EXISTS rpa_onboarding_order_profile")
        connection.execute(_ORDERS)
        connection.execute(
            "INSERT INTO rpa_onboarding_order (id, created_at, updated_at, profile_id, email, "
            "system, order_no, state, reason) SELECT id, created_at, updated_at, profile_id, "
            "email, system, order_no, state, reason FROM rpa_onboarding_order_old"
        )
        connection.execute("DROP TABLE rpa_onboarding_order_old")


def _records_with_reason(connection: sqlite3.Connection) -> None:
    """Add the reason column to records made before it was kept.

    A record of a failure or an unknown result keeps the platform's own words;
    records made before this have none. `ALTER TABLE` keeps every row as it is.
    """
    names = {
        str(column["name"])
        for column in connection.execute("PRAGMA table_info(rpa_onboarding_record)")
    }
    if "reason" in names:
        return
    with connection:
        connection.execute("ALTER TABLE rpa_onboarding_record ADD COLUMN reason TEXT")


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

    # --- the configuration scope, and who is on which system ------------------------

    def scope(self) -> str | None:
        """The group chosen as the scope, or None when none was chosen.

        A group of the account library, told by its name. What was saved
        before the library is a profile group's id, which is no group's name.
        """
        row = self.connection.execute(
            "SELECT group_id FROM rpa_onboarding_scope WHERE id = 1"
        ).fetchone()
        return None if row is None else str(row["group_id"])

    def set_scope(self, group_id: str) -> None:
        with self.connection:
            self.connection.execute(
                "INSERT INTO rpa_onboarding_scope (id, group_id, updated_at) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET group_id = excluded.group_id, "
                "updated_at = excluded.updated_at",
                (group_id, _now()),
            )

    def onboarded(self) -> dict[tuple[str, str], set[str]]:
        """The systems each account is on: { (profile id, address): codes }."""
        found: dict[tuple[str, str], set[str]] = {}
        for row in self.connection.execute(
            "SELECT profile_id, email, system FROM rpa_onboarding_onboarded"
        ):
            found.setdefault((str(row["profile_id"]), str(row["email"])), set()).add(
                str(row["system"])
            )
        return found

    def newest_record_id(self) -> int:
        """The id of the newest record of all, 0 when there is none."""
        row = self.connection.execute(
            "SELECT COALESCE(MAX(id), 0) AS n FROM rpa_onboarding_record"
        ).fetchone()
        return int(row["n"])

    def latest_results(
        self, accounts: list[tuple[str, str]], after: int | None = None
    ) -> dict[str, dict[str, str]]:
        """The newest record's result for each system of these accounts.

        An account is its profile and its address together: a profile given a
        new address is another account, and the old address's records are not
        its results. A system that has not been tried for this address has no
        entry. "failed" or "unknown" while still not onboarded is what a retry
        is offered after.
        """
        pairs = sorted(
            {(str(profile_id), str(email or "").strip().lower()) for profile_id, email in accounts}
        )
        if not pairs:
            return {}
        where = " OR ".join("(profile_id = ? AND LOWER(email) = ?)" for _ in pairs)
        values: list[Any] = [value for pair in pairs for value in pair]
        if after is not None:
            # Only what was written since: an earlier run's result is not this one's.
            where = f"({where}) AND id > ?"
            values.append(after)
        rows = self.connection.execute(
            "SELECT record.profile_id, record.system, record.result "
            "FROM rpa_onboarding_record AS record "
            "JOIN (SELECT profile_id, LOWER(email) AS email, system, MAX(id) AS id "
            "FROM rpa_onboarding_record "
            f"WHERE {where} "
            "GROUP BY profile_id, LOWER(email), system) AS newest ON record.id = newest.id",
            values,
        )
        found: dict[str, dict[str, str]] = {}
        for row in rows:
            found.setdefault(str(row["profile_id"]), {})[str(row["system"])] = str(row["result"])
        return found

    def record_onboarded(
        self, profile_id: str, email: str, system: str, order_no: str | None = None
    ) -> None:
        """Note that this profile's account, under this address, is on a system.

        Called when the platform has created the account; what "onboarded"
        means is said in one place here, beside the reading of it.
        """
        with self.connection:
            self.connection.execute(
                "INSERT INTO rpa_onboarding_onboarded "
                "(profile_id, email, system, order_no, onboarded_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(profile_id, email, system) DO NOTHING",
                (*account_of(profile_id, email), system, order_no, _now()),
            )

    # --- the records ----------------------------------------------------------------

    def add_record(
        self,
        profile_id: str,
        profile_name: str,
        email: str,
        system: str,
        system_name: str,
        result: str,
        order_no: str | None = None,
        reason: str | None = None,
    ) -> int:
        """Record one onboarding of one account to one system; returns the record's id.

        `result` is "done", "failed" or "unknown"; `reason` is the platform's
        own words when it failed or gave no clear result, and None when the
        account was created. Called when the platform has a result for a code
        handed over. A record holds no key, authorization link or
        authorization code, and has no place for one.
        """
        with self.connection:
            cursor = self.connection.execute(
                "INSERT INTO rpa_onboarding_record "
                "(at, profile_id, profile_name, email, system, system_name, order_no, result, "
                "reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _now(),
                    profile_id,
                    profile_name,
                    email,
                    system,
                    system_name,
                    order_no,
                    result,
                    reason,
                ),
            )
        return int(cursor.lastrowid or 0)

    def records(
        self, allowed: set[str] | None, before: int | None = None, limit: int = 100
    ) -> tuple[list[dict[str, Any]], int, int]:
        """A page of the records, newest first, with how many there are and how many are left.

        `allowed` is the set of profile ids the caller may see, or None for
        all; records of other profiles are neither returned nor counted. That
        is for the records of profiles, from before the account library. A
        record of an account, which has no profile name, is seen by everyone
        who may read the records, whether or not the account is still there.
        `before` is the id of the last record of the page before this one.
        The third value is how many records are older than this page's last.
        """
        seen = ""
        seen_values: list[Any] = []
        if allowed is not None:
            seen = " AND (profile_name = '' OR profile_id IN (SELECT value FROM json_each(?)))"
            seen_values = [json.dumps(sorted(allowed))]

        def count(older_than: int | None) -> int:
            where, values = "1 = 1", seen_values
            if older_than is not None:
                where, values = "id < ?", [older_than, *seen_values]
            row = self.connection.execute(
                f"SELECT COUNT(*) AS n FROM rpa_onboarding_record WHERE {where}{seen}", values
            ).fetchone()
            return int(row["n"])

        rows = [
            dict(row)
            for row in self.connection.execute(
                "SELECT id, at, profile_id, profile_name, email, system, system_name, order_no, "
                f"result, reason FROM rpa_onboarding_record WHERE id < ?{seen} "
                "ORDER BY id DESC LIMIT ?",
                [before if before is not None else 2**62, *seen_values, limit],
            )
        ]
        return rows, count(None), count(rows[-1]["id"]) if rows else 0

    # --- the orders taken on the platform -------------------------------------------

    def add_order(self, profile_id: str, email: str, system: str, order_no: str | None) -> int:
        """Note an order just taken for this account and system; returns its id here.

        `order_no` is None for a system whose flows take no order number.
        """
        now = _now()
        with self.connection:
            cursor = self.connection.execute(
                "INSERT INTO rpa_onboarding_order "
                "(created_at, updated_at, profile_id, email, system, order_no, state) "
                "VALUES (?, ?, ?, ?, ?, ?, 'fetching')",
                (now, now, *account_of(profile_id, email), system, order_no),
            )
        return int(cursor.lastrowid or 0)

    def set_order_state(self, order_id: int, state: str, reason: str | None = None) -> None:
        """How far an order has come, and why when it did not get further."""
        with self.connection:
            self.connection.execute(
                "UPDATE rpa_onboarding_order SET state = ?, reason = ?, updated_at = ? WHERE id = ?",
                (state, reason, _now(), order_id),
            )

    def orders(self, profile_id: str) -> list[dict[str, Any]]:
        """The orders taken for a profile, newest first."""
        return [
            dict(row)
            for row in self.connection.execute(
                "SELECT id, created_at, updated_at, profile_id, email, system, order_no, state, "
                "reason FROM rpa_onboarding_order WHERE profile_id = ? ORDER BY id DESC",
                (profile_id,),
            )
        ]

    # --- the auto-onboarding queue ---------------------------------------------------

    def save_run(self, run_id: str, group_id: str, rows: list[tuple[str, str]]) -> None:
        """Keep a run and its accounts, in the order the list had them."""
        now = _now()
        with self.connection:
            self.connection.execute(
                "INSERT INTO rpa_onboarding_queue_run "
                "(id, state, scope_group_id, created_at, started_at) "
                "VALUES (?, 'running', ?, ?, ?)",
                (run_id, group_id, now, now),
            )
            self.connection.executemany(
                "INSERT INTO rpa_onboarding_queue_row "
                "(run_id, position, profile_id, email, state) VALUES (?, ?, ?, ?, 'queued')",
                [
                    (run_id, position, profile_id, email)
                    for position, (profile_id, email) in enumerate(rows)
                ],
            )

    def latest_run(self) -> dict[str, Any] | None:
        """The newest run with its rows, or None when no queue was ever started."""
        row = self.connection.execute(
            "SELECT id, state, pause_reason, scope_group_id, owner_instance, heartbeat_at, "
            "created_at, started_at, finished_at, last_error "
            "FROM rpa_onboarding_queue_run ORDER BY created_at DESC, rowid DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        run = dict(row)
        run["rows"] = self.rows(run["id"])
        return run

    def rows(self, run_id: str) -> list[dict[str, Any]]:
        return [
            dict(row)
            for row in self.connection.execute(
                "SELECT run_id, position, profile_id, email, state, reason, started_at, "
                "finished_at FROM rpa_onboarding_queue_row WHERE run_id = ? ORDER BY position",
                (run_id,),
            )
        ]

    def set_run(self, run_id: str, **fields: Any) -> None:
        """Change named columns of a run; the clock is set for finished or heartbeat."""
        allowed = {
            "state",
            "pause_reason",
            "owner_instance",
            "heartbeat_at",
            "started_at",
            "finished_at",
            "last_error",
        }
        chosen = {key: value for key, value in fields.items() if key in allowed}
        if not chosen:
            return
        assignments = ", ".join(f"{key} = ?" for key in chosen)
        with self.connection:
            self.connection.execute(
                f"UPDATE rpa_onboarding_queue_run SET {assignments} WHERE id = ?",
                (*chosen.values(), run_id),
            )

    def set_row(self, run_id: str, position: int, **fields: Any) -> None:
        allowed = {"state", "reason", "started_at", "finished_at"}
        chosen = {key: value for key, value in fields.items() if key in allowed}
        if not chosen:
            return
        assignments = ", ".join(f"{key} = ?" for key in chosen)
        with self.connection:
            self.connection.execute(
                f"UPDATE rpa_onboarding_queue_row SET {assignments} "
                "WHERE run_id = ? AND position = ?",
                (*chosen.values(), run_id, position),
            )

    def next_queued(self, run_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT run_id, position, profile_id, email, state FROM rpa_onboarding_queue_row "
            "WHERE run_id = ? AND state = 'queued' ORDER BY position LIMIT 1",
            (run_id,),
        ).fetchone()
        return None if row is None else dict(row)

    def running_row(self, run_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT run_id, position, profile_id, email, state FROM rpa_onboarding_queue_row "
            "WHERE run_id = ? AND state = 'running' ORDER BY position LIMIT 1",
            (run_id,),
        ).fetchone()
        return None if row is None else dict(row)

    def latest_reasons(self, accounts: list[tuple[str, str]]) -> dict[str, dict[str, str]]:
        """The newest record's reason for each system of these accounts, where one was kept."""
        pairs = sorted(
            {(str(profile_id), str(email or "").strip().lower()) for profile_id, email in accounts}
        )
        if not pairs:
            return {}
        where = " OR ".join("(profile_id = ? AND LOWER(email) = ?)" for _ in pairs)
        values = [value for pair in pairs for value in pair]
        rows = self.connection.execute(
            "SELECT record.profile_id, record.system, record.reason "
            "FROM rpa_onboarding_record AS record "
            "JOIN (SELECT profile_id, LOWER(email) AS email, system, MAX(id) AS id "
            "FROM rpa_onboarding_record "
            f"WHERE {where} "
            "GROUP BY profile_id, LOWER(email), system) AS newest ON record.id = newest.id",
            values,
        )
        found: dict[str, dict[str, str]] = {}
        for row in rows:
            if row["reason"]:
                found.setdefault(str(row["profile_id"]), {})[str(row["system"])] = str(
                    row["reason"]
                )
        return found
