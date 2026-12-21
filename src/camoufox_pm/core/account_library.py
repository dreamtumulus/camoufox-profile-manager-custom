"""The account library: one table of accounts, and the one form that fills it.

An account is an email, the proxy it goes out through and the machine its
browser pretends to be. All of it is in the one table `account_library`: no row
points at a profile, at a proxy of the proxy library, at a template or at a
group of the profiles page, and nothing there points here. A group is a name on
the rows, and a group's proxies are the proxies its rows use.

Accounts are added by a submission, kept in memory while its page is open: a
group, the emails, the proxies and the options every account gets. Its proxies
are checked first, a failed one up to three rounds; then the emails that can be
added take the proxies that passed, in order, beginning again when they run
out, and each is given a fingerprint and written as a row. What a check finds
is also written to the rows that already use the proxy.

The rules are in docs/superpowers/specs/2026-12-02-account-library-design.md.
Nothing here opens a browser: RPA onboarding does, from a row of this table.
"""

from __future__ import annotations

import asyncio
import builtins
import json
import re
import shutil
import sqlite3
import time
import unicodedata
import weakref
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from loguru import logger

from . import fingerprint_store, host_device, proxy_check
from .models import (
    BrowserSettings,
    Profile,
    ProxyConfig,
    WebRTCMode,
    email_key,
    generate_short_id,
    normalize_email,
)
from .proxy_import import _parse_line
from .proxy_inventory import (
    ProxyCredentialsUnavailable,
    _clear_password,
    _sanitize_check,
    _stored_password,
)

# How many emails, and how many proxies, one submission may hold.
MAX_LINES = 100
MAX_TEXT = 64_000
GROUP_MAX = 64
# A submission nobody asked about for this long is forgotten.
KEEP_SECONDS = 1800
# Where the browser data of the accounts is, under the data directory.
FOLDER = "account-library"
OS_NAMES = ("windows", "macos", "linux")
SOURCES = ("fpgen", "preset")
_LANGUAGE = re.compile(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*")
# How many machines are drawn for one account before it is left waiting. One
# drawn may be a machine another account has, or one this computer's graphics
# card cannot belong to: on a Mac with an Intel card two of three are, and of
# 200 accounts added there three took more than twelve draws, the most 18.
_FPGEN_ATTEMPTS = 30


class LibraryError(Exception):
    """Something the caller asked for cannot be done; `code` says what."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def initialize_tables(connection: sqlite3.Connection) -> None:
    # `seq` numbers the rows as they are added: the highest of a group is the
    # one added last, which is where its rotation goes on and whose options are
    # offered again. A batch shares one `created_at`, so the time cannot say.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS account_library (
            seq INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT NOT NULL UNIQUE,
            group_name TEXT NOT NULL,
            email TEXT NOT NULL,
            email_key TEXT NOT NULL,
            proxy_order INTEGER NOT NULL,
            proxy_type TEXT NOT NULL,
            proxy_server TEXT NOT NULL,
            proxy_username TEXT,
            proxy_password TEXT,
            os TEXT NOT NULL,
            fingerprint_source TEXT NOT NULL CHECK (fingerprint_source IN ('fpgen', 'preset')),
            languages TEXT NOT NULL,
            timezone TEXT,
            webrtc_mode TEXT NOT NULL,
            data_dir TEXT NOT NULL,
            fingerprint_preset_id TEXT,
            fpgen_sample TEXT,
            fingerprint TEXT NOT NULL,
            identity_key TEXT NOT NULL,
            browser_major INTEGER,
            user_agent TEXT,
            platform TEXT,
            hardware_concurrency INTEGER,
            device_memory INTEGER,
            max_touch_points INTEGER,
            font_count INTEGER,
            exit_ip TEXT,
            country TEXT,
            proxy_timezone TEXT,
            latency_ms INTEGER,
            proxy_ok INTEGER NOT NULL,
            proxy_error TEXT,
            checked_at TIMESTAMP,
            locked_by TEXT,
            lock_expires TIMESTAMP,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL,
            UNIQUE (group_name, email_key)
        )
    """)
    # A generated device belongs to one account. A real device preset may be
    # used again once every preset of its system has been: there are only so many.
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS account_library_generated_identity "
        "ON account_library (identity_key) WHERE fingerprint_source = 'fpgen'"
    )


