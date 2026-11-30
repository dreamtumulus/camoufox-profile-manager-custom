"""Onboarding, step two: when a row's browser goes from sign-in to onboarding, open the authorize link.

Pressing Onboard on a row opens the row's own browser (step one) and has it
watched from here. The watching reads the address of every tab of that
browser and nothing else of a page. When one tab that was on claude.ai/login
comes to claude.ai/onboarding, the systems that press was for are gone
through in order, one after the other:

1. an order number is asked of the RPA platform;
2. the system's authorize link is asked for with that number, again every few
   seconds while the platform says another order is ahead;
3. the link is opened in a new tab of the same browser.

A system that fails says why and the next one is gone on with. The watching
does not end with a round: every later passage from sign-in to onboarding
starts another, with new order numbers. It ends when the browser does.

The link is a one-time credential. It goes from the platform's answer to the
browser and is kept nowhere: not in the table of orders, not in a log.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlsplit

from loguru import logger

from ..onboarding import OnboardingError
from . import platform
from .scope import account_of
from .store import RpaStore

#: The site whose address is watched, and the two places on it that matter.
SITE = "claude.ai"
LOGIN, ONBOARDING = "/login", "/onboarding"
#: While the platform says another order is ahead: how often to ask again, and for how long.
RETRY_EVERY = 5.0
QUEUE_FOR = 600.0

State = Literal["waiting", "applying", "fetching", "queued", "opened", "failed"]


@dataclass(frozen=True)
class Target:
    """A system one press of Onboard is for, as the platform had it then."""

    code: str
    name: str
    version: str
    #: What to send for an order number; None for a system whose flows take none.
    order_apply: dict[str, str] | None
    params: dict[str, Any]


@dataclass
class Progress:
    """How far one row has come with one system."""

    state: State = "waiting"
    #: Why it failed, by this app's code.
    reason: str | None = None
    #: The platform's own words, when it was the platform that refused.
    message: str | None = None
    order_no: str | None = None


def place(url: str) -> Literal["login", "onboarding"] | None:
    """Whether an address is the site's sign-in page, its onboarding page, or neither."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return None
    if parts.scheme != "https" or (host[4:] if host.startswith("www.") else host) != SITE:
        return None
    for name, path in (("login", LOGIN), ("onboarding", ONBOARDING)):
        if parts.path == path or parts.path.startswith(path + "/"):
            return name  # type: ignore[return-value]
    return None


@dataclass
class Watch:
    """One row's browser, watched."""

    profile_id: str
    email: str
    context: Any
    targets: list[Target]
    #: Who pressed Onboard: the orders are taken in their name.
    actor: Any
    on_passage: Callable[["Watch"], None]
    progress: dict[str, Progress] = field(default_factory=dict)
    round: asyncio.Task[None] | None = None
    # The tabs that have been on the sign-in page and not yet come to onboarding.
    _from_login: set[Any] = field(default_factory=set)
    _tabs: set[Any] = field(default_factory=set)

    def attach(self) -> None:
        for page in list(getattr(self.context, "pages", [])):
            self._tab(page)
        self.context.on("page", self._tab)

    def _tab(self, page: Any) -> None:
        if page in self._tabs:
            return
        self._tabs.add(page)
        # Where it is now counts as having been there: a tab already on the
        # sign-in page when the watching starts has been on it.
        self._note(page, getattr(page, "url", ""), started=True)
        page.on("framenavigated", lambda frame: self._navigated(page, frame))
        page.on("close", lambda *_: self._forget(page))

    def _forget(self, page: Any) -> None:
        self._tabs.discard(page)
        self._from_login.discard(page)

    def _navigated(self, page: Any, frame: Any) -> None:
        # The address bar is the top frame's; a frame inside the page has its own.
        if getattr(frame, "parent_frame", None) is None:
            self._note(page, getattr(frame, "url", ""))

    def _note(self, page: Any, url: str, started: bool = False) -> None:
        where = place(url)
        if where == "login":
            self._from_login.add(page)
        elif where == "onboarding" and page in self._from_login and not started:
            # One passage: it has to be on the sign-in page again to count again.
            self._from_login.discard(page)
            self.on_passage(self)

    def on_onboarding(self) -> bool:
        """Whether a tab of the browser is on the onboarding page just now."""
        return any(place(getattr(page, "url", "")) == "onboarding" for page in self._tabs)

    def running(self) -> bool:
        return self.round is not None and not self.round.done()

    def retarget(self, targets: list[Target], actor: Any) -> None:
        """Another press of Onboard: the systems it is for from here on.

        What is known of a system that stays is kept; one that is new waits.
        """
        self.targets, self.actor = targets, actor
        self.progress = {
            target.code: self.progress.get(target.code, Progress()) for target in targets
        }


