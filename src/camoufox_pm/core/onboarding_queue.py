"""Onboarding a list of rows on its own, one row at a time.

A row is an account of the account library, kept by its id in the queue's
`profile_id` column, which was a profile's before the library. A row that is
no account's, as every row of a run started before it, is skipped.

The queue is kept in the database, so a restart continues where it stopped
instead of losing the list. One row runs at a time: the row's own browser is
opened, the sign-in is filled in and pressed the way a person would (see
`human_input`), the authorize link and code are handled by the watcher, and the
browser is closed before the next row. A failed row is marked and skipped; the
queue keeps going. Pausing takes effect between rows; stopping closes the row
that is running and cancels the rest.
"""

import asyncio
import contextvars
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from loguru import logger

from . import account_browser
from .app_settings import authentik_password, automation_enabled, human_level
from .rpa_onboarding import log_upload, platform, trail
from .rpa_onboarding.store import RpaStore
from .rpa_onboarding.targets import targets_for

#: How long one row may take, waiting for the authorize link and the code included.
ROW_TIMEOUT = 600.0
#: How long a standing challenge is given before the row is called one.
CHALLENGE_GRACE = 240.0
#: How often the queue and the watcher are asked whether anything moved.
POLL = 0.5
#: What a record's result can be when it is no longer going to change.
TERMINAL = ("done", "failed", "unknown")
#: Where a row's own browser is sent first, as the button on the page does.
CLAUDE = "https://claude.ai"
#: This process. A run carries the instance that is working it, so that another
#: instance can tell a live run from one whose process is gone.
INSTANCE = uuid.uuid4().hex
HEARTBEAT_SECONDS = 10.0
#: A heartbeat older than this means no live instance owns the run.
STALE_SECONDS = 30.0


class QueueError(Exception):
    """The queue cannot do what was asked; `code` is for the API, `status` for HTTP."""

    def __init__(self, message: str, code: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


Runner = Callable[[Any, str, str], Awaitable[tuple[str, str | None]]]

#: Which run of the queue and which of its rows is being worked, for the trail:
#: the row's own run on the trail begins inside `run_row`, which writes it there.
_QUEUE_ROW: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "rpa_queue_row", default=None
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fresh(stamp: str | None) -> bool:
    """Whether a heartbeat is recent enough to say its instance is still working."""
    if not stamp:
        return False
    try:
        seen = datetime.fromisoformat(str(stamp))
    except ValueError:
        return False
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - seen).total_seconds() < STALE_SECONDS


async def systems_readable(manager: Any) -> bool:
    """Whether the saved connection can be read just now."""
    credentials = RpaStore(manager.storage).credentials()
    if credentials is None:
        return False
    try:
        await platform.read_systems(*credentials)
    except Exception:  # noqa: BLE001 - unreadable is unreadable, whatever the reason
        return False
    return True


async def challenge_seen(manager: Any, profile_id: str) -> bool:
    """Whether any page of the row's browser is on a challenge or captcha."""
    session = manager.browser_sessions.active_sessions.get(profile_id)
    context = None if session is None else session.context
    if context is None:
        return False
    try:
        pages = [page for page in context.pages if not page.is_closed()]
    except Exception:  # noqa: BLE001 - a closed window is not a challenge
        return False
    words = ("challenge", "captcha", "turnstile", "arkose")
    for page in pages:
        if any(word in str(page.url).lower() for word in words):
            return True
        try:
            text = str(
                await page.evaluate("() => (document.body ? document.body.innerText : '')")
            ).lower()
        except Exception:  # noqa: BLE001 - a page between scripts says nothing
            continue
        if "verify you are human" in text or "performing security verification" in text:
            return True
    return False


def _untouched(progress: Any) -> bool:
    """Whether nothing has been done for a system yet: no passage has begun it."""
    return progress is None or progress.state == "waiting"