# --- the rules, which need no database ------------------------------------------------


@dataclass(frozen=True)
class Options:
    """What is chosen once for every account of one submission."""

    os: str
    source: str
    # As kept and shown: "en-US, en".
    languages: str
    # None: the timezone follows the proxy.
    timezone: str | None
    webrtc: str


def read_options(
    os: str, source: str, languages: str, timezone: str | None, webrtc: str
) -> Options:
    def refuse(what: str) -> LibraryError:
        return LibraryError(422, "account_options_invalid", what)

    if os not in OS_NAMES:
        raise refuse("Choose Windows, macOS or Linux.")
    if source not in SOURCES:
        raise refuse("Choose fpgen or a real device preset.")
    tags = [tag.strip() for tag in languages.split(",") if tag.strip()]
    if not 1 <= len(tags) <= 10 or not all(_LANGUAGE.fullmatch(tag) for tag in tags):
        raise refuse("Enter languages such as en-US, en.")
    zone = (timezone or "").strip() or None
    if zone is not None:
        try:
            ZoneInfo(zone)
        except (KeyError, ValueError, OSError):
            raise refuse("Enter a timezone such as America/New_York, or leave it empty.") from None
    try:
        mode = WebRTCMode(webrtc).value
    except ValueError:
        raise refuse("Choose a WebRTC mode.") from None
    return Options(os=os, source=source, languages=", ".join(tags), timezone=zone, webrtc=mode)


def non_empty_lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def group_name(value: str) -> str:
    name = unicodedata.normalize("NFC", value).strip()
    if (
        not name
        or len(name) > GROUP_MAX
        or any(unicodedata.category(c).startswith("C") for c in name)
    ):
        raise LibraryError(
            422, "account_group_invalid", "Enter a group name of 1 to 64 characters."
        )
    return name


@dataclass
class EmailLine:
    n: int
    email: str
    # {"kind": "invalid" | "in_group" | "no_proxy" | "fingerprint" | "failed"}
    # or {"kind": "repeated", "line": n}.
    problem: dict[str, Any] | None = None
    # The proxy line it is given, once the proxies have their results.
    proxy: int | None = None
    state: str = "waiting"


def read_emails(lines: Sequence[str], in_group: Collection[str]) -> list[EmailLine]:
    """One email a line. A line that cannot be added says why and takes no turn:
    malformed, already in this group, or a repeat of an earlier line, of which
    the first is kept. The same email may be in another group."""
    first: dict[str, int] = {}
    result = []
    for n, raw in enumerate(lines, 1):
        try:
            email = normalize_email(raw)
        except ValueError:
            result.append(EmailLine(n, raw, {"kind": "invalid"}))
            continue
        key = email_key(email)
        if key in in_group:
            result.append(EmailLine(n, email, {"kind": "in_group"}))
        elif key in first:
            result.append(EmailLine(n, email, {"kind": "repeated", "line": first[key]}))
        else:
            first[key] = n
            result.append(EmailLine(n, email))
    return result


ProxyKey = tuple[str, str, str | None, str | None]


def proxy_key(config: ProxyConfig) -> ProxyKey:
    """What makes two proxies the same one: where it is and who signs in."""
    return (config.type.value, config.server, config.username or None, config.password or None)


def address(config: ProxyConfig) -> str:
    """A proxy as the list shows it: no user name, no password."""
    return f"{config.type.value}://{config.server}"


def masked(config: ProxyConfig) -> str:
    """A proxy as the preview shows it: the password is never sent back."""
    if not config.username:
        return address(config)
    secret = ":••••" if config.password else ""
    return f"{config.type.value}://{config.username}{secret}@{config.server}"


def masked_line(line: str) -> str:
    """A line that could not be read, with what may be a password taken out."""
    line = re.sub(r"//([^:@/\s]+):[^@/\s]+@", r"//\1:••••@", line[:300])
    return re.sub(r"^([^:/\s]+:\d{1,5}:[^:\s]+):\S+$", r"\1:••••", line)


@dataclass
class ProxyLine:
    # Its place in the preview: the line it was pasted on, or its place among the group's proxies.
    n: int
    display: str
    config: ProxyConfig | None = None
    # {"kind": "format"} or {"kind": "repeated", "line": n}.
    problem: dict[str, Any] | None = None
    # Its place in the group, when the group has it already.
    order: int | None = None
    state: str = "checking"
    round: int = 1
    # ok, ip, country, timezone, latency_ms, error, checked_at.
    outcome: dict[str, Any] | None = None


