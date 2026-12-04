"""Each onboarding's own lines, handed to the RPA platform once it is over.

A run of the trail ends when its queue row ends (auto), when its browser is no
longer watched (a press), when a press never came to be watched, when the same
account is pressed again, or when the app closes. A few seconds later, so that
the lines written while the browser closes are in it, the run is packed into
the body the platform asks for and kept in the database. One task sends what
is kept, one log at a time, with the saved address and key.

Nothing here stands in an onboarding's way: `finish` only sets a timer, the
sending has its own task and its own connection, and closing the app packs
and keeps but sends nothing. What cannot be sent is tried again for a week.

A run cut short by a forced quit was never packed, but its lines are in the
trail's files. When the desktop app starts, which is the only way of starting
that has the data folder to itself, such runs are packed from the files.

Nothing is shown on any page. What becomes of a log is written to the
application's log by its id, never with its contents or the account.
"""

import asyncio
import json
import re
import sys
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from loguru import logger

from ... import __version__
from . import platform, trail
from .store import RpaStore

#: How long after its end a run is packed: the browser's closing is written in between.
SETTLE_SECONDS = 5.0
#: True when this process has the data folder to itself; set by the desktop app.
single_instance = False

#: The platform takes 5000 lines and 1 MB; a body is kept under both.
MAX_BYTES = 900_000
#: How long a log that cannot be handed over is kept trying.
KEEP = timedelta(days=7)
#: How long to wait after each failure; the last goes on for every one after.
RETRY_AFTER = (60, 300, 900, 3600)
#: How long nothing is sent after the platform said it has no such route, or refused the key.
PAUSE = timedelta(hours=1)
#: How long the sender sleeps when nothing is due and nothing wakes it.
IDLE_SECONDS = 60.0

_RUN_ID = re.compile(r"[0-9a-f]{16}")
_STOPPED_BY = ("app_closed", "pressed_again")
_REFUSALS = {("press", "refused"), ("press", "skipped"), ("launch", "failed")}

_manager: Any = None
_task: asyncio.Task[None] | None = None
_wake: asyncio.Event | None = None
#: Runs that have ended and wait to be packed: {run id: (the timer, the run, how it ended)}.
_settling: dict[str, tuple[asyncio.TimerHandle, trail.Run, str | None]] = {}
#: Nothing is sent before this moment: the platform had no such route.
_paused_until: datetime | None = None
#: The key was refused: (the connection's `read_at` then, when to try again all the same).
_refused: tuple[str, datetime] | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.isoformat()


# --- when a run is over ------------------------------------------------------------


def finish(profile_id: str, ended_by: str | None = None, *, now: bool = False) -> None:
    """The account's run is over: pack it in a few seconds, or at once.

    Called on the onboarding's own path, so it does nothing that takes time
    and never raises. Telling of the same run twice changes nothing.
    """
    try:
        run = trail.run_of(profile_id)
        if run is not None:
            _end(run, ended_by, now=now)
    except Exception as exc:  # noqa: BLE001 - an upload that cannot begin is not an onboarding's failure
        logger.warning(f"Onboarding log not taken for upload: {type(exc).__name__}")


def _end(run: trail.Run, ended_by: str | None, *, now: bool = False) -> None:
    if _manager is None or run.taken:
        return
    waiting = _settling.get(run.run_id)
    if waiting is not None:
        if not now:
            return
        waiting[0].cancel()
        del _settling[run.run_id]
        # How it ended first is what is said of it.
        ended_by = waiting[2] or ended_by
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if now or loop is None:
        _keep_run(run, ended_by)
        return
    timer = loop.call_later(SETTLE_SECONDS, _settled, run.run_id)
    _settling[run.run_id] = (timer, run, ended_by)


def _settled(run_id: str) -> None:
    waiting = _settling.pop(run_id, None)
    if waiting is not None:
        _keep_run(waiting[1], waiting[2])


def _replaced(run: trail.Run) -> None:
    """A new press for the same account: the run before it is packed as it stands."""
    try:
        _end(run, "pressed_again", now=True)
    except Exception as exc:  # noqa: BLE001 - the press goes on
        logger.warning(f"Onboarding log not taken for upload: {type(exc).__name__}")


def _keep_run(run: trail.Run, ended_by: str | None) -> None:
    if run.taken:
        return
    texts, dropped = run.take()
    try:
        packed = pack([json.loads(text) for text in texts], dropped=dropped, ended_by=ended_by)
        if packed is not None and _keep(*packed) and _wake is not None:
            _wake.set()
    except Exception as exc:  # noqa: BLE001 - the lines are still in the trail's file
        logger.warning(f"Onboarding log {run.run_id} not kept for upload: {type(exc).__name__}")