async def wait_for_result(
    manager: Any,
    profile_id: str,
    email: str,
    codes: list[str],
    seconds: float = ROW_TIMEOUT,
    after: int | None = None,
) -> tuple[str, str | None]:
    """Wait until every system of the row has a result, or the row runs out of time.

    With `after`, only records written after that record id count: a row that
    is gone through again must not be taken as finished by its earlier result.
    """
    from .rpa_onboarding import watch

    store = RpaStore(manager.storage)
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + seconds
    while loop.time() < deadline:
        if loop.time() - started >= CHALLENGE_GRACE and await challenge_seen(manager, profile_id):
            # A challenge that is still there after the click was tried is
            # not something this run can pass by waiting.
            return "challenge", "rpa_challenge"
        latest = store.latest_results([(profile_id, email)], after=after).get(profile_id, {})
        if all(latest.get(code) in TERMINAL for code in codes):
            results = {code: latest.get(code) for code in codes}
            if all(value == "done" for value in results.values()):
                return "done", None
            reason = next(
                (code for code, value in results.items() if value != "done"), "rpa_row_failed"
            )
            return "failed", reason
        watching = watch.of(manager).watches.get(profile_id)
        if not watching:
            return "failed", "rpa_browser_closed"
        # A retry whose page never got to /new writes no record; it says so in its progress.
        retry_task = getattr(watching, "retry_task", None)
        if retry_task is not None and retry_task.done() and not watching.running():
            said = [watching.progress.get(code) for code in codes]
            if said and all(one is not None and one.state == "failed" for one in said):
                return "failed", next(
                    (one.reason for one in said if one and one.reason), "rpa_retry_failed"
                )
        # The row's own sign-in did what it could and is stuck, and no system has
        # been begun: the page will not come to onboarding by waiting for it.
        if (
            retry_task is None
            and not watching.running()
            and all(_untouched(watching.progress.get(code)) for code in codes)
            and manager.browser_sessions.sign_in_gave_up(profile_id)
        ):
            return "failed", "rpa_sign_in_failed"
        await asyncio.sleep(POLL)
    return "timeout", "rpa_row_timeout"