@dataclass
class CheckPlan:
    proxies: list[ProxyLine]
    # Where among `proxies` the rotation starts.
    start_at: int
    # False when the list was left empty and the group's own proxies are used.
    pasted: bool


def plan_check(
    own: Sequence[tuple[int, ProxyConfig]], last: ProxyKey | None, lines: Sequence[str]
) -> CheckPlan:
    """Which proxies a submission checks and uses.

    Proxies were pasted: only those, from the first, whether or not the group
    has others. The list was left empty: all the group's proxies (`own`, each
    with its place), each checked again, the rotation going on after the one
    given last (`last`).
    """
    if not lines:
        proxies = [
            ProxyLine(n, masked(config), config, order=order)
            for n, (order, config) in enumerate(own, 1)
        ]
        return CheckPlan(proxies, start_after(proxies, last), pasted=False)
    places = {proxy_key(config): order for order, config in own}
    first: dict[ProxyKey, int] = {}
    proxies = []
    for n, raw in enumerate(lines, 1):
        try:
            config = _parse_line(raw)
        except ValueError:
            proxies.append(ProxyLine(n, masked_line(raw), problem={"kind": "format"}, state="bad"))
            continue
        key = proxy_key(config)
        line = ProxyLine(n, masked(config), config, order=places.get(key))
        if key in first:
            line.problem, line.state = {"kind": "repeated", "line": first[key]}, "bad"
        else:
            first[key] = n
        proxies.append(line)
    return CheckPlan(proxies, 0, pasted=True)


def start_after(proxies: Sequence[ProxyLine], last: ProxyKey | None) -> int:
    """The place after the proxy given last; the first when it is not among them."""
    for index, proxy in enumerate(proxies):
        if proxy.config is not None and proxy_key(proxy.config) == last:
            return (index + 1) % len(proxies)
    return 0


def assign_proxies(
    emails: Sequence[EmailLine], proxies: Sequence[tuple[int, bool]], start_at: int
) -> dict[int, int]:
    """Which proxy each email gets: the emails that can be added take the proxies
    that passed (`proxies` is each line and whether it passed), in order,
    starting at `start_at` and beginning again when they run out. An email that
    cannot be added takes no turn; a proxy that failed has none. Answers email
    line → proxy line, empty when no proxy passed."""
    pool = [n for n, ok in [*proxies[start_at:], *proxies[:start_at]] if ok]
    given: dict[int, int] = {}
    if not pool:
        return given
    for email in emails:
        if email.problem is None:
            given[email.n] = pool[len(given) % len(pool)]
    return given


def proxy_orders(proxies: Sequence[ProxyLine], highest: int) -> dict[int, int]:
    """The place in the group of each proxy that passed: one the group has
    already keeps its place, the new ones follow the group's last (`highest`)."""
    orders = {}
    for proxy in proxies:
        if proxy.state != "ok":
            continue
        if proxy.order is None:
            highest += 1
        orders[proxy.n] = proxy.order if proxy.order is not None else highest
    return orders


def next_preset(catalogue: Sequence[str], uses: dict[str, int]) -> str | None:
    """The real device preset the next account gets: the first, in the
    catalogue's order, of those used least. So they are taken from the top
    down, and when every one has been used the first is taken again."""
    return min(catalogue, key=lambda preset_id: uses.get(preset_id, 0), default=None)


# --- a submission ---------------------------------------------------------------------


@dataclass
class Submission:
    id: str
    group: str
    options: Options
    email_lines: list[str]
    proxies: list[ProxyLine]
    start_at: int
    pasted: bool
    # "checking", "checked", "adding", "done".
    stage: str = "checking"
    # What became of each email, from the moment adding begins.
    emails: list[EmailLine] | None = None
    # The highest row number before anything was added: the rows after it are this submission's.
    fresh_after: int | None = None
    task: asyncio.Task | None = None
    touched: float = field(default_factory=time.monotonic)


class _State:
    """What one running application holds in memory for the library."""

    def __init__(self) -> None:
        self.submissions: dict[str, Submission] = {}
        # One submission adds at a time: each numbers a group's new proxies
        # after the group's last, and two at once would give out the same number.
        self.adding = asyncio.Lock()


