"""Onboarding a row, from its browser reaching onboarding to its account being created.

Pressing Onboard on a row opens the row's own browser (step one) and has it
watched from here. The watching reads addresses, and at one point the text of
one page; it presses and fills in nothing.

Step two. When one tab that was on claude.ai/login comes to
claude.ai/onboarding, the systems that press was for are gone through in
order, one after the other:

1. an order number is asked of the RPA platform;
2. the system's authorize link is asked for with that number, again every few
   seconds while the platform says another order is ahead;
3. the link is opened in a new tab of the same browser.

A system that fails says why and the next one is gone on with. Every later
passage from sign-in to onboarding starts another round, with new order
numbers.

Step three. The tab a link was opened in is watched on. When it has been on
claude.ai/oauth/authorize and comes to platform.claude.com/oauth/code/callback,
a press of that page's Copy code button is waited for. Then the code the page
shows is handed to the platform with the order's number. Once the platform has
a result, whichever it is, a record is written and the tab is closed; created,
the account is onboarded to that system. A refusal short of a result leaves
the tab open, to be pressed again.

The link and the code are credentials. Each goes from where it came to where
it is used and is kept nowhere: not in the table of orders, not in a log.
"""

import asyncio
import re
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from loguru import logger

from ..app_settings import authentik_password, automation_enabled, human_level
from ..human_input import human_click, human_for
from ..onboarding import OnboardingError
from . import log_upload, platform, trail
from .scope import account_of
from .store import RpaStore

#: Step two: the site whose sign-in is watched, and the two places on it that matter.
SITE = "claude.ai"
LOGIN, ONBOARDING = "/login", "/onboarding"
#: Step three: where a link is authorized, and where its code is then shown.
#: Links may be authorized on claude.ai or claude.com; callbacks land on either
#: of these hosts. A set, not one address: 1DayAPI uses claude.com.
AUTHORIZE = ((SITE, "/oauth/authorize"), ("claude.com", "/cai/oauth/authorize"))
CALLBACK = (
    ("platform.claude.com", "/oauth/code/callback"),
    ("console.anthropic.com", "/oauth/code/callback"),
)
#: Pages that end the onboarding instead of offering Authorize: the wording is
#: the site's own, matched in the page's visible text, and each says why.
PROBLEM_PAGES = (
    ("don’t have a seat", "rpa_no_seat"),
    ("don't have a seat", "rpa_no_seat"),
    ("ask your admin for one", "rpa_no_seat"),
    ("unable to access claude code", "rpa_claude_code_unavailable"),
    ("issue accessing claude code", "rpa_claude_code_unavailable"),
)
#: While the platform says another order is ahead: how often to ask again, and for how long.
RETRY_EVERY = 5.0
QUEUE_FOR = 600.0
#: A retry waits for the row's own signed-in home page before it asks for an order.
NEW_PATH = "/new"
NEW_URL = f"https://{SITE}{NEW_PATH}"
#: The page's main input: what is there once it has really loaded.
NEW_READY = "div[contenteditable='true'], textarea, [role='textbox']"
#: How long /new may take to load, and how long a sign-in may take first.
PAGE_LOAD_MS = 120_000
LOGIN_WAIT_MS = 600_000

# Run in the watched tab, apart from the page's own scripts, which see none of
# it. LISTEN counts presses of the button that reads "Copy code"; it listens on
# the document, so it does not matter when the button is drawn. It changes
# nothing of the page. COPIED says whether one was counted; TAKEN starts the
# count again; READ is the text the page shows.
LISTEN = """() => { if (window.__cpmCopies !== undefined) return; window.__cpmCopies = 0;
  document.addEventListener('click', event => {
    const button = event.target instanceof Element ? event.target.closest('button, [role=button]') : null;
    // The label is flanked by an aria-hidden icon glyph, so the button's text
    // is not exactly "Copy code"; the words are looked for within it. The
    // real page's label is English; the Chinese wording is taken as well.
    if (button && /copy\\s*code|复制\\s*代码/i.test(button.textContent || '')) window.__cpmCopies += 1;
  }, true); }"""
COPIED = "() => window.__cpmCopies > 0"
TAKEN = "() => { window.__cpmCopies = 0 }"
READ = "() => document.body ? document.body.innerText : ''"
#: How often the tab is asked whether the button was pressed, in milliseconds.
COPY_POLL_MS = 200
#: How often an automatic Authorize/Copy code button is looked for, in seconds,
#: and how long the page has to offer it.
AUTO_CLICK_POLL = 0.25
#: Let the authorize page finish painting before its button is pressed.
AUTHORIZE_SETTLE = 1.0
AUTO_CLICK_WAIT = 30.0

State = Literal[
    "waiting",
    "waiting_page",
    "waiting_login",
    "applying",
    "fetching",
    "queued",
    "opened",
    "awaiting_copy",
    "submitting",
    "onboarded",
    "unknown",
    "failed",
]
#: What a record says came of an onboarding, by the platform's word for it.
_RESULTS = {"succeeded": "done", "failed": "failed", "unknown": "unknown"}
_ORDER_STATES = {"succeeded": "succeeded", "failed": "create_failed", "unknown": "unknown"}


@dataclass(frozen=True)
class SystemActor:
    """Who a queued row's orders are taken for: the automation, not a person."""

    kind: str = "system"
    username: str | None = "auto-onboarding"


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
    #: The platform's own words, when it was the platform that refused or said why.
    message: str | None = None
    order_no: str | None = None


def at(url: str, host: str, path: str) -> bool:
    """Whether an address is that place on that site, or below it, over HTTPS."""
    try:
        parts = urlsplit(url)
        named = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme != "https" or (named[4:] if named.startswith("www.") else named) != host:
        return False
    return parts.path == path or parts.path.startswith(path + "/")


def at_any(url: str, places: tuple[tuple[str, str], ...]) -> bool:
    """Whether an address is any of these places."""
    return any(at(url, host, path) for host, path in places)


def _address(url: str) -> str:
    """An address safe to log: scheme, host and path, never the query or fragment."""
    parts = urlsplit(str(url or ""))
    if not parts.scheme:
        return str(url or "")
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def place(url: str) -> Literal["login", "onboarding"] | None:
    """Whether an address is the site's sign-in page, its onboarding page, or neither."""
    if at(url, SITE, LOGIN):
        return "login"
    return "onboarding" if at(url, SITE, ONBOARDING) else None


def at_new(url: str) -> bool:
    """Whether an address is the signed-in home page a retry waits for."""
    try:
        parts = urlsplit(url)
        named = parts.hostname or ""
    except ValueError:
        return False
    if parts.scheme != "https" or (named[4:] if named.startswith("www.") else named) != SITE:
        return False
    return parts.path.rstrip("/") == NEW_PATH


def retry_landed(url: str) -> bool:
    """Whether a retry's page is where orders may be taken: /new, or /onboarding.

    An account that has not been through Claude's own onboarding is sent on from
    /new to /onboarding once it is signed in; it can authorize a link all the same.
    """
    return at_new(url) or place(url) == "onboarding"


def state_of(link: str) -> str | None:
    """The `state` an authorize link carries: what its code will end with."""
    try:
        values = parse_qs(urlsplit(link).query).get("state") or []
    except ValueError:
        return None
    return values[0] if values and values[0] else None


def code_in(text: str, state: str | None) -> str | None:
    """The authorization code a page shows for the link of this state: `code#state`, whole.

    None when the page shows no such code, or more than one: a code of another
    link is not this order's, and is not to be handed over.
    """
    if not state:
        return None
    found = set(re.findall(rf"(?<!\S)[^\s#]+#{re.escape(state)}(?!\S)", text))
    return found.pop() if len(found) == 1 else None


#: What stands on either side of the "#" of a code: Claude Code's own code field takes nothing else.
_CODE_PART = r"[A-Za-z0-9._~-]{8,}"