# --- the body the platform asks for ------------------------------------------------


def _cut(value: Any, length: int) -> str | None:
    return value[:length] if isinstance(value, str) and value else None


def _os_name() -> str:
    if sys.platform == "darwin":
        return "macOS"
    return "Windows" if sys.platform == "win32" else "Linux"


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _systems(lines: list[dict[str, Any]]) -> list[dict[str, str | None]]:
    """Every system of the run, in the order first seen, with its order number and result."""
    found: dict[str, dict[str, str | None]] = {}

    def one(code: Any) -> dict[str, str | None] | None:
        name = _cut(code, 64)
        if name is None:
            return None
        return found.setdefault(
            name, {"system": name, "order_no": None, "result": None, "reason": None}
        )

    for line in lines:
        kind = (line.get("step"), line.get("event"))
        chosen = line.get("systems") if kind == ("press", "systems_chosen") else None
        for item in chosen if isinstance(chosen, list) else []:
            if isinstance(item, dict):
                one(item.get("code"))
        entry = one(line.get("system"))
        if entry is None:
            continue
        entry["order_no"] = _cut(line.get("order_no"), 64) or entry["order_no"]
        # A result that came is in `settle`/`result`; one that never came, in `record`/`written`.
        if kind == ("settle", "result") and _cut(line.get("record"), 64):
            entry["result"] = _cut(line.get("record"), 64)
            entry["reason"] = _cut(line.get("platform_reason"), 500)
        elif kind == ("record", "written") and _cut(line.get("result"), 64):
            entry["result"] = _cut(line.get("result"), 64)
            entry["reason"] = _cut(line.get("reason"), 500)
    return list(found.values())[:20]


def _outcome(
    lines: list[dict[str, Any]],
    systems: list[dict[str, str | None]],
    ended_by: str | None,
    recovered: bool,
) -> tuple[str, str | None]:
    """The run's result and why: the queue's own words when it said them, else from the systems."""
    for line in reversed(lines):
        if (line.get("step"), line.get("event")) == ("queue", "row_finished"):
            result = _cut(line.get("result"), 64)
            if result is not None:
                return result, _cut(line.get("reason"), 500)
            break
    for wanted in ("failed", "unknown"):
        for system in systems:
            if system["result"] == wanted:
                return wanted, system["system"]
    if systems and all(system["result"] == "done" for system in systems):
        return "done", None
    for line in reversed(lines):
        if (line.get("step"), line.get("event")) in _REFUSALS and _cut(line.get("reason"), 500):
            return "stopped", _cut(line.get("reason"), 500)
    if recovered:
        return "stopped", "interrupted"
    return "stopped", ended_by if ended_by in _STOPPED_BY else None


def pack(
    lines: list[dict[str, Any]],
    *,
    dropped: int = 0,
    ended_by: str | None = None,
    recovered: bool = False,
) -> tuple[str, dict[str, Any]] | None:
    """A run's id and the body to upload, from its lines alone; None when there is nothing to send.

    The same for a run that ended and for one read back from the files
    (`recovered`). `dropped` is how many lines were let go while it ran.
    """
    lines = [line for line in lines if isinstance(line, dict)]
    timed = [line["time"] for line in lines if isinstance(line.get("time"), str)]
    if not lines or not timed:
        return None
    first = lines[0]
    log_id = first.get("run_id")
    if not isinstance(log_id, str) or not _RUN_ID.fullmatch(log_id):
        return None
    systems = _systems(lines)
    result, reason = _outcome(lines, systems, ended_by, recovered)
    body: dict[str, Any] = {
        "kind": "rpa_onboarding",
        "client": {
            "name": "camoufox-profile-manager",
            "version": _cut(__version__, 64) or "unknown",
            "os": _os_name(),
        },
        "account": _cut(first.get("email"), 254),
        "trigger": _cut(first.get("trigger"), 32),
        "started_at": timed[0],
        "finished_at": timed[-1],
        "result": result,
        "reason": reason,
        "systems": systems,
    }
    body = {key: value for key, value in body.items() if value is not None}
    kept = trail.HEAD_LINES + trail.TAIL_LINES
    if len(lines) > kept:
        dropped += len(lines) - kept
        lines = lines[: trail.HEAD_LINES] + lines[-trail.TAIL_LINES :]
    # The lines between the first and the last go first when the body is too large.
    sizes = [len(_dump(line).encode("utf-8")) + 1 for line in lines]
    room = MAX_BYTES - len(_dump(body).encode("utf-8")) - 400
    total, cut = sum(sizes), 0
    while total > room and trail.HEAD_LINES + cut < len(lines):
        total -= sizes[trail.HEAD_LINES + cut]
        cut += 1
    lines = lines[: trail.HEAD_LINES] + lines[trail.HEAD_LINES + cut :]
    dropped += cut
    while total > room and len(lines) > 1:
        total -= len(_dump(lines.pop()).encode("utf-8")) + 1
        dropped += 1
    if dropped:
        at = min(trail.HEAD_LINES, len(lines))
        lines.insert(
            at,
            {
                "time": lines[at - 1].get("time"),
                "level": "WARNING",
                "run_id": log_id,
                "step": "upload",
                "event": "lines_dropped",
                "dropped": dropped,
            },
        )
    if recovered:
        lines.append(
            {
                "time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                "level": "INFO",
                "run_id": log_id,
                "step": "upload",
                "event": "recovered",
            }
        )
    body["lines"] = lines
    return log_id, body