async def run_row(manager: Any, profile_id: str, email: str) -> tuple[str, str | None]:
    """Onboard one row, start to finish, and close its browser whatever came of it."""
    from .rpa_onboarding import watch

    account = account_browser.find(manager, profile_id)
    began = trail.started()
    trail.begin(profile_id, "", getattr(account, "email", "") or email, "auto")
    # The row's first line, now that its run on the trail carries its address.
    trail.log(profile_id, "queue", "row_started", **(_QUEUE_ROW.get() or {}))
    if account is None:
        # Deleted from the account library since the list was made, or a
        # profile of a run started before the library.
        trail.log(profile_id, "press", "skipped", level="WARNING", reason="rpa_row_unavailable")
        return "skipped", "rpa_row_unavailable"
    automated = automation_enabled(manager.storage)
    sso_password = authentik_password(manager.storage) if automated else None
    trail.log(
        profile_id,
        "press",
        "pressed",
        automation=automated,
        sso_password_saved=bool(sso_password),
        human_level=human_level(manager.storage),
    )
    with trail.acting(profile_id):
        targets = await targets_for(manager, account)
    trail.log(
        profile_id,
        "press",
        "systems_chosen",
        ms=trail.ms_since(began),
        systems=trail.systems(targets),
    )
    if not targets:
        trail.log(profile_id, "press", "skipped", level="WARNING", reason="rpa_no_systems")
        return "skipped", "rpa_no_systems"
    store = RpaStore(manager.storage)
    latest = store.latest_results([(profile_id, account.email)]).get(profile_id, {})
    # An account that failed before has signed in already: it goes the retry's way,
    # from /new, signing in there when it has to. A plain open would wait for a
    # passage through sign-in that need not come.
    again = any(latest.get(target.code) in ("failed", "unknown") for target in targets)
    if again:
        trail.log(profile_id, "press", "via_retry", latest=latest)
    # What is written from here on is this run's result; what was there before is not.
    after = store.newest_record_id()
    try:
        launching = trail.started()
        try:
            await account_browser.open(manager, profile_id)
        except Exception as exc:
            trail.error(
                profile_id, "launch", "failed", exc, level="ERROR", ms=trail.ms_since(launching)
            )
            raise
        trail.log(
            profile_id,
            "launch",
            "launched",
            ms=trail.ms_since(launching),
            pid=trail.pid_of(manager, profile_id),
        )
        onboarding = watch.of(manager)
        watching = onboarding.watch(
            profile_id, account.email, targets, watch.SystemActor(), account.name
        )
        if again:
            if watching is None or not onboarding.retry_now(watching):
                trail.log(profile_id, "queue", "retry_not_started", level="WARNING")
                return "failed", "rpa_retry_busy"
        else:
            trail.log(
                profile_id,
                "start_page",
                "opening",
                url=CLAUDE,
                fill_email=automated,
            )
            # The page's sign-in runs in a task of its own, which writes to this row's trail.
            with trail.acting(profile_id):
                manager.browser_sessions.open_start_page(
                    profile_id,
                    CLAUDE,
                    email=account.email if automated else None,
                    sso_password=sso_password,
                    human_level=human_level(manager.storage),
                )
        waiting = trail.started()
        trail.log(profile_id, "queue", "waiting_for_result", timeout_s=ROW_TIMEOUT)
        state, reason = await wait_for_result(
            manager, profile_id, account.email, [target.code for target in targets], after=after
        )
        trail.log(
            profile_id,
            "queue",
            "result_waited",
            level="INFO" if state == "done" else "WARNING",
            result=state,
            reason=reason,
            ms=trail.ms_since(waiting),
        )
        if state in ("timeout", "failed") and await challenge_seen(manager, profile_id):
            trail.log(profile_id, "queue", "challenge_seen", level="WARNING", was=state)
            state, reason = "challenge", "rpa_challenge"
        if state in ("failed", "timeout", "challenge"):
            # A row with no record cannot be retried from the page; the failure
            # itself is worth a record, whatever the step that did not finish.
            latest = store.latest_results([(profile_id, account.email)], after=after).get(
                profile_id, {}
            )
            for target in targets:
                if latest.get(target.code) not in TERMINAL:
                    store.add_record(
                        profile_id,
                        account.name,
                        account.email,
                        target.code,
                        target.name,
                        "failed",
                        None,
                        reason=reason or "rpa_row_failed",
                    )
                    trail.log(
                        profile_id,
                        "record",
                        "written",
                        level="WARNING",
                        system=target.code,
                        result="failed",
                        reason=reason or "rpa_row_failed",
                    )
        return state, reason
    except asyncio.CancelledError:
        trail.log(profile_id, "queue", "row_cancelled", ms=trail.ms_since(began))
        raise
    except Exception as exc:
        trail.error(profile_id, "queue", "row_failed", exc, level="ERROR", ms=trail.ms_since(began))
        raise
    finally:
        try:
            await account_browser.close(manager, profile_id)
            trail.log(profile_id, "close", "row_browser_closed", total_ms=trail.ms_since(began))
        except Exception as exc:  # noqa: BLE001 - the row is over; the next one starts clean
            logger.info(f"Row {profile_id} browser not closed: {type(exc).__name__}")
            trail.error(profile_id, "close", "row_browser_not_closed", exc)