def code_on(url: str, text: str, state: str | None) -> str | None:
    """The code the tab of a link shows, on the page its code is shown on.

    A link that names its state: the code that ends with it, as `code_in` reads
    it. Claude Code 2.1.331 and later hands out a short link
    (`…/oauth/authorize?z-…`) that names none. Then the state is the one the
    code page's own address carries (`…/oauth/code/callback?code=…&state=…`),
    and when that names none either, the one well-formed code the page shows.
    None anywhere but on the code page, and when the page shows no such code or
    more than one.
    """
    if state:
        return code_in(text, state)
    if not at_any(url, CALLBACK):
        return None
    shown = state_of(url)
    if shown:
        return code_in(text, shown)
    found = set(re.findall(rf"(?<!\S){_CODE_PART}#{_CODE_PART}(?!\S)", text))
    return found.pop() if len(found) == 1 else None


@dataclass(eq=False)
class LinkTab:
    """The tab a system's authorize link was opened in, and the order it belongs to."""

    page: Any
    target: Target
    order_id: int
    order_no: str | None
    #: The `state` of the link, kept in memory to tell its code by. None for a
    #: short link, whose code is told by the code page's own address (`code_on`).
    state: str | None
    authorized: bool = False
    submitting: bool = False
    settled: bool = False
    waiter: asyncio.Task[None] | None = None
    #: The one automatic click on this link's Authorize, and on its Copy code.
    auto_authorized: bool = False
    auto_copied: bool = False


def _link_log(watching: Any, tab: LinkTab, step: str, event: str, **fields: Any) -> None:
    """A line of the trail about a link's tab: its system, order and tab number with it.

    Like the trail itself, it never raises: whatever it cannot tell is left out.
    """
    who = getattr(watching, "profile_id", None)
    target = getattr(tab, "target", None)
    trail.log(
        who,
        step,
        event,
        system=getattr(target, "code", None),
        order_no=getattr(tab, "order_no", None),
        tab=trail.tab_of(who, getattr(tab, "page", None)) if who else None,
        **fields,
    )


def _link_error(
    watching: Any, tab: LinkTab, step: str, event: str, exc: BaseException, **fields: Any
) -> None:
    """An error about a link's tab: its type and where it went, never its message."""
    level = fields.pop("level", "WARNING")
    _link_log(
        watching,
        tab,
        step,
        event,
        level=level,
        error=type(exc).__name__,
        trace=trail.locations(exc),
        **fields,
    )


class _Looks:
    """What an automatic click saw at each look, written only when it changes.

    The button is looked for every quarter second; a line for each look would
    be a hundred and twenty for half a minute. A line is written when what is
    seen changes, and one when the looking ends, with how many looks it took.
    """

    def __init__(self, watching: Any, tab: LinkTab, step: str):
        self.watching, self.tab, self.step = watching, tab, step
        self.began = trail.started()
        self.looks = 0
        self.last: dict[str, Any] | None = None
        _link_log(watching, tab, step, "looking", url=getattr(tab.page, "url", ""))

    def saw(self, **seen: Any) -> None:
        self.looks += 1
        if seen != self.last:
            self.last = seen
            _link_log(
                self.watching,
                self.tab,
                self.step,
                "seen",
                looks=self.looks,
                ms=trail.ms_since(self.began),
                **seen,
            )

    def end(self, event: str, *, level: str = "INFO", **fields: Any) -> None:
        _link_log(
            self.watching,
            self.tab,
            self.step,
            event,
            level=level,
            looks=self.looks,
            ms=trail.ms_since(self.began),
            url=getattr(self.tab.page, "url", ""),
            **fields,
        )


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
    #: What the profile is called, for the record.
    name: str = ""
    #: Asked of every page that reaches /new or /onboarding: it may say why the account cannot go on.
    on_visit: Callable[["Watch", Any], None] | None = None
    #: One check at a time per row.
    checking: bool = False
    #: This row already ended because its page said it could not go on.
    refused: bool = False
    progress: dict[str, Progress] = field(default_factory=dict)
    round: asyncio.Task[None] | None = None
    #: The page work of a retry, before its round begins.
    retry_task: asyncio.Task[None] | None = None
    #: The automatic clicks this row has scheduled (one per link page).
    auto_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    #: The tab of each system's current link. A later link takes an earlier one's place.
    links: dict[str, LinkTab] = field(default_factory=dict)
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
        trail.log(
            self.profile_id,
            "navigate",
            "tab_seen",
            tab=trail.tab_of(self.profile_id, page),
            url=getattr(page, "url", ""),
        )
        # Where it is now counts as having been there: a tab already on the
        # sign-in page when the watching starts has been on it.
        self._note(page, getattr(page, "url", ""), started=True)
        logger.info(f"Tab for profile {self.profile_id} is at {_address(getattr(page, 'url', ''))}")
        page.on("framenavigated", lambda frame: self._navigated(page, frame))
        page.on("close", lambda *_: self._forget(page))

    def _forget(self, page: Any) -> None:
        trail.log(
            self.profile_id, "navigate", "tab_closed", tab=trail.tab_of(self.profile_id, page)
        )
        self._tabs.discard(page)
        self._from_login.discard(page)

    def _navigated(self, page: Any, frame: Any) -> None:
        # The address bar is the top frame's; a frame inside the page has its own.
        if getattr(frame, "parent_frame", None) is None:
            url = str(getattr(frame, "url", ""))
            logger.info(f"Tab for profile {self.profile_id} went to {_address(url)}")
            link = next((tab for tab in self.links.values() if tab.page is page), None)
            trail.log(
                self.profile_id,
                "navigate",
                "went_to",
                tab=trail.tab_of(self.profile_id, page),
                url=url,
                link_of=link.target.code if link is not None else None,
            )
            self._note(page, url)

    def _note(self, page: Any, url: str, started: bool = False) -> None:
        # A link tab may pass through claude.ai/login on its way to the
        # authorize page; that is not a new sign-in → onboarding passage.
        if any(page is tab.page for tab in self.links.values()):
            return
        where = place(url)
        if where == "login":
            if page not in self._from_login:
                trail.log(
                    self.profile_id,
                    "passage",
                    "on_sign_in",
                    tab=trail.tab_of(self.profile_id, page),
                    already_there=started,
                )
            self._from_login.add(page)
        elif not started and page in self._from_login and (where == "onboarding" or at_new(url)):
            # One passage: it has to be on the sign-in page again to count again.
            # An account that is already active lands on /new instead of
            # /onboarding; it is still signed in and can authorize the link.
            self._from_login.discard(page)
            trail.log(
                self.profile_id,
                "passage",
                "login_to_onboarding" if where == "onboarding" else "login_to_new",
                tab=trail.tab_of(self.profile_id, page),
                url=url,
            )
            self.on_passage(self)
        if self.on_visit is not None and (at_new(url) or where == "onboarding"):
            self.on_visit(self, page)

    def on_onboarding(self) -> bool:
        """Whether a tab of the browser is on the onboarding page just now."""
        return any(place(getattr(page, "url", "")) == "onboarding" for page in self._tabs)

    def running(self) -> bool:
        return self.round is not None and not self.round.done()

    def retarget(self, targets: list[Target], actor: Any, name: str = "") -> None:
        """Another press of Onboard: the systems it is for from here on.

        What is known of a system that stays is kept; one that is new waits. A
        system that is left out is forgotten, unless a link of it is already
        open: that link's code is still to be handed over, and its result
        recorded, though the system is no longer one of the press's.
        """
        self.targets, self.actor, self.name = targets, actor, name or self.name
        progress = {target.code: self.progress.get(target.code, Progress()) for target in targets}
        for code in self.links:
            if code not in progress and code in self.progress:
                progress[code] = self.progress[code]
        self.progress = progress

    def unlink(self, code: str | None = None) -> None:
        """Stop watching a system's link tab, or all of them. The tabs are left as they are."""
        for name in [code] if code is not None else list(self.links):
            tab = self.links.pop(name, None)
            if tab is not None and tab.waiter is not None:
                tab.waiter.cancel()