# --- what waits to be sent ---------------------------------------------------------


def _db() -> Any:
    return _manager.storage.db._connection


def _keep(log_id: str, body: dict[str, Any]) -> bool:
    """Keep a packed run to be sent. False when this id was kept before: nothing is changed then."""
    now = _stamp(_now())
    with _db() as connection:
        cursor = connection.execute(
            "INSERT OR IGNORE INTO rpa_onboarding_log_upload "
            "(log_id, state, body, created_at, next_try_at) VALUES (?, 'pending', ?, ?, ?)",
            (log_id, _dump(body), now, now),
        )
    return cursor.rowcount == 1


def _close(log_id: str, state: str, why: str | None = None) -> None:
    """The log is dealt with. Its row stays, emptied, for as long as the files have the run."""
    with _db() as connection:
        connection.execute(
            "UPDATE rpa_onboarding_log_upload SET state = ?, body = NULL, next_try_at = NULL, "
            "last_error = ?, finished_at = ? WHERE log_id = ?",
            (state, why, _stamp(_now()), log_id),
        )


def _later(log_id: str, attempts: int, why: str) -> None:
    wait = RETRY_AFTER[min(attempts, len(RETRY_AFTER)) - 1]
    with _db() as connection:
        connection.execute(
            "UPDATE rpa_onboarding_log_upload SET attempts = ?, next_try_at = ?, last_error = ? "
            "WHERE log_id = ?",
            (attempts, _stamp(_now() + timedelta(seconds=wait)), why, log_id),
        )


def _expire() -> None:
    old = _stamp(_now() - KEEP)
    rows = (
        _db()
        .execute(
            "SELECT log_id FROM rpa_onboarding_log_upload "
            "WHERE state = 'pending' AND created_at <= ?",
            (old,),
        )
        .fetchall()
    )
    for row in rows:
        _close(row["log_id"], "abandoned", "expired")
        logger.warning(f"Onboarding log {row['log_id']} was not uploaded within a week: given up")


def _due() -> Any:
    return (
        _db()
        .execute(
            "SELECT log_id, body, attempts FROM rpa_onboarding_log_upload "
            "WHERE state = 'pending' AND body IS NOT NULL "
            "AND (next_try_at IS NULL OR next_try_at <= ?) ORDER BY created_at, log_id LIMIT 1",
            (_stamp(_now()),),
        )
        .fetchone()
    )


# --- sending -------------------------------------------------------------------------


async def _send_one() -> bool:
    """Send the oldest log that is due. False when there was nothing to send, or sending is held."""
    global _refused
    _expire()
    now = _now()
    if _paused_until is not None and now < _paused_until:
        return False
    store = RpaStore(_manager.storage)
    saved = store.saved()
    if saved is None or saved.refused_at:
        return False
    if _refused is not None:
        # Held until the connection is accepted again, or the hour is over.
        if saved.read_at == _refused[0] and now < _refused[1]:
            return False
        _refused = None
    row = _due()
    credentials = store.credentials() if row is not None else None
    if row is None or credentials is None:
        return False
    status, code = await platform.put_client_log(
        *credentials, row["log_id"], str(row["body"]).encode("utf-8")
    )
    _answered(row["log_id"], int(row["attempts"]), status, code, saved.read_at)
    return True


def _answered(log_id: str, attempts: int, status: int, code: str | None, read_at: str) -> None:
    global _paused_until, _refused
    said = f"{status} {code}" if code else str(status)
    if 200 <= status < 300 or (status == 409 and code == "CLIENT_LOG_EXISTS"):
        # Refused as already there: an earlier try got through and its answer was lost.
        _close(log_id, "uploaded")
        logger.info(f"Onboarding log {log_id} uploaded ({said})")
    elif status in (413, 422):
        _close(log_id, "abandoned", said)
        logger.warning(f"Onboarding log {log_id} was refused by the platform ({said}): given up")
    elif status in (401, 403):
        _refused = (read_at, _now() + PAUSE)
        logger.warning(f"Onboarding logs are not uploaded: the platform refused the key ({said})")
    elif status in (404, 405):
        _paused_until = _now() + PAUSE
        logger.info(f"The RPA platform takes no onboarding logs yet ({said}): asked again later")
    else:
        _later(log_id, attempts + 1, said)
        logger.info(f"Onboarding log {log_id} not uploaded ({said}), try {attempts + 1}")