_STATES: weakref.WeakKeyDictionary[Any, _State] = weakref.WeakKeyDictionary()


@dataclass
class _Identity:
    settings: BrowserSettings
    pin: dict[str, Any]
    sample: dict[str, Any] | None
    preset_id: str | None
    key: str
    device_memory: int | None
    max_touch_points: int | None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _screen_size(screen: Any) -> tuple[int | None, int | None]:
    """The width and the height of a screen written as `1440x900`."""
    width, _, height = str(screen or "").partition("x")
    if width.isdecimal() and height.isdecimal():
        return int(width), int(height)
    return None, None


def _whole(value: Any) -> int | None:
    return value if type(value) is int else None


class AccountLibrary:
    def __init__(self, manager):
        self.manager = manager
        self.connection = manager.storage.db._connection
        self.root = Path(manager.data_dir) / FOLDER
        self._state = _STATES.setdefault(manager, _State())

    # --- reading ----------------------------------------------------------------------

    def list(self) -> builtins.list[dict]:
        """Every account, in the order added. No password, no fingerprint."""
        rows = self.connection.execute(
            "SELECT seq, id, group_name, email, proxy_order, proxy_type, proxy_server, os, "
            "fingerprint_source, languages, timezone, webrtc_mode, fingerprint_preset_id, "
            "browser_major, hardware_concurrency, device_memory, exit_ip, country, latency_ms, "
            "proxy_ok, proxy_error, checked_at, created_at, "
            "(locked_by IS NOT NULL AND julianday(lock_expires) >= julianday('now')) AS busy "
            "FROM account_library ORDER BY seq"
        ).fetchall()
        return [
            {
                "id": row["id"],
                "seq": row["seq"],
                "group": row["group_name"],
                "email": row["email"],
                "proxy": f"{row['proxy_type']}://{row['proxy_server']}",
                "proxy_order": row["proxy_order"],
                "check": {
                    "ok": bool(row["proxy_ok"]),
                    "ip": row["exit_ip"],
                    "country": row["country"],
                    "latency_ms": row["latency_ms"],
                    "error": row["proxy_error"],
                    "checked_at": row["checked_at"],
                },
                "options": {
                    "os": row["os"],
                    "source": row["fingerprint_source"],
                    "languages": row["languages"],
                    "timezone": row["timezone"] or "",
                    "webrtc": row["webrtc_mode"],
                },
                "preset_id": row["fingerprint_preset_id"],
                "cores": row["hardware_concurrency"],
                "memory_gb": row["device_memory"],
                "browser_major": row["browser_major"],
                "added_at": row["created_at"],
                "busy": bool(row["busy"]),
            }
            for row in rows
        ]

    def _rows(self, group: str) -> builtins.list[sqlite3.Row]:
        return self.connection.execute(
            "SELECT seq, email_key, proxy_order, proxy_type, proxy_server, proxy_username, "
            "proxy_password FROM account_library WHERE group_name = ? ORDER BY seq",
            (group,),
        ).fetchall()

    @staticmethod
    def _config(row: sqlite3.Row) -> ProxyConfig:
        try:
            password = _clear_password(row["proxy_password"])
        except ProxyCredentialsUnavailable as exc:
            raise LibraryError(409, "account_credentials_unavailable", str(exc)) from None
        return ProxyConfig(
            type=row["proxy_type"],
            server=row["proxy_server"],
            username=row["proxy_username"],
            password=password,
        )

    def _own(self, rows: Sequence[sqlite3.Row]) -> builtins.list[tuple[int, ProxyConfig]]:
        """A group's proxies are the ones its accounts use, in the order they
        joined. One none of its accounts uses any more is no longer the group's."""
        seen: dict[ProxyKey, tuple[int, ProxyConfig]] = {}
        for row in rows:
            config = self._config(row)
            seen.setdefault(proxy_key(config), (row["proxy_order"], config))
        return sorted(seen.values(), key=lambda item: item[0])

    def _last(self, rows: Sequence[sqlite3.Row]) -> ProxyKey | None:
        return proxy_key(self._config(rows[-1])) if rows else None

    # --- checking the proxies ---------------------------------------------------------

    def start_check(
        self, group: str, emails_text: str, proxies_text: str, options: Options
    ) -> Submission:
        self._forget_old()
        if len(emails_text) > MAX_TEXT or len(proxies_text) > MAX_TEXT:
            raise LibraryError(422, "account_lines_invalid", "The pasted text is too long.")
        name = group_name(group)
        emails, proxies = non_empty_lines(emails_text), non_empty_lines(proxies_text)
        if not 1 <= len(emails) <= MAX_LINES or len(proxies) > MAX_LINES:
            raise LibraryError(
                422, "account_lines_invalid", "Paste 1 to 100 emails and at most 100 proxies."
            )
        if not fingerprint_store.can_resolve():
            raise LibraryError(
                409,
                "account_browser_missing",
                "The Camoufox browser is required to generate fingerprints. "
                "Open Settings → Browser setup and download it.",
            )
        rows = self._rows(name)
        plan = plan_check(self._own(rows), self._last(rows), proxies)
        if not plan.proxies:
            raise LibraryError(
                422, "account_proxies_missing", "A new group needs at least one proxy."
            )
        submission = Submission(
            id=generate_short_id(16),
            group=name,
            options=options,
            email_lines=emails,
            proxies=plan.proxies,
            start_at=plan.start_at,
            pasted=plan.pasted,
        )
        self._state.submissions[submission.id] = submission
        submission.task = asyncio.create_task(self._check(submission))
        return submission

    async def _check(self, submission: Submission) -> None:
        async def one(proxy: ProxyLine) -> None:
            assert proxy.config is not None
            started = datetime.now(timezone.utc)

            def began(number: int) -> None:
                proxy.round = number

            try:
                result = await proxy_check.check_with_retries(
                    proxy.config, BrowserSettings(), on_round=began
                )
                record = _sanitize_check(
                    proxy_check.record(result, checked_at=started), proxy.config
                )
            except Exception:  # noqa: BLE001 - a transport error may carry the proxy's credentials
                record = proxy_check.record(
                    proxy_check.ProxyCheckResult(
                        reachable=False, error="Proxy health check failed."
                    ),
                    checked_at=started,
                )
            proxy.outcome = {
                "ok": record.reachable,
                "ip": record.ip,
                "country": record.country,
                "timezone": record.timezone,
                "latency_ms": record.latency_ms,
                "error": None if record.reachable else record.error or "The proxy did not answer.",
                "checked_at": record.checked_at.isoformat(),
            }
            proxy.state = "ok" if record.reachable else "bad"
            # The result is the proxy's, whether or not anything is added after
            # it: the rows that use it say it at once.
            try:
                self._write_back(submission.group, proxy.config, proxy.outcome)
            except Exception as exc:  # noqa: BLE001 - the check itself still stands
                logger.warning(f"Account library: a check result was not written back: {exc}")

        try:
            await asyncio.gather(*(one(proxy) for proxy in submission.proxies if not proxy.problem))
        finally:
            for proxy in submission.proxies:
                if proxy.state == "checking":
                    proxy.state = "bad"
            submission.stage = "checked"

    def _write_back(self, group: str, config: ProxyConfig, outcome: dict[str, Any]) -> None:
        key = proxy_key(config)
        rows = [row["seq"] for row in self._rows(group) if proxy_key(self._config(row)) == key]
        if not rows:
            return
        marks = ",".join("?" * len(rows))
        with self.connection:
            if outcome["ok"]:
                self.connection.execute(
                    "UPDATE account_library SET exit_ip = ?, country = ?, proxy_timezone = ?, "
                    "latency_ms = ?, proxy_ok = 1, proxy_error = NULL, checked_at = ?, "
                    f"updated_at = ? WHERE seq IN ({marks})",
                    (
                        outcome["ip"],
                        outcome["country"],
                        outcome["timezone"],
                        outcome["latency_ms"],
                        outcome["checked_at"],
                        _now(),
                        *rows,
                    ),
                )
            else:
                # A failed check does not know the exit address: what was known
                # stays beside the reason.
                self.connection.execute(
                    "UPDATE account_library SET proxy_ok = 0, proxy_error = ?, checked_at = ?, "
                    f"updated_at = ? WHERE seq IN ({marks})",
                    (outcome["error"], outcome["checked_at"], _now(), *rows),
                )

    # --- what a submission looks like now ---------------------------------------------

    def get(self, submission_id: str) -> Submission:
        submission = self._state.submissions.get(submission_id)
        if submission is None:
            raise LibraryError(404, "account_check_not_found", "This check is no longer kept.")
        submission.touched = time.monotonic()
        return submission

    def _preview(self, submission: Submission) -> builtins.list[EmailLine]:
        """The emails as they would be added now, each with the proxy it would get."""
        rows = self._rows(submission.group)
        emails = read_emails(submission.email_lines, {row["email_key"] for row in rows})
        if submission.stage == "checking":
            return emails
        start_at = submission.start_at
        if not submission.pasted:
            start_at = start_after(submission.proxies, self._last(rows))
        passed = [(proxy.n, proxy.state == "ok") for proxy in submission.proxies]
        given = assign_proxies(emails, passed, start_at)
        for email in emails:
            if email.problem is None:
                email.proxy = given.get(email.n)
                if email.proxy is None:
                    email.problem = {"kind": "no_proxy"}
        return emails

    def snapshot(self, submission: Submission) -> dict[str, Any]:
        emails = submission.emails if submission.emails is not None else self._preview(submission)
        given: dict[int, int] = {}
        for email in emails:
            if email.proxy is not None and email.problem is None:
                given[email.proxy] = given.get(email.proxy, 0) + 1
        return {
            "id": submission.id,
            "group": submission.group,
            "stage": submission.stage,
            "pasted": submission.pasted,
            "rounds": proxy_check.CHECK_ROUNDS,
            "fresh_after": submission.fresh_after,
            "proxies": [
                {
                    "n": proxy.n,
                    "display": proxy.display,
                    "address": address(proxy.config) if proxy.config else None,
                    "problem": proxy.problem,
                    "state": proxy.state,
                    "round": proxy.round,
                    "check": proxy.outcome
                    and {
                        key: proxy.outcome[key]
                        for key in ("ok", "ip", "country", "latency_ms", "error")
                    },
                    "given": given.get(proxy.n, 0),
                }
                for proxy in submission.proxies
            ],
            "emails": [
                {
                    "n": email.n,
                    "email": email.email,
                    "problem": email.problem,
                    "proxy": email.proxy if email.problem is None else None,
                    "state": email.state,
                }
                for email in emails
            ],
        }

    def discard(self, submission_id: str) -> None:
        """Forget a submission whose page was left. One that is adding finishes first."""
        submission = self._state.submissions.get(submission_id)
        if submission is None:
            return
        if submission.stage == "adding":
            raise LibraryError(409, "account_check_adding", "The accounts are being added.")
        if submission.task is not None and not submission.task.done():
            submission.task.cancel()
        del self._state.submissions[submission_id]

    def _forget_old(self) -> None:
        limit = time.monotonic() - KEEP_SECONDS
        for submission in list(self._state.submissions.values()):
            if submission.touched < limit and submission.stage != "adding":
                if submission.task is not None and not submission.task.done():
                    submission.task.cancel()
                del self._state.submissions[submission.id]

    # --- adding -----------------------------------------------------------------------

    def start_add(self, submission: Submission) -> None:
        if submission.stage != "checked":
            raise LibraryError(
                409,
                "account_check_not_ready",
                "The proxies are still being checked."
                if submission.stage == "checking"
                else "These accounts were already added.",
            )
        emails = self._preview(submission)
        if not any(email.problem is None for email in emails):
            raise LibraryError(409, "account_nothing_to_add", "No email can be added.")
        for email in emails:
            if email.problem is None:
                email.state = "adding"
        submission.emails = emails
        submission.stage = "adding"
        submission.task = asyncio.create_task(self._add(submission))

    async def _add(self, submission: Submission) -> None:
        try:
            async with self._state.adding:
                await self._add_each(submission)
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, the page is told it ended
            logger.exception(f"Account library: adding to {submission.group!r} stopped: {exc}")
        finally:
            for email in submission.emails or []:
                if email.state == "adding":
                    email.state, email.problem = "waiting", {"kind": "failed"}
            submission.stage = "done"

    async def _add_each(self, submission: Submission) -> None:
        # Planned again, now that nobody else is adding: what the group holds
        # may have changed since the check.
        group, options = submission.group, submission.options
        rows = self._rows(group)
        own = self._own(rows)
        places = {proxy_key(config): order for order, config in own}
        for proxy in submission.proxies:
            if proxy.config is not None:
                proxy.order = places.get(proxy_key(proxy.config))
        orders = proxy_orders(submission.proxies, max(places.values(), default=0))
        emails = self._preview(submission)
        for email in emails:
            if email.problem is None:
                email.state = "adding"
        submission.emails = emails
        submission.fresh_after = self.connection.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM account_library"
        ).fetchone()[0]
        lines = {proxy.n: proxy for proxy in submission.proxies}
        for email in emails:
            if email.problem is not None or email.proxy is None:
                continue
            proxy = lines[email.proxy]
            assert proxy.config is not None and proxy.outcome is not None
            try:
                identity = await self._identity(options)
            except Exception as exc:  # noqa: BLE001 - one account's machine, not the submission
                logger.exception(f"Account library: no machine for an account of {group!r}: {exc}")
                identity = None
            if identity is None:
                email.state, email.problem = "waiting", {"kind": "fingerprint"}
                continue
            if self._insert(group, email.email, proxy, orders[proxy.n], options, identity):
                email.state = "added"
            else:
                email.state, email.problem = "waiting", {"kind": "in_group"}

    async def _identity(self, options: Options) -> _Identity | None:
        """The machine one account's browser is: generated, or a real device's."""
        chosen: dict[str, Any] = {
            "languages": [tag.strip() for tag in options.languages.split(",")],
            "timezone": options.timezone,
            "webrtc_mode": options.webrtc,
        }
        if options.source == "preset":
            catalogue = [entry["id"] for entry in fingerprint_store.list_presets(options.os)]
            uses = dict(
                self.connection.execute(
                    "SELECT fingerprint_preset_id, COUNT(*) FROM account_library "
                    "WHERE fingerprint_preset_id IS NOT NULL GROUP BY fingerprint_preset_id"
                ).fetchall()
            )
            preset_id = next_preset(catalogue, uses)
            preset = fingerprint_store.get_preset(preset_id) if preset_id else None
            if preset is None:
                return None
            described = fingerprint_store.describe_preset(preset)
            settings = BrowserSettings(
                os=options.os,
                hardware_concurrency=None,
                fingerprint_source="preset",
                fingerprint_preset_id=preset_id,
                **chosen,
            )
            if described.get("screen"):
                settings.screen = described["screen"]
            pin = await asyncio.to_thread(
                fingerprint_store.resolve, self._launch_options(settings), preset
            )
            if not pin:
                return None
            navigator = preset.get("navigator", {})
            return _Identity(
                settings=settings,
                pin=pin,
                sample=None,
                preset_id=preset_id,
                key=f"preset:{preset_id}",
                device_memory=_whole(navigator.get("deviceMemory")),
                max_touch_points=_whole(navigator.get("maxTouchPoints")),
            )
        for _ in range(_FPGEN_ATTEMPTS):
            # macOS has effectively one card in the catalogue; other systems
            # avoid the latest profile's card where alternatives exist.
            allow_same_gpu = options.os == "macos"
            drawn, sample = await self.manager.fingerprint_generator.generate_device(
                {"os": options.os},
                avoid_gpu=None
                if allow_same_gpu
                else fingerprint_store.latest_gpu(self.connection),
                any_gpu=allow_same_gpu,
            )
            # The page is shown this computer's card, not the one drawn: a
            # machine that card cannot belong to is drawn again.
            if not await asyncio.to_thread(
                host_device.fits_this_computer,
                self.manager.data_dir,
                options.os,
                drawn.hardware_concurrency,
                *_screen_size(drawn.screen),
            ):
                continue
            settings = BrowserSettings(
                **{**drawn.model_dump(), **chosen, "fingerprint_source": "fpgen"}
            )
            key = fingerprint_store._identity_key(settings.model_dump(), sample, None)
            if (
                key is None
                or self.connection.execute(
                    "SELECT 1 FROM account_library WHERE identity_key = ?", (key,)
                ).fetchone()
            ):
                continue
            # Resolved now, not at the first launch: the row holds the whole machine.
            pin = await asyncio.to_thread(
                fingerprint_store.resolve, self._launch_options(settings), None, sample
            )
            if not pin:
                return None
            return _Identity(
                settings=settings,
                pin=pin,
                sample=sample,
                preset_id=None,
                key=key,
                device_memory=settings.device_memory,
                max_touch_points=settings.max_touch_points,
            )
        return None

    @staticmethod
    def _launch_options(settings: BrowserSettings) -> dict[str, Any]:
        # The launch options of a profile with these settings: what the browser
        # is started with later, so what the fingerprint has to be resolved for.
        return Profile(name="account", browser_settings=settings).to_camoufox_launch_options()

    def _insert(
        self,
        group: str,
        email: str,
        proxy: ProxyLine,
        order: int,
        options: Options,
        identity: _Identity,
    ) -> bool:
        """Write one account. False when the group got this email meanwhile."""
        assert proxy.config is not None and proxy.outcome is not None
        account_id = generate_short_id()
        folder = self.root / f"account_{account_id}"
        folder.mkdir(parents=True, exist_ok=True)
        pin, outcome, now = identity.pin, proxy.outcome, _now()
        fonts = pin.get("fonts")
        try:
            with self.connection:
                self.connection.execute(
                    "INSERT INTO account_library (id, group_name, email, email_key, proxy_order, "
                    "proxy_type, proxy_server, proxy_username, proxy_password, os, "
                    "fingerprint_source, languages, timezone, webrtc_mode, data_dir, "
                    "fingerprint_preset_id, fpgen_sample, fingerprint, identity_key, "
                    "browser_major, user_agent, platform, hardware_concurrency, device_memory, "
                    "max_touch_points, font_count, exit_ip, country, proxy_timezone, latency_ms, "
                    "proxy_ok, proxy_error, checked_at, created_at, updated_at) "
                    "VALUES (" + ",".join("?" * 35) + ")",
                    (
                        account_id,
                        group,
                        email,
                        email_key(email),
                        order,
                        proxy.config.type.value,
                        proxy.config.server,
                        proxy.config.username or None,
                        _stored_password(proxy.config.password),
                        identity.settings.os,
                        options.source,
                        options.languages,
                        options.timezone,
                        options.webrtc,
                        f"{FOLDER}/{folder.name}",
                        identity.preset_id,
                        json.dumps(identity.sample) if identity.sample is not None else None,
                        json.dumps(pin),
                        identity.key,
                        fingerprint_store.browser_major(pin),
                        pin.get("navigator.userAgent"),
                        pin.get("navigator.platform"),
                        _whole(pin.get("navigator.hardwareConcurrency")),
                        identity.device_memory,
                        identity.max_touch_points,
                        len(fonts) if isinstance(fonts, list) else None,
                        outcome["ip"],
                        outcome["country"],
                        outcome["timezone"],
                        outcome["latency_ms"],
                        1,
                        None,
                        outcome["checked_at"],
                        now,
                        now,
                    ),
                )
        except sqlite3.IntegrityError:
            shutil.rmtree(folder, ignore_errors=True)
            if self.connection.execute(
                "SELECT 1 FROM account_library WHERE group_name = ? AND email_key = ?",
                (group, email_key(email)),
            ).fetchone():
                return False
            raise
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return True

    # --- deleting ---------------------------------------------------------------------

    async def delete(self, account_ids: Sequence[str]) -> dict[str, builtins.list]:
        """Delete accounts and their browser data. One whose browser is open stays."""
        result: dict[str, builtins.list] = {"deleted": [], "skipped": []}
        for account_id in dict.fromkeys(account_ids):
            row = self.connection.execute(
                "SELECT data_dir, "
                "(locked_by IS NOT NULL AND julianday(lock_expires) >= julianday('now')) AS busy "
                "FROM account_library WHERE id = ?",
                (account_id,),
            ).fetchone()
            if row is None:
                result["skipped"].append({"id": account_id, "reason": "not_found"})
                continue
            if row["busy"]:
                result["skipped"].append({"id": account_id, "reason": "busy"})
                continue
            with self.connection:
                gone = self.connection.execute(
                    "DELETE FROM account_library WHERE id = ? AND NOT "
                    "(locked_by IS NOT NULL AND julianday(lock_expires) >= julianday('now'))",
                    (account_id,),
                ).rowcount
            if not gone:
                result["skipped"].append({"id": account_id, "reason": "busy"})
                continue
            result["deleted"].append(account_id)
            folder = (Path(self.manager.data_dir) / row["data_dir"]).resolve()
            # Only ever a folder of this library: a stored path is not trusted to say where.
            if folder.parent == self.root.resolve() and folder.name == f"account_{account_id}":
                await asyncio.to_thread(shutil.rmtree, folder, True)
        return result