class OnboardingQueue:
    """The one auto-onboarding run of this installation."""

    def __init__(self, manager: Any, runner: Runner | None = None):
        self.manager = manager
        self._runner = runner or run_row
        self._task: asyncio.Task[None] | None = None
        self._retry_task: asyncio.Task[None] | None = None
        self._pause_requested = False
        self._stop_requested = False
        #: Rows in a row that ended on a challenge; two of them pause the queue.
        self._challenges = 0

    def _store(self) -> RpaStore:
        return RpaStore(self.manager.storage)

    # --- what the screen reads -------------------------------------------------------

    def status(self) -> dict[str, Any]:
        run = self._store().latest_run()
        if run is None:
            return {"state": "idle", "pause_reason": None, "run": None, "rows": []}
        rows = run.pop("rows")
        return {
            "state": run["state"],
            "pause_reason": run["pause_reason"],
            "run": run,
            "rows": rows,
        }

    # --- the three things a person can do --------------------------------------------

    async def start(self, rows: list[tuple[str, str]], group_id: str = "") -> dict[str, Any]:
        if not automation_enabled(self.manager.storage):
            raise QueueError("Automation is off", "rpa_automation_off")
        latest = self._store().latest_run()
        if latest is not None and latest["state"] in ("running", "paused"):
            raise QueueError("A queue is already running", "rpa_auto_busy")
        rows = [(profile_id, email) for profile_id, email in rows if profile_id and email]
        if not rows:
            raise QueueError("No rows to onboard", "rpa_no_rows")
        run_id = uuid.uuid4().hex
        self._store().save_run(run_id, group_id, rows)
        self._store().set_run(run_id, owner_instance=INSTANCE, heartbeat_at=_now())
        self._pause_requested = False
        self._stop_requested = False
        self._challenges = 0
        self._task = asyncio.create_task(self._work(run_id), name="rpa-auto-onboarding")
        return self.status()

    async def pause(self, reason: str = "paused") -> dict[str, Any]:
        run = self._store().latest_run()
        if run is None or run["state"] != "running":
            raise QueueError("The queue is not running", "rpa_auto_not_running")
        self._pause_requested = True
        self._store().set_run(run["id"], state="paused", pause_reason=reason)
        return self.status()

    async def resume(self) -> dict[str, Any]:
        if not automation_enabled(self.manager.storage):
            raise QueueError("Automation is off", "rpa_automation_off")
        run = self._store().latest_run()
        if run is None or run["state"] != "paused":
            raise QueueError("The queue is not paused", "rpa_auto_not_paused")
        self._pause_requested = False
        self._stop_requested = False
        self._challenges = 0
        self._store().set_run(
            run["id"],
            state="running",
            pause_reason=None,
            owner_instance=INSTANCE,
            heartbeat_at=_now(),
        )
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._work(run["id"]), name="rpa-auto-onboarding")
        return self.status()

    async def stop(self) -> dict[str, Any]:
        self._stop_requested = True
        run = self._store().latest_run()
        if run is None or run["state"] not in ("running", "paused"):
            # Nothing is being worked: the last run's own outcome is left alone.
            return self.status()
        row = self._store().running_row(run["id"])
        if row is not None:
            try:
                await account_browser.close(self.manager, row["profile_id"])
            except Exception as exc:  # noqa: BLE001 - it was already gone or is not ours
                logger.info(f"Stopped row browser not closed: {type(exc).__name__}")
        self._store().set_run(run["id"], state="cancelled", finished_at=_now())
        return self.status()

    # --- restart --------------------------------------------------------------------

    async def recover(self) -> None:
        """Pick up a run that was going when the process stopped."""
        run = self._store().latest_run()
        if (
            run is not None
            and run["state"] in ("running", "paused")
            and not any(
                account_browser.find(self.manager, row["profile_id"]) for row in run["rows"]
            )
        ):
            # A run none of whose rows is an account: one of profiles, started
            # before onboarding read the account library. It is not gone on with.
            self._store().set_run(run["id"], state="cancelled", finished_at=_now())
            return
        if run is None or run["state"] != "running":
            return
        # Another instance may be working this run right now: its heartbeat is
        # the only thing that says so, and it is not taken over while it is fresh.
        owner = run.get("owner_instance")
        if owner and owner != INSTANCE and _fresh(run.get("heartbeat_at")):
            # Its instance looks alive. It may be gone without its heartbeat
            # having gone stale yet, so the run is looked at again once that
            # can no longer be true.
            if self._retry_task is None or self._retry_task.done():
                self._retry_task = asyncio.create_task(
                    self._recover_later(), name="rpa-auto-recover"
                )
            return
        row = self._store().running_row(run["id"])
        if row is not None:
            # It may have taken an order or even created the account already:
            # it is not run again by itself; the person decides after retrying.
            self._store().set_row(
                run["id"],
                row["position"],
                state="interrupted",
                reason="restarted",
                finished_at=_now(),
            )
        if not automation_enabled(self.manager.storage):
            self._store().set_run(run["id"], state="paused", pause_reason="automation_off")
            return
        if not await systems_readable(self.manager):
            # No connection, or a platform that cannot be read: nothing to go on.
            self._store().set_run(run["id"], state="paused", pause_reason="disconnected")
            return
        self._pause_requested = False
        self._stop_requested = False
        self._challenges = 0
        self._store().set_run(run["id"], owner_instance=INSTANCE, heartbeat_at=_now())
        self._task = asyncio.create_task(self._work(run["id"]), name="rpa-auto-onboarding")

    async def _recover_later(self) -> None:
        """Look again after a heartbeat that looks alive has had time to go stale."""
        await asyncio.sleep(STALE_SECONDS + 1)
        await self.recover()

    async def shutdown(self) -> None:
        """The process is going away; leave the run as it was for `recover`."""
        self._stop_requested = True
        if self._retry_task is not None:
            self._retry_task.cancel()
            self._retry_task = None
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    # --- the loop --------------------------------------------------------------------

    async def _beat(self, run_id: str) -> None:
        """Keep saying this instance is still working the run."""
        while True:
            try:
                self._store().set_run(run_id, heartbeat_at=_now())
            except Exception as exc:  # noqa: BLE001 - a heartbeat is not worth a crash
                logger.info(f"Queue heartbeat not written: {type(exc).__name__}")
            await asyncio.sleep(HEARTBEAT_SECONDS)

    async def _work(self, run_id: str) -> None:
        store = self._store()
        beat = asyncio.create_task(self._beat(run_id), name="rpa-auto-heartbeat")
        try:
            while not self._stop_requested:
                if self._pause_requested:
                    await asyncio.sleep(POLL)
                    continue
                row = store.next_queued(run_id)
                if row is None:
                    store.set_run(run_id, state="done", finished_at=_now())
                    return
                if self._pause_requested:
                    continue
                store.set_row(run_id, row["position"], state="running", started_at=_now())
                token = _QUEUE_ROW.set({"queue_run": run_id, "position": row["position"] + 1})
                try:
                    state, reason = await self._runner(
                        self.manager, row["profile_id"], row["email"]
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a row that fails does not stop the queue
                    state, reason = "failed", type(exc).__name__
                finally:
                    _QUEUE_ROW.reset(token)
                store.set_row(
                    run_id, row["position"], state=state, reason=reason, finished_at=_now()
                )
                trail.log(
                    row["profile_id"],
                    "queue",
                    "row_finished",
                    level="INFO" if state == "done" else "WARNING",
                    queue_run=run_id,
                    position=row["position"] + 1,
                    result=state,
                    reason=reason,
                )
                # The row's log is uploaded later, on its own: the next row does not wait for it.
                log_upload.finish(row["profile_id"], "row_finished")
                logger.info(
                    f"Auto onboarding row {row['position'] + 1} for {row['profile_id']}: {state}"
                )
                self._challenges = self._challenges + 1 if state == "challenge" else 0
                if self._challenges >= 2:
                    self._pause_requested = True
                    store.set_run(run_id, state="paused", pause_reason="challenge")
                    return
        finally:
            beat.cancel()
            try:
                await beat
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


_QUEUES: dict[int, OnboardingQueue] = {}


def of(manager: Any) -> OnboardingQueue:
    """The one queue of this installation, made when first asked for."""
    return _QUEUES.setdefault(id(manager), OnboardingQueue(manager))
