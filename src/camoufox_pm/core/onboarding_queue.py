"""Onboarding a list of rows on its own, one row at a time.

The queue is kept in the database, so a restart continues where it stopped
instead of losing the list. One row runs at a time: the row's own browser is
opened, the sign-in is filled in and pressed the way a person would (see
`human_input`), the authorize link and code are handled by the watcher, and the
browser is closed before the next row. A failed row is marked and skipped; the
queue keeps going. Pausing takes effect between rows; stopping closes the row
that is running and cancels the rest.
"""

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from typing import Any

from loguru import logger

from .app_settings import authentik_password, automation_enabled, human_level
from .rpa_onboarding.store import RpaStore
from .rpa_onboarding.targets import targets_for

#: How long one row may take, waiting for the authorize link and the code included.
ROW_TIMEOUT = 300.0
#: How often the queue and the watcher are asked whether anything moved.
POLL = 0.5
#: What a record's result can be when it is no longer going to change.
TERMINAL = ("done", "failed", "unknown")
#: Where a row's own browser is sent first, as the button on the page does.
CLAUDE = "https://claude.ai"


class QueueError(Exception):
    """The queue cannot do what was asked; `code` is for the API, `status` for HTTP."""

    def __init__(self, message: str, code: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


Runner = Callable[[Any, str, str], Awaitable[tuple[str, str | None]]]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


async def wait_for_result(
    manager: Any,
    profile_id: str,
    email: str,
    codes: list[str],
    seconds: float = ROW_TIMEOUT,
) -> tuple[str, str | None]:
    """Wait until every system of the row has a result, or the row runs out of time."""
    from .rpa_onboarding import watch

    store = RpaStore(manager.storage)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while loop.time() < deadline:
        latest = store.latest_results([(profile_id, email)]).get(profile_id, {})
        if all(latest.get(code) in TERMINAL for code in codes):
            results = {code: latest.get(code) for code in codes}
            if all(value == "done" for value in results.values()):
                return "done", None
            reason = next(
                (code for code, value in results.items() if value != "done"), "rpa_row_failed"
            )
            return "failed", reason
        if not watch.of(manager).watches.get(profile_id):
            return "failed", "rpa_browser_closed"
        await asyncio.sleep(POLL)
    return "timeout", "rpa_row_timeout"


async def run_row(manager: Any, profile_id: str, email: str) -> tuple[str, str | None]:
    """Onboard one row, start to finish, and close its browser whatever came of it."""
    from .rpa_onboarding import watch

    profile = await manager.get_profile(profile_id)
    if profile is None or profile.deleted_at is not None or not profile.email or not profile.group:
        return "skipped", "rpa_row_unavailable"
    targets = await targets_for(manager, profile)
    if not targets:
        return "skipped", "rpa_no_systems"
    automated = automation_enabled(manager.storage)
    sso_password = authentik_password(manager.storage) if automated else None
    try:
        await manager.launch_browser(profile_id, headless=False)
        watch.of(manager).watch(profile_id, profile.email, targets, None, profile.name)
        manager.browser_sessions.open_start_page(
            profile_id,
            CLAUDE,
            email=profile.email if automated else None,
            sso_password=sso_password,
            human_level=human_level(manager.storage),
        )
        return await wait_for_result(
            manager, profile_id, profile.email, [target.code for target in targets]
        )
    finally:
        try:
            await manager.close_browser(profile_id)
        except Exception as exc:  # noqa: BLE001 - the row is over; the next one starts clean
            logger.info(f"Row {profile_id} browser not closed: {type(exc).__name__}")


class OnboardingQueue:
    """The one auto-onboarding run of this installation."""

    def __init__(self, manager: Any, runner: Runner | None = None):
        self.manager = manager
        self._runner = runner or run_row
        self._task: asyncio.Task[None] | None = None
        self._pause_requested = False
        self._stop_requested = False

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
        self._pause_requested = False
        self._stop_requested = False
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
        self._store().set_run(run["id"], state="running", pause_reason=None)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._work(run["id"]), name="rpa-auto-onboarding")
        return self.status()

    async def stop(self) -> dict[str, Any]:
        self._stop_requested = True
        run = self._store().latest_run()
        if run is None:
            return self.status()
        row = self._store().running_row(run["id"])
        if row is not None:
            try:
                await self.manager.close_browser(row["profile_id"])
            except Exception as exc:  # noqa: BLE001 - it was already gone or is not ours
                logger.info(f"Stopped row browser not closed: {type(exc).__name__}")
        self._store().set_run(run["id"], state="cancelled", finished_at=_now())
        return self.status()

    # --- restart --------------------------------------------------------------------

    async def recover(self) -> None:
        """Pick up a run that was going when the process stopped."""
        run = self._store().latest_run()
        if run is None or run["state"] != "running":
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
        self._pause_requested = False
        self._stop_requested = False
        self._task = asyncio.create_task(self._work(run["id"]), name="rpa-auto-onboarding")

    async def shutdown(self) -> None:
        """The process is going away; leave the run as it was for `recover`."""
        self._stop_requested = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    # --- the loop --------------------------------------------------------------------

    async def _work(self, run_id: str) -> None:
        store = self._store()
        while not self._stop_requested:
            if self._pause_requested:
                await asyncio.sleep(POLL)
                continue
            row = store.next_queued(run_id)
            if row is None:
                store.set_run(run_id, state="done", finished_at=_now())
                return
            store.set_row(run_id, row["position"], state="running", started_at=_now())
            try:
                state, reason = await self._runner(self.manager, row["profile_id"], row["email"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - a row that fails does not stop the queue
                state, reason = "failed", type(exc).__name__
            store.set_row(run_id, row["position"], state=state, reason=reason, finished_at=_now())
            logger.info(
                f"Auto onboarding row {row['position'] + 1} for {row['profile_id']}: {state}"
            )


_QUEUES: dict[int, OnboardingQueue] = {}


def of(manager: Any) -> OnboardingQueue:
    """The one queue of this installation, made when first asked for."""
    return _QUEUES.setdefault(id(manager), OnboardingQueue(manager))