class Onboarding:
    """The rows being onboarded on this installation."""

    def __init__(self, manager: Any):
        self.manager = manager
        self.watches: dict[str, Watch] = {}
        # Held so that a code being handed over is not collected with its task.
        self._submits: set[asyncio.Task[None]] = set()

    def _store(self) -> RpaStore:
        return RpaStore(self.manager.storage)

    def _context(self, profile_id: str) -> Any:
        session = self.manager.browser_sessions.active_sessions.get(profile_id)
        return None if session is None else session.context

    def watch(
        self, profile_id: str, email: str, targets: list[Target], actor: Any, name: str = ""
    ) -> Watch | None:
        """Watch the browser running for a row, for these systems. None when none runs."""
        context = self._context(profile_id)
        if context is None:
            trail.log(profile_id, "watch", "no_browser", level="WARNING")
            return None
        current = self.watches.get(profile_id)
        if current is not None and current.context is context:
            current.retarget(targets, actor, name)
            trail.log(
                profile_id,
                "watch",
                "retargeted",
                systems=[target.code for target in targets],
                states={code: one.state for code, one in current.progress.items()},
                round_running=current.running(),
            )
            return current
        if current is not None:
            trail.log(profile_id, "watch", "browser_replaced")
            # The press goes on with the new browser: its run is not over.
            self._drop(profile_id, run_goes_on=True)
        watching = Watch(
            profile_id,
            email,
            context,
            targets,
            actor,
            self._passage,
            name,
            on_visit=self._visit,
        )
        watching.retarget(targets, actor, name)
        self.watches[profile_id] = watching
        trail.log(profile_id, "watch", "started", systems=[target.code for target in targets])
        watching.attach()
        context.on("close", lambda *_: self._drop(profile_id, context))
        return watching

    def _visit(self, watching: Watch, page: Any) -> None:
        """Look at a page that reached /new or /onboarding; it may say the account cannot go on."""
        if watching.checking or watching.refused:
            return
        watching.checking = True
        task = asyncio.create_task(self._check_visit(watching, page))
        self._submits.add(task)
        task.add_done_callback(self._submits.discard)

    async def _check_visit(self, watching: Watch, page: Any) -> None:
        began = trail.started()
        tab = trail.tab_of(watching.profile_id, page)
        trail.log(
            watching.profile_id, "visit_check", "looking", tab=tab, url=getattr(page, "url", "")
        )
        try:
            for _ in range(20):
                try:
                    text = str(
                        await page.evaluate("() => (document.body ? document.body.innerText : '')")
                    ).lower()
                except Exception:  # noqa: BLE001 - a page between scripts is asked again
                    await asyncio.sleep(0.5)
                    continue
                reason = None
                if "no seat" in text or "don't have a seat" in text or "don’t have a seat" in text:
                    reason = "rpa_no_seat"
                elif (
                    "unable to access claude code" in text or "issue accessing claude code" in text
                ):
                    reason = "rpa_claude_code_unavailable"
                if reason is not None:
                    trail.log(
                        watching.profile_id,
                        "visit_check",
                        "problem_found",
                        level="WARNING",
                        tab=tab,
                        reason=reason,
                        ms=trail.ms_since(began),
                    )
                    await self._refuse_watching(watching, reason)
                    return
                await asyncio.sleep(0.5)
            trail.log(
                watching.profile_id, "visit_check", "no_problem", tab=tab, ms=trail.ms_since(began)
            )
        finally:
            watching.checking = False

    async def _refuse_watching(self, watching: Watch, reason: str) -> None:
        """Every system of this row that has not settled cannot go on; record why and close."""
        if watching.refused:
            return
        watching.refused = True
        store = self._store()
        for target in watching.targets:
            progress = watching.progress.get(target.code)
            if progress is not None and progress.state in ("onboarded", "failed", "unknown"):
                continue
            if progress is not None:
                progress.state, progress.reason = "failed", reason
            store.add_record(
                watching.profile_id,
                watching.name,
                watching.email,
                target.code,
                target.name,
                "failed",
                None,
                reason=reason,
            )
        logger.info(f"Onboarding of profile {watching.profile_id} cannot go on: {reason}")
        trail.log(
            watching.profile_id,
            "visit_check",
            "row_ended",
            level="WARNING",
            reason=reason,
            states={code: one.state for code, one in watching.progress.items()},
        )
        try:
            await self.manager.browser_sessions.close_and_release(watching.profile_id)
            trail.log(watching.profile_id, "close", "browser_closed", reason=reason)
        except Exception as exc:  # noqa: BLE001 - the record is written; a stuck close is not one
            logger.info(f"Browser not closed after {reason}: {type(exc).__name__}")
            trail.error(watching.profile_id, "close", "browser_not_closed", exc, reason=reason)
        self._drop(watching.profile_id)

    def _drop(self, profile_id: str, context: Any = None, *, run_goes_on: bool = False) -> None:
        watching = self.watches.get(profile_id)
        if watching is None or (context is not None and watching.context is not context):
            return
        del self.watches[profile_id]
        trail.log(
            profile_id,
            "watch",
            "stopped",
            browser_closed=context is not None,
            states={code: one.state for code, one in watching.progress.items()},
        )
        # A press is over when its browser is no longer watched; its log is then
        # uploaded. A queue row is over when the queue says so, with its result.
        run = trail.run_of(profile_id)
        if not run_goes_on and run is not None and run.trigger != "auto":
            log_upload.finish(profile_id, "watch_stopped")
        # A round that closes the browser itself is not cancelled under its own feet.
        if watching.round is not None and watching.round is not asyncio.current_task():
            watching.round.cancel()
        if watching.retry_task is not None and watching.retry_task is not asyncio.current_task():
            watching.retry_task.cancel()
        for task in list(watching.auto_tasks):
            task.cancel()
        watching.unlink()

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

    # --- step two: a round, every system the press was for, in order ----------------

    def _passage(self, watching: Watch) -> None:
        # A round still under way is not joined by another: one order a system at a time.
        # Nor is a retry that waits for its own /new: a sign-in on its way there
        # passes /login → /new as well, and the retry begins the round itself.
        retrying = watching.retry_task is not None and not watching.retry_task.done()
        if not watching.running() and not retrying and watching.targets:
            self._begin(watching, list(watching.targets))
        else:
            trail.log(
                watching.profile_id,
                "round",
                "not_begun",
                reason="round_running"
                if watching.running()
                else "retry_waiting_for_its_page"
                if retrying
                else "no_systems",
            )

    def retry(self, watching: Watch) -> bool:
        """Go through the systems that failed again, when the browser is on the onboarding page.

        The one case in which nothing has to pass from sign-in to onboarding
        first. False, with nothing started, when a round is under way, nothing
        failed, or no tab is on the onboarding page.
        """
        failed = [t for t in watching.targets if watching.progress[t.code].state == "failed"]
        if watching.running() or not failed or not watching.on_onboarding():
            trail.log(
                watching.profile_id,
                "round",
                "failed_not_gone_through_again",
                round_running=watching.running(),
                failed=[t.code for t in failed],
                on_onboarding=watching.on_onboarding(),
            )
            return False
        self._begin(watching, failed)
        return True

    def _begin(self, watching: Watch, targets: list[Target]) -> None:
        trail.next_round(watching.profile_id)
        trail.log(
            watching.profile_id,
            "round",
            "begun",
            systems=[target.code for target in targets],
        )
        watching.round = asyncio.get_running_loop().create_task(self._round(watching, targets))

    # --- retry after a failed result: the page, then a new order and link ---------

    def retry_now(self, watching: Watch) -> bool:
        """Start a retry that waits for the row's own claude.ai/new, then takes new orders.

        The page work is a task, so the caller can answer at once and the page
        watches the progress. False when a round or another retry is already
        under way.
        """
        if self.watches.get(watching.profile_id) is not watching:
            trail.log(watching.profile_id, "retry_page", "not_started", reason="not_watched")
            return False
        if watching.running() or (
            watching.retry_task is not None and not watching.retry_task.done()
        ):
            trail.log(watching.profile_id, "retry_page", "not_started", reason="rpa_retry_busy")
            return False
        for progress in watching.progress.values():
            progress.state, progress.reason, progress.message = "waiting_page", None, None
        watching.retry_task = asyncio.get_running_loop().create_task(self._retry(watching))
        return True

    async def _retry(self, watching: Watch) -> None:
        """Wait for this retry's own /new page, then take the new orders and links.

        The page is the one this call navigates, not any tab that happens to be
        on /new: a manual visit, another tab, a page that was already there, or
        one that does not reach /new in time is not accepted. The same page sent
        on to /onboarding counts as well (an account Claude has not onboarded
        yet). Nothing is asked of the platform before the page has loaded.
        """
        targets = list(watching.targets)
        who = watching.profile_id
        began = trail.started()
        page: Any = None
        try:
            context = watching.context
            pages = list(getattr(context, "pages", []))
            page = pages[0] if pages else await context.new_page()
            tab = trail.tab_of(who, page)
            trail.log(who, "retry_page", "going_to_new", tab=tab, url=NEW_URL, new_tab=not pages)
            try:
                await page.goto(NEW_URL, wait_until="load", timeout=PAGE_LOAD_MS)
                trail.log(
                    who,
                    "retry_page",
                    "loaded",
                    tab=tab,
                    url=getattr(page, "url", ""),
                    ms=trail.ms_since(began),
                )
            except Exception as exc:  # noqa: BLE001 - the address may still be usable
                current = str(getattr(page, "url", ""))
                trail.error(
                    who,
                    "retry_page",
                    "load_did_not_finish",
                    exc,
                    level="INFO",
                    tab=tab,
                    url=current,
                    ms=trail.ms_since(began),
                )
                if not retry_landed(current) and place(current) != "login":
                    raise OnboardingError(
                        "claude.ai/new did not load", 502, "rpa_page_not_ready"
                    ) from None
            if retry_landed(str(getattr(page, "url", ""))):
                # Signed in already: as this row's address, or the browser kept
                # another account's sign-in (the profile was given a new address).
                # Another is signed out here, and this row's signed in below.
                from .. import browser_session

                with trail.acting(who):
                    account = await browser_session.ensure_account(page, watching.email)
                if account == "not_signed_out":
                    raise OnboardingError("Signed in as another account", 409, "rpa_wrong_account")
            if not retry_landed(str(getattr(page, "url", ""))):
                if place(str(getattr(page, "url", ""))) != "login":
                    raise OnboardingError("claude.ai/new did not load", 502, "rpa_page_not_ready")
                self._retry_state(watching, "waiting_login")
                signing_in = self._sign_in_for_retry(watching, page)
                trail.log(
                    who,
                    "retry_page",
                    "waiting_for_sign_in",
                    tab=tab,
                    automatic=signing_in is not None,
                )
                waited = trail.started()
                try:
                    # Signed out: the sign-in is done here when automation is on, or by
                    # the person; either way this page then comes back to /new, or
                    # on to /onboarding.
                    got_through = await _landed_or_gave_up(page, signing_in)
                except Exception:  # noqa: BLE001 - the wait timed out or the page went away
                    if signing_in is not None and not signing_in.done():
                        signing_in.cancel()
                    # A page closed under the wait is not a sign-in that took too long.
                    closed = _closed(watching, page)
                    if closed is not None:
                        raise closed from None
                    raise OnboardingError(
                        "Sign-in did not finish", 504, "rpa_login_timeout"
                    ) from None
                if not got_through:
                    # The automatic sign-in is stuck: the page is not waited for any longer.
                    raise OnboardingError("Sign-in did not get through", 502, "rpa_sign_in_failed")
                trail.log(who, "retry_page", "signed_in", tab=tab, ms=trail.ms_since(waited))
            waited = trail.started()
            landed = await self._retry_page_ready(page)
            trail.log(
                who,
                "retry_page",
                "ready",
                tab=tab,
                landed=landed,
                url=getattr(page, "url", ""),
                ms=trail.ms_since(waited),
                total_ms=trail.ms_since(began),
            )
            self._begin(watching, targets)
        except asyncio.CancelledError:
            trail.log(who, "retry_page", "cancelled", ms=trail.ms_since(began))
            raise
        except OnboardingError as exc:
            # A page that did not load because it was closed says so, not "not ready".
            if exc.code == "rpa_page_not_ready":
                exc = _closed(watching, page) or exc
            trail.log(
                who,
                "retry_page",
                "failed",
                level="WARNING",
                ms=trail.ms_since(began),
                url=getattr(page, "url", None),
                **trail.failure(exc),
            )
            self._retry_failed(watching, exc.code, _said(exc))
        except Exception as exc:  # noqa: BLE001 - the type only; a page may quote things
            logger.warning(
                f"Retry page failed for profile {watching.profile_id}: {type(exc).__name__}"
            )
            closed = _closed(watching, page)
            code = closed.code if closed is not None else "rpa_page_not_ready"
            trail.error(who, "retry_page", "failed", exc, ms=trail.ms_since(began), reason=code)
            self._retry_failed(watching, code, None)

    async def _retry_page_ready(self, page: Any) -> str:
        """Wait until the retry's page has loaded: /new with its input shown, or /onboarding.

        Returns which. /new can send a signed-in account on to /onboarding a
        moment later, so neither is waited for alone.
        """
        await page.wait_for_load_state("load", timeout=PAGE_LOAD_MS)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + PAGE_LOAD_MS / 1000
        while True:
            url = str(getattr(page, "url", ""))
            if place(url) == "onboarding":
                return "onboarding"
            if at_new(url):
                try:
                    await page.wait_for_selector(NEW_READY, timeout=2000)
                except Exception:  # noqa: BLE001 - not yet, or the page moved on: look again
                    pass
                else:
                    url = str(getattr(page, "url", ""))
                    if at_new(url):
                        return "new"
                    if place(url) == "onboarding":
                        return "onboarding"
            if loop.time() >= deadline:
                raise OnboardingError("claude.ai/new did not load", 502, "rpa_page_not_ready")
            await asyncio.sleep(0.25)

    def _sign_in_for_retry(self, watching: Watch, page: Any) -> asyncio.Task[Any] | None:
        """Sign the retry's page in, as a press of Onboard does, when automation is on.

        The address is this row's; the Authentik password is the shared one,
        and without it the identity provider's page is left for the person. It
        runs beside the wait for /new and is cancelled with the row. None when
        automation is off: the person signs in.
        """
        storage = self.manager.storage
        if not automation_enabled(storage):
            return None
        from .. import browser_session

        with trail.acting(watching.profile_id):
            task = asyncio.get_running_loop().create_task(
                browser_session.sign_in_on(
                    page,
                    f"https://{SITE}",
                    watching.email,
                    watching.profile_id,
                    authentik_password(storage),
                    human_level(storage),
                )
            )
        watching.auto_tasks.add(task)
        task.add_done_callback(watching.auto_tasks.discard)
        return task

    def _retry_state(self, watching: Watch, state: State) -> None:
        for progress in watching.progress.values():
            progress.state, progress.reason, progress.message = state, None, None

    def _retry_failed(self, watching: Watch, code: str, message: str | None) -> None:
        for progress in watching.progress.values():
            progress.state, progress.reason, progress.message = "failed", code, message
        logger.info(f"Retry not started for profile {watching.profile_id}: {code}")

    async def _round(self, watching: Watch, targets: list[Target]) -> None:
        for target in targets:
            if self.watches.get(watching.profile_id) is not watching:
                return
            # Pressed again since, leaving this system out: it is not gone through.
            if target.code not in {one.code for one in watching.targets}:
                continue
            await self._one(watching, target)
        trail.log(
            watching.profile_id,
            "round",
            "ended",
            states={code: one.state for code, one in watching.progress.items()},
        )
        # Every target may have failed before a code was ever handed over.
        await self._close_if_done(watching, round_over=True)

    async def _one(self, watching: Watch, target: Target) -> None:
        store = self._store()
        who = watching.profile_id
        account = account_of(watching.profile_id, watching.email)
        if target.code in store.onboarded().get(account, set()):
            trail.log(who, "system", "skipped", system=target.code, reason="already_onboarded")
            return
        # A system whose press has been replaced since is not gone on with.
        if target.code not in {one.code for one in watching.targets}:
            trail.log(
                who, "system", "skipped", system=target.code, reason="left_out_by_a_later_press"
            )
            return
        trail.log(who, "system", "begun", system=target.code, version=target.version)
        # A link asked for now takes the place of the one before: its code would be refused.
        watching.unlink(target.code)
        progress = watching.progress[target.code] = Progress("applying")
        order_id: int | None = None
        step = "system"
        try:
            credentials = store.credentials()
            if credentials is None:
                raise OnboardingError("No connection is saved", 409, "rpa_connection_missing")
            url, key = credentials
            # The account the link will be authorized with must be this row's.
            step = "account"
            await self._same_account(watching)
            if target.order_apply is not None:
                step = "apply_order"
                began = trail.started()
                with trail.acting(who):
                    progress.order_no = await platform.apply_order(url, key, target.order_apply)
                trail.log(
                    who,
                    "apply_order",
                    "got_order",
                    system=target.code,
                    order_no=progress.order_no,
                    ms=trail.ms_since(began),
                )
            else:
                trail.log(who, "apply_order", "not_needed", system=target.code)
            order_id = store.add_order(
                watching.profile_id, watching.email, target.code, progress.order_no
            )
            progress.state = "fetching"
            step = "get_auth_link"
            waited, link, asks = 0.0, None, 0
            asked_since = trail.started()
            while link is None:
                asks += 1
                began = trail.started()
                with trail.acting(who):
                    kind, value = await platform.get_auth_link(
                        url, key, target.code, target.version, progress.order_no, target.params
                    )
                trail.log(
                    who,
                    "get_auth_link",
                    "link" if kind == "link" else kind,
                    system=target.code,
                    order_no=progress.order_no,
                    ask=asks,
                    ms=trail.ms_since(began),
                    queued_ms=trail.ms_since(asked_since),
                    status=value if kind == "settled" else None,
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
            # Pressed again while the link was being asked for, leaving this
            # system out: no tab is given it. Its order lapses on the platform.
            if target.code not in {one.code for one in watching.targets}:
                trail.log(
                    who,
                    "open_link",
                    "not_opened",
                    system=target.code,
                    order_no=progress.order_no,
                    reason="rpa_left_out",
                )
                store.set_order_state(order_id, "failed", "rpa_left_out")
                return
            step = "open_link"
            began = trail.started()
            opened = await self.manager.browser_sessions.open_tab(watching.profile_id, link)
            if opened is None:
                raise OnboardingError("The browser is gone", 409, "rpa_browser_gone")
            trail.log(
                who,
                "open_link",
                "opened",
                system=target.code,
                order_no=progress.order_no,
                tab=trail.tab_of(who, opened[1]),
                how=opened[0],
                url=link,
                ms=trail.ms_since(began),
            )
            # A press in the meantime may have left this system out; a link is
            # open all the same, so it is watched on and its code still taken.
            progress = watching.progress.setdefault(target.code, progress)
            # Watched from before it has gone anywhere, so that no address it passes is missed.
            self._link_opened(
                watching,
                LinkTab(opened[1], target, order_id, progress.order_no, state_of(link)),
            )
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
            trail.log(
                who,
                step,
                "failed",
                level="WARNING",
                system=target.code,
                order_no=progress.order_no,
                **trail.failure(exc),
            )
            self._failed(store, order_id, watching, target, progress, exc.code, _said(exc))
        except Exception as exc:  # noqa: BLE001 - one system's failure must not end the round
            # The type only: what went wrong may quote the link.
            trail.error(
                who,
                step,
                "failed_unexpectedly",
                exc,
                level="ERROR",
                system=target.code,
                order_no=progress.order_no,
                reason="rpa_failed",
            )
            self._failed(store, order_id, watching, target, progress, "rpa_failed", None)
            logger.warning(f"Onboarding step two failed unexpectedly: {type(exc).__name__}")
            # Frames only, never the message: a link or a code may be quoted there.
            logger.debug("Step two traceback:\n" + "".join(traceback.format_tb(exc.__traceback__)))

    async def _same_account(self, watching: Watch) -> None:
        """Refuse to go on when the browser is signed in as another account than the row's.

        Read from a tab of the browser on claude.ai. One that cannot be told is
        let through: the sign-in this app did was with the row's own address.
        """
        from .. import browser_session

        page = next(
            (
                one
                for one in list(watching._tabs)
                if place(str(getattr(one, "url", ""))) == "onboarding"
                or at_new(str(getattr(one, "url", "")))
            ),
            None,
        )
        if page is None:
            trail.log(watching.profile_id, "account", "not_checked", reason="no_claude_tab")
            return
        with trail.acting(watching.profile_id):
            who = await browser_session.signed_in_email(page)
        if who is None:
            return
        if who.strip().lower() != watching.email.strip().lower():
            trail.log(
                watching.profile_id,
                "account",
                "wrong_account",
                level="ERROR",
                signed_in_as=who,
            )
            raise OnboardingError("Signed in as another account", 409, "rpa_wrong_account")
        trail.log(watching.profile_id, "account", "matches")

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
        # The table's live progress keeps the code and the platform's own words;
        # the order and the record keep the words, so they can be read after a
        # reload without the platform log. Fall back to the code when there are none.
        detail = message or reason
        if order_id is not None:
            store.set_order_state(order_id, "failed", detail)
        store.add_record(
            watching.profile_id,
            watching.name,
            watching.email,
            target.code,
            target.name,
            "failed",
            None,
            reason=detail,
        )
        trail.log(
            watching.profile_id,
            "record",
            "written",
            system=target.code,
            order_no=progress.order_no,
            result="failed",
            reason=reason,
            platform_message=message,
        )
        logger.info(
            f"No authorize link for profile {watching.profile_id} on {target.code}: {reason}"
        )

    # --- step three: the link's tab, from authorizing to the code handed over -------

    def _link_opened(self, watching: Watch, tab: LinkTab) -> None:
        replaced = watching.links.get(tab.target.code)
        watching.links[tab.target.code] = tab
        page = tab.page
        _link_log(
            watching,
            tab,
            "link_tab",
            "watching",
            url=getattr(page, "url", ""),
            replaced_tab=trail.tab_of(watching.profile_id, replaced.page) if replaced else None,
            state_known=tab.state is not None,
        )
        self._link_at(watching, tab, getattr(page, "url", ""))
        page.on(
            "framenavigated",
            lambda frame: (
                self._link_at(watching, tab, getattr(frame, "url", ""))
                if getattr(frame, "parent_frame", None) is None
                else None
            ),
        )
        # The link may reach the authorize page before this listener is attached
        # (opening a tab navigates it): look at the page for a moment as well.
        task = asyncio.get_running_loop().create_task(self._recheck_authorize(watching, tab))
        watching.auto_tasks.add(task)
        task.add_done_callback(watching.auto_tasks.discard)

    async def _recheck_authorize(self, watching: Watch, tab: LinkTab) -> None:
        """Catch an authorize page that arrived before the link tab was watched."""
        for _ in range(120):
            if not self._current(watching, tab) or tab.settled:
                return
            url = str(getattr(tab.page, "url", ""))
            if at_any(url, AUTHORIZE):
                self._link_at(watching, tab, url)
                if tab.auto_authorized or not automation_enabled(self.manager.storage):
                    return
            await asyncio.sleep(0.5)

    def _current(self, watching: Watch, tab: LinkTab) -> bool:
        """Whether this is still the tab of its system's link, in a browser still watched."""
        return (
            self.watches.get(watching.profile_id) is watching
            and watching.links.get(tab.target.code) is tab
        )

    @staticmethod
    def _superseded(tab: LinkTab) -> bool:
        """Whether the running Copy code wait is no longer the tab's own: a later arrival replaced it.

        Each arrival on the code page cancels the wait before it and starts its
        own. A cancellation can be lost (asyncio.wait_for in Python 3.10 drops
        it when what it waited on finishes in the same moment), so a wait that
        was replaced checks this before it presses or hands anything over.
        """
        waiter = getattr(tab, "waiter", None)
        return waiter is not None and waiter is not asyncio.current_task()

    def _link_at(self, watching: Watch, tab: LinkTab, url: str) -> None:
        if not self._current(watching, tab) or tab.settled:
            return
        if at_any(url, AUTHORIZE):
            if not tab.authorized:
                _link_log(watching, tab, "link_tab", "authorize_page_reached", url=url)
            tab.authorized = True
            if not tab.auto_authorized and automation_enabled(self.manager.storage):
                tab.auto_authorized = True
                task = asyncio.get_running_loop().create_task(self._auto_authorize(watching, tab))
                watching.auto_tasks.add(task)
                task.add_done_callback(watching.auto_tasks.discard)
        elif at_any(url, CALLBACK) and not tab.authorized:
            _link_log(
                watching,
                tab,
                "link_tab",
                "code_page_ignored",
                level="WARNING",
                url=url,
                reason="never_on_authorize_page",
            )
        elif at_any(url, CALLBACK) and tab.authorized:
            progress = watching.progress.get(tab.target.code)
            _link_log(
                watching,
                tab,
                "link_tab",
                "code_page_reached",
                url=url,
                submitting=tab.submitting,
                waiting_again=tab.waiter is not None,
            )
            if progress is None:
                return
            if not tab.submitting:
                progress.state = "awaiting_copy"
            # Each page counts its own presses, so the count is begun on every arrival.
            if tab.waiter is not None:
                tab.waiter.cancel()
            tab.waiter = asyncio.get_running_loop().create_task(self._await_copy(watching, tab))

    async def _await_copy(self, watching: Watch, tab: LinkTab) -> None:
        """Wait for presses of the page's Copy code button, for as long as the page is there."""
        page = tab.page
        logger.info(
            f"Code page reached for profile {watching.profile_id} on {tab.target.code} "
            f"at {_address(getattr(page, 'url', ''))}"
        )
        try:
            await page.evaluate(LISTEN)
            _link_log(watching, tab, "copy_listener", "listening")
            if not tab.auto_copied and automation_enabled(self.manager.storage):
                # auto_copied is set only once the button was really pressed: a
                # repeated callback navigation cancels this task and starts it
                # again, and must not leave the copy undone.
                await self._auto_copy(watching, tab)
            while self._current(watching, tab) and not tab.settled:
                if self._superseded(tab):
                    _link_log(watching, tab, "copy_listener", "stopped", reason="superseded")
                    return
                await page.wait_for_function(COPIED, timeout=0, polling=COPY_POLL_MS)
                if self._superseded(tab):
                    _link_log(watching, tab, "copy_listener", "stopped", reason="superseded")
                    return
                await page.evaluate(TAKEN)
                _link_log(watching, tab, "copy_listener", "press_counted")
                # Handed over apart from this waiting, which a new page would end.
                task = asyncio.get_running_loop().create_task(self._copied(watching, tab))
                self._submits.add(task)
                task.add_done_callback(self._submits.discard)
        except asyncio.CancelledError:
            _link_log(watching, tab, "copy_listener", "stopped", reason="cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - a tab closed or gone elsewhere is not waited on
            logger.info(f"No longer waiting for Copy code: {type(exc).__name__}")
            _link_error(
                watching,
                tab,
                "copy_listener",
                "stopped",
                exc,
                level="INFO",
            )

    async def _page_problem(self, page: Any) -> str | None:
        """Why this page ends the onboarding without Authorize, when it does."""
        try:
            text = str(
                await page.evaluate("() => (document.body ? document.body.innerText : '')")
            ).lower()
        except Exception:  # noqa: BLE001 - a page that will not say is not read as a problem
            return None
        for phrase, reason in PROBLEM_PAGES:
            if phrase in text:
                return reason
        return None

    async def _refuse_link(self, watching: Watch, tab: LinkTab, reason: str) -> None:
        """Record that this link ended on a page that offers no Authorize, and close it."""
        store = self._store()
        target = tab.target
        progress = watching.progress.get(target.code)
        if progress is not None:
            progress.state, progress.reason, progress.message = "failed", reason, None
        store.set_order_state(tab.order_id, "failed", reason)
        store.add_record(
            watching.profile_id,
            watching.name,
            watching.email,
            target.code,
            target.name,
            "failed",
            tab.order_no,
            reason=reason,
        )
        tab.settled = True
        watching.links.pop(target.code, None)
        logger.info(
            f"Authorize page ended the onboarding for profile {watching.profile_id} "
            f"on {target.code}: {reason}"
        )
        _link_log(
            watching,
            tab,
            "authorize_check",
            "problem_page",
            level="WARNING",
            reason=reason,
            result="failed",
        )
        try:
            await tab.page.close()
            _link_log(watching, tab, "close", "tab_closed")
        except Exception as exc:  # noqa: BLE001 - a tab closed meanwhile is already closed
            logger.info(f"The refused link's tab was not closed: {type(exc).__name__}")
            _link_error(
                watching,
                tab,
                "close",
                "tab_not_closed",
                exc,
            )
        await self._close_if_done(watching)

    async def _auto_authorize(self, watching: Watch, tab: LinkTab) -> None:
        """Press the authorize page's Authorize once, when automation is on.

        Only that button, never Decline, and only for this link's tab. If it
        never appears or cannot be pressed, the page is left for the person;
        nothing is tried again.
        """
        page = tab.page
        loop = asyncio.get_running_loop()
        deadline = loop.time() + AUTO_CLICK_WAIT
        looks = _Looks(watching, tab, "authorize_button")
        try:
            button = page.get_by_role("button", name="Authorize", exact=True)
            while loop.time() < deadline:
                if not self._current(watching, tab) or tab.settled:
                    looks.end("given_up", reason="no_longer_this_links_tab")
                    return
                # The link tab may have moved on while this waited; a same-named
                # button on another page is not this order's consent.
                if not at_any(str(getattr(page, "url", "")), AUTHORIZE):
                    looks.end("given_up", reason="page_moved_on")
                    # Claude can send the link's tab to /onboarding and back to the
                    # authorize page: nothing was pressed, so the next arrival tries again.
                    tab.auto_authorized = False
                    return
                problem = await self._page_problem(page)
                if problem is not None:
                    looks.end("given_up", level="WARNING", reason=problem)
                    await self._refuse_link(watching, tab, problem)
                    return
                visible = await button.is_visible()
                enabled = visible and await button.is_enabled()
                looks.saw(visible=visible, enabled=enabled)
                if visible and enabled:
                    if not automation_enabled(self.manager.storage):
                        looks.end("given_up", reason="automation_off")
                        return
                    # The button can be there while the page is still loading; let
                    # the load settle, then look again before pressing it.
                    try:
                        await page.wait_for_load_state("load", timeout=10000)
                    except Exception:  # noqa: BLE001 - the button is there all the same
                        _link_log(watching, tab, "authorize_button", "load_not_settled")
                    await asyncio.sleep(AUTHORIZE_SETTLE)
                    if not self._current(watching, tab) or tab.settled:
                        looks.end("given_up", reason="no_longer_this_links_tab")
                        return
                    if not at_any(str(getattr(page, "url", "")), AUTHORIZE):
                        looks.end("given_up", reason="page_moved_on")
                        return
                    if not await button.is_visible() or not await button.is_enabled():
                        looks.saw(visible=False, enabled=False, after_settling=True)
                        continue
                    await human_click(
                        page, button, human=human_for(human_level(self.manager.storage))
                    )
                    logger.info(
                        f"Authorize pressed for profile {watching.profile_id} on {tab.target.code}"
                    )
                    looks.end("pressed")
                    return
                await asyncio.sleep(AUTO_CLICK_POLL)
            logger.info(
                f"Authorize button not found in {AUTO_CLICK_WAIT:.0f}s "
                f"for profile {watching.profile_id}"
            )
            looks.end("not_found", level="WARNING", waited_s=AUTO_CLICK_WAIT)
        except asyncio.CancelledError:
            looks.end("given_up", reason="cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - the page stays for the person
            logger.info(f"Authorize not pressed for {watching.profile_id}: {type(exc).__name__}")
            _link_error(
                watching,
                tab,
                "authorize_button",
                "failed",
                exc,
                looks=looks.looks,
                ms=trail.ms_since(looks.began),
            )

    async def _auto_copy(self, watching: Watch, tab: LinkTab) -> None:
        """Press the code page's Copy code once, when automation is on.

        The existing listener then counts the press and the code is handed
        over. If the button never appears or cannot be pressed, the person's
        own press is still waited for; nothing is tried again.
        """
        page = tab.page
        loop = asyncio.get_running_loop()
        deadline = loop.time() + AUTO_CLICK_WAIT
        logger.info(f"Looking for Copy code for profile {watching.profile_id}")
        looks = _Looks(watching, tab, "copy_button")
        try:
            # The label may sit on a <button> or on a role=button element; the
            # accessible name is what both expose.
            button = page.get_by_role(
                "button", name=re.compile(r"copy\s*code|复制\s*代码", re.I)
            ).first
            while loop.time() < deadline:
                if not self._current(watching, tab) or tab.settled:
                    looks.end("given_up", reason="no_longer_this_links_tab")
                    return
                if self._superseded(tab):
                    looks.end("given_up", reason="superseded")
                    return
                # Still the callback page, and the code it shows is this link's.
                if not at_any(str(getattr(page, "url", "")), CALLBACK):
                    looks.end("given_up", reason="page_moved_on")
                    return
                try:
                    text = await asyncio.wait_for(page.evaluate(READ), 5.0)
                except Exception as exc:  # noqa: BLE001 - a page between navigations answers late
                    looks.saw(page_answered=False, error=type(exc).__name__)
                    await asyncio.sleep(AUTO_CLICK_POLL)
                    continue
                # Whether this link's code is on the page; never the code itself.
                if code_on(str(getattr(page, "url", "")), text, tab.state) is None:
                    looks.saw(page_answered=True, code_on_page=False)
                    await asyncio.sleep(AUTO_CLICK_POLL)
                    continue
                visible = await button.is_visible()
                enabled = visible and await button.is_enabled()
                looks.saw(page_answered=True, code_on_page=True, visible=visible, enabled=enabled)
                if visible and enabled:
                    if not automation_enabled(self.manager.storage):
                        looks.end("given_up", reason="automation_off")
                        return
                    # The button can be there while the page is still loading; let
                    # the load settle, then look again before pressing it.
                    try:
                        await page.wait_for_load_state("load", timeout=10000)
                    except Exception:  # noqa: BLE001 - the button is there all the same
                        _link_log(watching, tab, "copy_button", "load_not_settled")
                    await asyncio.sleep(AUTHORIZE_SETTLE)
                    if not self._current(watching, tab) or tab.settled:
                        looks.end("given_up", reason="no_longer_this_links_tab")
                        return
                    if not at_any(str(getattr(page, "url", "")), CALLBACK):
                        looks.end("given_up", reason="page_moved_on")
                        return
                    if not await button.is_visible() or not await button.is_enabled():
                        looks.saw(visible=False, enabled=False, after_settling=True)
                        continue
                    # Replaced by a later arrival while this settled: that one presses.
                    if self._superseded(tab):
                        looks.end("given_up", reason="superseded")
                        return
                    await human_click(
                        page, button, human=human_for(human_level(self.manager.storage))
                    )
                    tab.auto_copied = True
                    logger.info(
                        f"Copy code pressed for profile {watching.profile_id} on {tab.target.code}"
                    )
                    looks.end("pressed")
                    # The click is what the page asks for; the code it shows is
                    # then read and handed over even if the counter missed it.
                    await asyncio.sleep(1.0)
                    # The listener counted this press too; handed over here, it
                    # must not be handed over a second time by the waiting.
                    await page.evaluate(TAKEN)
                    if self._current(watching, tab) and not tab.settled:
                        await self._copied(watching, tab)
                    return
                await asyncio.sleep(AUTO_CLICK_POLL)
            logger.info(
                f"Copy code button not found in {AUTO_CLICK_WAIT:.0f}s "
                f"for profile {watching.profile_id}"
            )
            looks.end("not_found", level="WARNING", waited_s=AUTO_CLICK_WAIT)
        except asyncio.CancelledError:
            looks.end("given_up", reason="cancelled")
            raise
        except Exception as exc:  # noqa: BLE001 - the page stays for the person
            logger.info(f"Copy code not pressed for {watching.profile_id}: {type(exc).__name__}")
            _link_error(
                watching,
                tab,
                "copy_button",
                "failed",
                exc,
                looks=looks.looks,
                ms=trail.ms_since(looks.began),
            )

    async def _copied(self, watching: Watch, tab: LinkTab) -> None:
        """Copy code was pressed: hand the code the page shows to the platform, once."""
        if tab.submitting or tab.settled or not self._current(watching, tab):
            _link_log(
                watching,
                tab,
                "submit_code",
                "not_again",
                reason="submitting"
                if tab.submitting
                else "settled"
                if tab.settled
                else "no_longer_this_links_tab",
            )
            return
        progress = watching.progress.get(tab.target.code)
        if progress is None:
            _link_log(watching, tab, "submit_code", "not_again", reason="system_forgotten")
            return
        tab.submitting = True
        target, store = tab.target, self._store()
        who = watching.profile_id
        began = trail.started()
        _link_log(watching, tab, "submit_code", "begun", url=getattr(tab.page, "url", ""))
        try:
            # A short link names no state: then the code is told by the code page's own address.
            code = code_on(
                str(getattr(tab.page, "url", "")), await tab.page.evaluate(READ), tab.state
            )
            # Whether the page shows this link's code; never the code itself.
            _link_log(watching, tab, "submit_code", "code_read", code_on_page=code is not None)
            if code is None:
                raise OnboardingError("No code of this link on the page", 409, "rpa_code_not_found")
            credentials = store.credentials()
            if credentials is None:
                raise OnboardingError("No connection is saved", 409, "rpa_connection_missing")
            url, key = credentials
            progress.state, progress.reason, progress.message = "submitting", None, None
            store.set_order_state(tab.order_id, "submitting")
            sent = trail.started()
            try:
                with trail.acting(who):
                    status, why = await platform.submit_auth_code(
                        url, key, target.code, target.version, tab.order_no, code
                    )
                _link_log(
                    watching,
                    tab,
                    "submit_code",
                    "platform_answered",
                    ms=trail.ms_since(sent),
                    result=status,
                    platform_reason=why,
                )
            except platform.KeyRefused:
                raise
            except OnboardingError as exc:
                # Short of a result. Unless the platform refused before doing
                # anything, the system may have been asked all the same: the
                # order says so.
                refused_outright = (
                    isinstance(exc, platform.PlatformRefused) and exc.platform_status < 500
                )
                _link_log(
                    watching,
                    tab,
                    "submit_code",
                    "no_result",
                    level="WARNING",
                    ms=trail.ms_since(sent),
                    refused_outright=refused_outright,
                    **trail.failure(exc),
                )
                found = (
                    None if refused_outright else await self._order_says(url, key, tab, watching)
                )
                if found is None:
                    raise
                status, why = found, None
            await self._settle(watching, tab, store, status, why)
        except asyncio.CancelledError:
            _link_log(watching, tab, "submit_code", "cancelled", ms=trail.ms_since(began))
            raise
        except OnboardingError as exc:
            if isinstance(exc, platform.KeyRefused):
                store.refused()
            # No result: the tab stays, and Copy code can be pressed again.
            progress.state, progress.reason, progress.message = "failed", exc.code, _said(exc)
            store.set_order_state(tab.order_id, "opened", exc.code)
            _link_log(
                watching,
                tab,
                "submit_code",
                "failed",
                level="WARNING",
                ms=trail.ms_since(began),
                tab_left_open=True,
                **trail.failure(exc),
            )
            logger.info(
                f"Code not handed over for profile {watching.profile_id} on {target.code}: "
                f"{exc.code}"
            )
        except Exception as exc:  # noqa: BLE001
            # The type only: what went wrong may quote the code.
            progress.state, progress.reason, progress.message = "failed", "rpa_failed", None
            _link_error(
                watching,
                tab,
                "submit_code",
                "failed_unexpectedly",
                exc,
                level="ERROR",
                reason="rpa_failed",
                ms=trail.ms_since(began),
            )
            logger.warning(f"Onboarding step three failed unexpectedly: {type(exc).__name__}")
        finally:
            tab.submitting = False

    async def _order_says(
        self, url: str, key: str, tab: LinkTab, watching: Any = None
    ) -> str | None:
        """What the platform's own order says came of a call that gave no result; None for nothing yet."""
        if tab.order_no is None:
            if watching is not None:
                _link_log(watching, tab, "read_order", "no_order_number")
            return None
        began = trail.started()
        try:
            with trail.acting(watching.profile_id if watching is not None else ""):
                status = await platform.read_order(url, key, tab.order_no)
        except OnboardingError as exc:
            if watching is not None:
                _link_log(
                    watching,
                    tab,
                    "read_order",
                    "failed",
                    level="WARNING",
                    ms=trail.ms_since(began),
                    **trail.failure(exc),
                )
            return None
        found = (
            status
            if status in platform.SETTLED
            # Handed to the system and no result: the account may exist.
            else "unknown"
            if status == platform.COMMITTED
            else None
        )
        if watching is not None:
            _link_log(
                watching,
                tab,
                "read_order",
                "read",
                ms=trail.ms_since(began),
                order_status=status,
                taken_as=found,
            )
        return found

    async def _settle(
        self, watching: Watch, tab: LinkTab, store: RpaStore, status: str, why: str | None
    ) -> None:
        """The platform has a result: record it, close the tab, and say where the row stands."""
        tab.settled = True
        target, progress = tab.target, watching.progress.get(tab.target.code)
        store.set_order_state(tab.order_id, _ORDER_STATES[status], why)
        store.add_record(
            watching.profile_id,
            watching.name,
            watching.email,
            target.code,
            target.name,
            _RESULTS[status],
            tab.order_no,
            reason=why,
        )
        if status == "succeeded":
            store.record_onboarded(watching.profile_id, watching.email, target.code, tab.order_no)
        if progress is not None:
            if status == "succeeded":
                progress.state, progress.reason, progress.message = "onboarded", None, None
            elif status == "failed":
                progress.state, progress.reason, progress.message = (
                    "failed",
                    "rpa_create_failed",
                    why,
                )
            else:
                progress.state, progress.reason, progress.message = "unknown", None, why
        await self.manager.storage.append_audit(
            watching.actor,
            "submit_rpa_auth_code",
            watching.profile_id,
            "success" if status == "succeeded" else "failure",
        )
        logger.info(
            f"Onboarding of profile {watching.profile_id} to {target.code} came to {status} "
            f"(order {tab.order_no})"
        )
        _link_log(
            watching,
            tab,
            "settle",
            "result",
            level="INFO" if status == "succeeded" else "WARNING",
            result=status,
            platform_reason=why,
            record=_RESULTS[status],
            onboarded=status == "succeeded",
        )
        watching.links.pop(target.code, None)
        try:
            await tab.page.close()
            _link_log(watching, tab, "close", "tab_closed")
        except Exception as exc:  # noqa: BLE001 - a tab closed by hand meanwhile is closed
            logger.info(f"The code's tab was not closed: {type(exc).__name__}")
            _link_error(
                watching,
                tab,
                "close",
                "tab_not_closed",
                exc,
            )
        # With every system of this press done, the browser is no longer needed.
        await self._close_if_done(watching)

    def _every_target_settled(self, watching: Watch) -> bool:
        """Whether every system of this press, or with a link open, has a result.

        Only a result the platform gave counts: an account created, not
        created, or to be verified. A system that failed before a code was
        handed over is left for another press of Onboard, which needs no new
        sign-in, so the browser stays open for it.
        """
        codes = {target.code for target in watching.targets} | set(watching.links)
        if not codes:
            return False
        for code in codes:
            progress = watching.progress.get(code)
            if progress is None:
                return False
            if progress.state in ("onboarded", "unknown"):
                continue
            if progress.state == "failed" and progress.reason == "rpa_create_failed":
                continue
            return False
        return True

    async def _close_if_done(self, watching: Watch, *, round_over: bool = False) -> None:
        """Close the whole browser once nothing is left to authorize in it.

        Closing takes the onboarding tab and the code tab with it. A system of
        the same press that is still on its way keeps the browser open; only
        when every one of them has a result is it closed and the profile
        released.
        """
        if self.watches.get(watching.profile_id) is not watching:
            return
        if watching.running() and not round_over:
            return
        states = {code: one.state for code, one in watching.progress.items()}
        if not self._every_target_settled(watching):
            trail.log(watching.profile_id, "close", "browser_kept_open", states=states)
            return
        try:
            await self.manager.browser_sessions.close_and_release(watching.profile_id)
            logger.info(f"Browser closed after onboarding profile {watching.profile_id}")
            trail.log(watching.profile_id, "close", "browser_closed", states=states)
        except Exception as exc:  # noqa: BLE001 - the record is written; a stuck close is not one
            logger.warning(f"Browser not closed after onboarding: {type(exc).__name__}")
            trail.error(watching.profile_id, "close", "browser_not_closed", exc, states=states)

    async def shutdown(self) -> None:
        for profile_id in list(self.watches):
            self._drop(profile_id)


def _closed(watching: Watch, page: Any) -> OnboardingError | None:
    """Why a retry's page is gone, when it is: the whole browser, or just its tab. None while it is open."""
    try:
        gone = page is None or bool(page.is_closed())
    except Exception:  # noqa: BLE001 - a page that cannot say is taken for open
        return None
    if not gone:
        return None
    try:
        others = [one for one in getattr(watching.context, "pages", []) if not one.is_closed()]
    except Exception:  # noqa: BLE001 - a browser that cannot list its tabs is gone
        others = []
    if not others:
        return OnboardingError("The browser was closed", 409, "rpa_browser_gone")
    return OnboardingError("The tab was closed", 409, "rpa_tab_closed")


async def _landed_or_gave_up(page: Any, signing_in: asyncio.Task[Any] | None) -> bool:
    """Wait for a retry's page to be signed in; False when the automatic sign-in ends stuck first.

    A sign-in that got through, or is the person's, leaves the page to be
    waited for as before. Raises as the page's own wait does: when it runs
    out of time, or the page goes away.
    """
    from .. import browser_session

    landing = asyncio.ensure_future(page.wait_for_url(retry_landed, timeout=LOGIN_WAIT_MS))
    try:
        if signing_in is not None:
            await asyncio.wait({landing, signing_in}, return_when=asyncio.FIRST_COMPLETED)
            if (
                not landing.done()
                and not signing_in.cancelled()
                and signing_in.exception() is None
                and browser_session.gave_up(signing_in.result())
            ):
                return False
        await landing
        return True
    finally:
        if not landing.done():
            landing.cancel()


def _said(exc: OnboardingError) -> str | None:
    """The platform's own code and words, when it was the platform that refused."""
    if isinstance(exc, platform.PlatformRefused):
        return f"{exc.platform_code}: {exc}"
    return None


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