async def _run() -> None:
    assert _wake is not None
    while True:
        try:
            sent = await _send_one()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad pass does not end the uploads
            logger.warning(f"Uploading onboarding logs failed: {type(exc).__name__}")
            sent = False
        if sent:
            continue
        _wake.clear()
        try:
            await asyncio.wait_for(_wake.wait(), IDLE_SECONDS)
        except asyncio.TimeoutError:
            pass


# --- start and stop ----------------------------------------------------------------


def _files(folder: Path) -> list[Path]:
    """The trail's files, the older first."""
    rolled = sorted(folder.glob(f"{trail.FILE_NAME}.*"))
    current = folder / trail.FILE_NAME
    return [path for path in [*rolled, current] if path.is_file()]


def _read_runs(folder: Path) -> dict[str, list[dict[str, Any]]]:
    """Every run in the trail's files that has an id of this version's, with its lines in order."""
    runs: dict[str, list[dict[str, Any]]] = {}
    for path in _files(folder):
        with path.open(encoding="utf-8", errors="replace") as lines:
            for text in lines:
                try:
                    line = json.loads(text)
                except ValueError:
                    continue  # A line cut short when the app was killed.
                run_id = line.get("run_id") if isinstance(line, dict) else None
                if isinstance(run_id, str) and _RUN_ID.fullmatch(run_id):
                    runs.setdefault(run_id, []).append(line)
    return runs


def _forget(in_files: Iterable[str]) -> None:
    """Drop the rows of logs dealt with whose runs are in no file any more."""
    here = set(in_files)
    rows = (
        _db()
        .execute(
            "SELECT log_id FROM rpa_onboarding_log_upload WHERE state IN ('uploaded', 'abandoned')"
        )
        .fetchall()
    )
    gone = [(row["log_id"],) for row in rows if row["log_id"] not in here]
    if gone:
        with _db() as connection:
            connection.executemany("DELETE FROM rpa_onboarding_log_upload WHERE log_id = ?", gone)


def _recover(runs: dict[str, list[dict[str, Any]]]) -> None:
    """Pack the runs that are in the files and were never kept: the app was killed under them."""
    known = {row["log_id"] for row in _db().execute("SELECT log_id FROM rpa_onboarding_log_upload")}
    for run_id, lines in runs.items():
        if run_id in known:
            continue
        packed = pack(lines, recovered=True)
        if packed is not None and _keep(*packed):
            logger.info(f"Onboarding log {run_id} was cut short: taken from the file")


async def start(manager: Any, folder: str | Path) -> None:
    """Begin taking runs and sending them. Called before anything can begin a run.

    Whatever fails here is written to the application's log and no more: the
    app starts all the same.
    """
    global _manager, _task, _wake
    try:
        reset()
        _manager = manager
        _wake = asyncio.Event()
        trail.on_replaced = _replaced
        try:
            runs = await asyncio.to_thread(_read_runs, Path(folder))
            _forget(runs)
            if single_instance:
                _recover(runs)
        except Exception as exc:  # noqa: BLE001 - what is kept is sent all the same
            logger.warning(f"Onboarding logs not read back from the files: {type(exc).__name__}")
        _task = asyncio.create_task(_run(), name="rpa-log-upload")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"Uploading onboarding logs did not start: {type(exc).__name__}")


async def stop() -> None:
    """The app is closing: pack and keep every run not taken yet, and send nothing."""
    task = _task
    try:
        for run in trail.open_runs():
            _end(run, "app_closed", now=True)
    except Exception as exc:  # noqa: BLE001 - closing goes on
        logger.warning(f"Onboarding logs not kept on closing: {type(exc).__name__}")
    reset()
    if task is not None:
        # A request under way is not waited for: its log stays to be sent next time.
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass


def reset() -> None:
    """Forget everything: the timers, the sender and what holds it. For closing, and for tests."""
    global _manager, _task, _wake, _paused_until, _refused
    for waiting in _settling.values():
        waiting[0].cancel()
    _settling.clear()
    if _task is not None:
        _task.cancel()
    if trail.on_replaced is _replaced:
        trail.on_replaced = None
    _manager = _task = _wake = None
    _paused_until = _refused = None