class Onboarding:
    """The rows being onboarded on this installation."""

    def __init__(self, manager: Any):
        self.manager = manager
        self.watches: dict[str, Watch] = {}

    def _store(self) -> RpaStore:
        return RpaStore(self.manager.storage)

    def _context(self, profile_id: str) -> Any:
        session = self.manager.browser_sessions.active_sessions.get(profile_id)
        return None if session is None else session.context

    def watch(self, profile_id: str, email: str, targets: list[Target], actor: Any) -> Watch | None:
        """Watch the browser running for a row, for these systems. None when none runs."""
        context = self._context(profile_id)
        if context is None:
            return None
        current = self.watches.get(profile_id)
        if current is not None and current.context is context:
            current.retarget(targets, actor)
            return current
        if current is not None:
            self._drop(profile_id)
        watching = Watch(profile_id, email, context, targets, actor, self._passage)
        watching.retarget(targets, actor)
        self.watches[profile_id] = watching
        watching.attach()
        context.on("close", lambda *_: self._drop(profile_id, context))
        return watching

    def _drop(self, profile_id: str, context: Any = None) -> None:
        watching = self.watches.get(profile_id)
        if watching is None or (context is not None and watching.context is not context):
            return
        del self.watches[profile_id]
        if watching.round is not None:
            watching.round.cancel()

    def progress(self) -> dict[str, dict[str, Progress]]:
        """How far every watched row has come, by profile and system.

        A row whose browser is gone is no longer watched and is not reported.
        """
        for profile_id, watching in list(self.watches.items()):
            if self._context(profile_id) is not watching.context:
                self._drop(profile_id)
        return {
            profile_id: dict(watching.progress) for profile_id, watching in self.watches.items()
        }

    # --- a round: every system the press was for, in order --------------------------

    def _passage(self, watching: Watch) -> None:
        # A round still under way is not joined by another: one order a system at a time.
        if not watching.running() and watching.targets:
            self._begin(watching, list(watching.targets))

    def retry(self, watching: Watch) -> bool:
        """Go through the systems that failed again, when the browser is on the onboarding page.

        The one case in which nothing has to pass from sign-in to onboarding
        first. False, with nothing started, when a round is under way, nothing
        failed, or no tab is on the onboarding page.
        """
        failed = [t for t in watching.targets if watching.progress[t.code].state == "failed"]
        if watching.running() or not failed or not watching.on_onboarding():
            return False
        self._begin(watching, failed)
        return True

    def _begin(self, watching: Watch, targets: list[Target]) -> None:
        watching.round = asyncio.get_running_loop().create_task(self._round(watching, targets))

    async def _round(self, watching: Watch, targets: list[Target]) -> None:
        for target in targets:
            if self.watches.get(watching.profile_id) is not watching:
                return
            await self._one(watching, target)

    async def _one(self, watching: Watch, target: Target) -> None:
        store = self._store()
        account = account_of(watching.profile_id, watching.email)
        if target.code in store.onboarded().get(account, set()):
            return
        progress = watching.progress[target.code] = Progress("applying")
        order_id: int | None = None
        try:
            credentials = store.credentials()
            if credentials is None:
                raise OnboardingError("No connection is saved", 409, "rpa_connection_missing")
            url, key = credentials
            if target.order_apply is not None:
                progress.order_no = await platform.apply_order(url, key, target.order_apply)
            order_id = store.add_order(
                watching.profile_id, watching.email, target.code, progress.order_no
            )
            progress.state = "fetching"
            waited, link = 0.0, None
            while link is None:
                kind, value = await platform.get_auth_link(
                    url, key, target.code, target.version, progress.order_no, target.params
                )
                if kind == "link":
                    link = value
                elif kind == "settled":
                    raise OnboardingError(
                        f"The order already has its result: {value}", 409, "rpa_order_settled"
                    )
                elif waited >= QUEUE_FOR:
                    raise OnboardingError("Still queued", 504, "rpa_queue_timeout")
                else:
                    progress.state = "queued"
                    await asyncio.sleep(RETRY_EVERY)
                    waited += RETRY_EVERY
            if not link.startswith("https://"):
                raise OnboardingError("The link is not an https address", 502, "rpa_link_invalid")
            opened = await self.manager.browser_sessions.open_page(watching.profile_id, link)
            if opened is None:
                raise OnboardingError("The browser is gone", 409, "rpa_browser_gone")
            progress.state = "opened"
            store.set_order_state(order_id, "opened")
            await self.manager.storage.append_audit(
                watching.actor, "open_rpa_auth_link", watching.profile_id
            )
            logger.info(
                f"Authorize link opened for profile {watching.profile_id} on {target.code} "
                f"(order {progress.order_no})"
            )
        except asyncio.CancelledError:
            raise
        except OnboardingError as exc:
            if isinstance(exc, platform.KeyRefused):
                store.refused()
            refused = isinstance(exc, platform.PlatformRefused)
            self._failed(
                store,
                order_id,
                watching,
                target,
                progress,
                exc.code,
                f"{exc.platform_code}: {exc}" if refused else None,  # type: ignore[attr-defined]
            )
        except Exception as exc:  # noqa: BLE001 - one system's failure must not end the round
            # The type only: what went wrong may quote the link.
            self._failed(store, order_id, watching, target, progress, "rpa_failed", None)
            logger.warning(f"Onboarding step two failed unexpectedly: {type(exc).__name__}")

    def _failed(
        self,
        store: RpaStore,
        order_id: int | None,
        watching: Watch,
        target: Target,
        progress: Progress,
        reason: str,
        message: str | None,
    ) -> None:
        progress.state, progress.reason, progress.message = "failed", reason, message
        if order_id is not None:
            store.set_order_state(order_id, "failed", reason)
        logger.info(
            f"No authorize link for profile {watching.profile_id} on {target.code}: {reason}"
        )

    async def shutdown(self) -> None:
        for profile_id in list(self.watches):
            self._drop(profile_id)


_onboarding: Onboarding | None = None


def of(manager: Any) -> Onboarding:
    """The rows being onboarded on the installation `manager` serves."""
    global _onboarding
    if _onboarding is None or _onboarding.manager is not manager:
        _onboarding = Onboarding(manager)
    return _onboarding


async def shutdown() -> None:
    if _onboarding is not None:
        await _onboarding.shutdown()
