"""Browser session lifecycle: launch, monitor, and close Camoufox instances.

Extracted from ``profile_manager`` so profile CRUD and browser control have
clear, independently testable responsibilities.

Cleanup is driven primarily by Playwright's ``close``/``disconnected`` events, so
a user closing the browser window is detected and the session is torn down. OS
process polling is only a best-effort fallback: with a persistent context the
resolvable pid is Playwright's driver process, not Firefox, so it is not a
reliable window-close signal on its own.
"""

import asyncio
import json
import os
import re
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import psutil
from loguru import logger

from ..config import get_settings
from .human_input import HumanInput, human_click, human_for, human_type
from .proxy_chain import PipeRelay, front_dialer
from .rpa_onboarding import trail
from .socks_relay import SocksRelay

if TYPE_CHECKING:
    # Type-only: importing StorageManager at runtime would be a cycle, since
    # database.py has no need of this module at all.
    from .database import StorageManager

try:
    from camoufox.async_api import AsyncCamoufox

    CAMOUFOX_AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only without camoufox installed
    AsyncCamoufox = None  # type: ignore[assignment, misc]
    CAMOUFOX_AVAILABLE = False

ExitHandler = Callable[[str], Awaitable[None]]


class BrowserLaunchError(RuntimeError):
    """Raised when a Camoufox browser fails to launch."""


BROWSER_EXIT_UNCONFIRMED = (
    "Browser exit could not be confirmed. Close remaining browsers, then retry "
    "Stop or restart the manager."
)
BROWSER_EXITS_UNCONFIRMED = (
    "Some browser exits could not be confirmed. Retry Stop for active profiles."
)


class BrowserTerminationError(RuntimeError):
    """Exit could not be confirmed; retain the tracked session and lease."""


class _OwnedProcessTree:
    """Pin driver/descendant birth identities before SDK teardown loses ancestry."""

    def __init__(self, pid: int | None):
        self.root: psutil.Process | None = None
        self.children: set[psutil.Process] = set()
        self.uncertain = False
        if pid is not None:
            try:
                candidate = psutil.Process(pid)
                if candidate.pid == os.getpid() or not any(
                    parent.pid == os.getpid() for parent in candidate.parents()
                ):
                    self.uncertain = True
                else:
                    self.root = candidate
            except psutil.NoSuchProcess:
                pass
            except psutil.Error:
                self.uncertain = True
        self.refresh()

    def refresh(self) -> None:
        if self.root is None:
            return
        # The SDK driver can exit before a pinned browser child. That child may
        # have spawned more descendants during SDK shutdown; its birth identity
        # still proves ownership even after it loses the driver as an ancestor.
        for parent in [self.root, *self.children]:
            try:
                if parent.is_running():
                    self.children.update(parent.children(recursive=True))
            except psutil.NoSuchProcess:
                pass
            except psutil.Error:
                self.uncertain = True

    def _wait(self, processes: list[psutil.Process]) -> list[psutil.Process]:
        try:
            # Exited/reused identities must not make us wait on a new PID owner.
            current = [process for process in processes if process.is_running()]
            return psutil.wait_procs(current, timeout=5)[1]
        except psutil.Error:
            # Try every remaining owned signal even if one exit is unreadable.
            # No private process exception text leaves the lifecycle boundary.
            self.uncertain = True
            return processes

    def finish(self) -> None:
        # Give already-closing descendants their own grace period before any
        # Windows TerminateProcess/SIGTERM fallback. Never scan/kill by name.
        self.refresh()
        known = self.children.copy()
        alive = self._wait(list(known))
        # A still-closing parent can create a child during the same bounded
        # grace period. Adopt it from the pinned parent before signalling it.
        self.refresh()
        targets = (
            alive + list(self.children - known) + ([self.root] if self.root is not None else [])
        )
        for process in targets:
            try:
                process.terminate()  # psutil checks the pinned PID/birth identity.
            except psutil.NoSuchProcess:
                pass
            except psutil.Error:
                self.uncertain = True
        alive = self._wait(targets)
        for process in alive:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
            except psutil.Error:
                self.uncertain = True
        alive = self._wait(alive)
        if alive or self.uncertain:
            raise BrowserTerminationError(BROWSER_EXIT_UNCONFIRMED)


def _browser_launch_options(launch_options: dict[str, Any]) -> dict[str, Any]:
    """Preserve declared screens and keep Linux desktop input methods usable.

    Playwright's focus test mode prevents native IME composition from committing
    in headed Firefox. PyInstaller also prepends its bundled libraries to
    LD_LIBRARY_PATH; those GTK/GLib versions can be incompatible with the host's
    input-method module. Restore the pre-bundle path for the browser child only.
    Explicit preferences and environments remain under the caller's control.
    """
    options = launch_options.copy()
    config = options.get("config")
    if (
        not options.get("headless", False)
        and "screen" not in options
        and isinstance(config, dict)
        and all(
            type(config.get(key)) is int and config[key] > 0
            for key in ("screen.width", "screen.height")
        )
    ):
        from camoufox.fingerprints import Screen

        # This profile already declares its screen. Do not add unrelated host
        # monitor bounds to fpgen's intermediate sample: some display/model
        # combinations raise RestrictiveConstraints before the saved config is
        # applied. The public empty Screen disables only that implicit bound;
        # it preserves the pin and any explicitly supplied Screen constraint.
        options["screen"] = Screen()
    if sys.platform != "linux":
        return options

    if not options.get("headless", False):
        prefs = dict(options.get("firefox_user_prefs") or {})
        prefs.setdefault("focusmanager.testmode", False)
        options["firefox_user_prefs"] = prefs

    if getattr(sys, "frozen", False) and options.get("env") is None:
        env = os.environ.copy()
        original_path = env.get("LD_LIBRARY_PATH_ORIG")
        if original_path:
            env["LD_LIBRARY_PATH"] = original_path
        else:
            env.pop("LD_LIBRARY_PATH", None)
        options["env"] = env
    return options


def _replace_preferences(path: Path, content: bytes) -> None:
    """Replace a small preferences file without leaving a partial write."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            if path.exists():
                temporary.chmod(path.stat().st_mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def _linux_ime_startup_preferences(options: dict[str, Any]) -> Iterator[None]:
    """Apply focus preferences before GTK creates its input context.

    Playwright 1.60 sends firefox_user_prefs over Browser.enable after startup.
    That is too late for native IME focus: candidates appear but do not commit.
    Temporarily append the preference to this profile's user.js so Firefox
    reads it at startup, then restore the original file after launch or failure.
    """
    directory = options.get("user_data_dir")
    if (
        sys.platform != "linux"
        or options.get("headless")
        or not options.get("persistent_context")
        or not directory
    ):
        yield
        return

    path = Path(directory) / "user.js"
    path.parent.mkdir(parents=True, exist_ok=True)
    original = path.read_bytes() if path.exists() else None
    preference = options["firefox_user_prefs"]["focusmanager.testmode"]
    content = (original or b"") + (
        f'\nuser_pref("focusmanager.testmode", {json.dumps(preference)});\n'
    ).encode()
    _replace_preferences(path, content)
    try:
        yield
    finally:
        try:
            # Preserve a concurrent edit, or a preferences file rewritten by an
            # older Playwright release, instead of silently overwriting it.
            if path.exists() and path.read_bytes() == content:
                if original is None:
                    path.unlink()
                else:
                    _replace_preferences(path, original)
        except OSError as exc:
            # Cleanup must not orphan a browser which has already started.
            logger.warning(f"Could not restore browser startup preferences: {exc}")


# What a tab shows before anyone has used it.
_BLANK_PAGES = frozenset({"", "about:blank", "about:newtab", "about:home"})
START_PAGE_TIMEOUT = 60.0
# Asks the browser for an empty tab beside the page this runs in. It runs in the
# driver's own world, apart from the page's scripts, and neither reads nor
# changes the page; the tab it opens knows nothing of the page that asked.
_BLANK_TAB = "() => { window.open('about:blank', '_blank', 'noopener,noreferrer'); }"
# How long a page is given to bring an empty tab up, and how many pages are asked.
# A tab arrives within a second; a page the driver cannot script never answers.
NEW_TAB_TIMEOUT = 3.0
_NEW_TAB_OPENERS = 2


def _site(url: str) -> str:
    """The host a page is on, without a leading "www."; empty for internal pages."""
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


# The sign-in form of the start page. The site offers single sign-on only once
# it has recognised the domain of the address in the field, and through a slow
# proxy that answer can take a while.
EMAIL_FIELD = 'input[type="email"], input[name="email"]'
# A control with nothing pressable inside it. An element that merely wraps the
# form's buttons contains the same letters, and pressing its middle would press
# whichever button happens to sit there.
SSO_BUTTON = (
    ':is(button, [role="button"], a[href]):not(:has(button, [role="button"], a[href], input))'
)
# The acronym, whatever language the rest of the label is in.
_SSO_LABEL = re.compile(r"\bSSO\b")
# Never the button that sends a message to the mailbox.
_MAIL_LABEL = re.compile(r"e-?mail", re.IGNORECASE)
EMAIL_FIELD_WAIT = 60.0
#: A Cloudflare challenge is pressed by hand, so the form is given longer to appear.
CHALLENGE_WAIT = 180.0
SSO_WAIT_AFTER_FILL = 20.0
SSO_WAIT_AFTER_TYPING = 25.0
# How long the button must stay shown and enabled before it is pressed.
SSO_SETTLE = 0.5
_POLL = 0.25
# Authentik's flow executor: the identity and password stages, and how long
# each may take to appear after the SSO button was pressed.
AUTHENTIK_IDENTITY = (
    'input[name="uidField"], input[name="username"], '
    'input[placeholder^="Email or Username"], input[type="email"]'
)

# The stage's own input, before the generic name: Authentik leaves earlier
# stages' password inputs in the page, hidden, and they are not the one shown.
#: The path of Authentik's sign-in flow. Its host changes and is never relied on;
#: this path does not change, and only a page on it is taken for Authentik.
AUTHENTIK_FLOW_PATH = "/if/flow/default-authentication-flow"
AUTHENTIK_PASSWORD_ID = "input#ak-stage-password-input"
AUTHENTIK_PASSWORD = 'input[name="password"], input[type="password"]'
AUTHENTIK_STEP_WAIT = 180.0
#: How long Authentik's page may show no field before it is loaded again, and how
#: often. The form has been seen to come within ten seconds, or not at all.
AUTHENTIK_FORM_WAIT = 20.0
AUTHENTIK_RELOADS = 2
#: After the identity was submitted, how long Authentik may take to show its next stage.
AUTHENTIK_NEXT_STAGE_WAIT = 30.0
# The password input is inside Authentik's flow component. Its open shadow
# roots are walked here, focus the shown input, so a keyboard entry reaches the
# field the person sees even when a plain selector finds an older hidden one.
FOCUS_PASSWORD = """() => {
  const shown = (el) => {
    if (!el) return false;
    const box = el.getBoundingClientRect();
    return box.width > 0 && box.height > 0 && getComputedStyle(el).visibility !== 'hidden';
  };
  const find = (root) => {
    const direct = root.querySelector('input#ak-stage-password-input');
    if (shown(direct)) return direct;
    for (const node of root.querySelectorAll('*')) {
      if (node.shadowRoot) {
        const found = find(node.shadowRoot);
        if (found) return found;
      }
    }
    return null;
  };
  const input = find(document);
  if (!input) return false;
  input.focus();
  return true;
}"""


async def _visible_within(locator: Any, seconds: float) -> bool:
    """Whether the element shows up in time. Polled, so a wait ends without an error."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        if await locator.is_visible():
            return True
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(_POLL)


async def _pressable(locator: Any) -> bool:
    if not await locator.is_visible():
        return False
    try:
        return bool(await locator.is_enabled(timeout=1000))
    except Exception:  # noqa: BLE001 - it went away between the two questions
        return False


async def _pressable_within(locator: Any, seconds: float) -> bool:
    """Whether the control is shown and enabled in time, and still is a moment later.

    A button that flashes up while the page is still making up its mind, or one
    that is shown greyed out, is not one to press yet.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    seen = False
    while True:
        ready = await _pressable(locator)
        if ready and seen:
            return True
        if not ready and loop.time() >= deadline:
            return False
        seen = ready
        await asyncio.sleep(SSO_SETTLE if ready else _POLL)


def _same_address(value: str, email: str) -> bool:
    return value.strip().lower() == email.strip().lower()


#: Where Claude signs the browser out; it then shows its sign-in page.
CLAUDE_LOGOUT = "https://claude.ai/logout"
#: How long a just-opened start page may take to show either its sign-in or a signed-in page.
LANDING_WAIT = 20.0
#: Pages only a signed-in browser is shown.
_SIGNED_IN_PATHS = ("/new", "/onboarding", "/chat", "/recents", "/project")

# Run in a claude.ai page: the signed-in account's address, as Claude's own
# account endpoint gives it. The page's cookies go with the request; nothing
# else is read. Which keys came back is said too, so that a change shows.
_ACCOUNT = """async () => {
  try {
    const answer = await fetch('/api/account', {credentials: 'include', headers: {accept: 'application/json'}})
    if (!answer.ok) return {status: answer.status}
    const body = await answer.json()
    const pick = o => (o && typeof o === 'object') ? (o.email_address || o.email || null) : null
    return {status: answer.status, email: pick(body) || pick(body && body.account),
            keys: Object.keys(body || {}).slice(0, 15)}
  } catch (error) { return {error: (error && error.name) || 'error'} }
}"""


def _signed_in_page(url: str, site: str) -> bool:
    """Whether a page of `site` is one that only a signed-in browser is shown."""
    if _site(url) != site:
        return False
    try:
        path = urlsplit(url).path.rstrip("/")
    except ValueError:
        return False
    return any(path == one or path.startswith(one + "/") for one in _SIGNED_IN_PATHS)


async def signed_in_email(page: Any) -> str | None:
    """The address of the account a claude.ai page is signed in as; None when it cannot be told."""
    try:
        found = await asyncio.wait_for(page.evaluate(_ACCOUNT), 10.0)
    except Exception as exc:  # noqa: BLE001 - a page that will not say is not signed in as anyone known
        trail.error(None, "account", "not_read", exc, url=getattr(page, "url", ""))
        return None
    if not isinstance(found, dict):
        trail.log(None, "account", "not_read", level="WARNING", reason="no_answer")
        return None
    email = found.get("email")
    email = email.strip() if isinstance(email, str) and email.strip() else None
    trail.log(
        None,
        "account",
        "read",
        level="INFO" if email else "WARNING",
        http_status=found.get("status"),
        keys=found.get("keys"),
        error=found.get("error"),
        signed_in_as=email,
        url=getattr(page, "url", ""),
    )
    return email


async def ensure_account(page: Any, email: str) -> str:
    """On a signed-in claude.ai page: keep it if it is `email`'s account, else sign out.

    "same" when the browser is signed in as this address; "signed_out" when it
    was another account, or one that could not be told, and the page is now on
    the sign-in page; "not_signed_out" when signing out did not get there.
    """
    who = await signed_in_email(page)
    if who is not None and _same_address(who, email):
        trail.log(None, "account", "matches")
        return "same"
    trail.log(
        None,
        "account",
        "differs" if who else "unknown",
        level="WARNING",
        signed_in_as=who,
        url=getattr(page, "url", ""),
    )
    began = asyncio.get_running_loop().time()
    try:
        await page.goto(CLAUDE_LOGOUT, wait_until="commit", timeout=30_000)
        # Claude asks "Log out of Claude?" first; only its Log out button signs out.
        confirm = page.get_by_role("button", name="Log out", exact=True)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 30.0
        while not urlsplit(str(getattr(page, "url", ""))).path.startswith("/login"):
            if await _pressable(confirm):
                await confirm.click(timeout=10_000)
                trail.log(None, "account", "log_out_confirmed")
                break
            if loop.time() >= deadline:
                break
            await asyncio.sleep(_POLL)
        await page.wait_for_url(
            lambda url: urlsplit(str(url)).path.startswith("/login"), timeout=60_000
        )
    except Exception as exc:  # noqa: BLE001 - the page is left as it is, and says so
        trail.error(
            None,
            "account",
            "sign_out_failed",
            exc,
            ms=int((asyncio.get_running_loop().time() - began) * 1000),
            url=getattr(page, "url", ""),
        )
        return "not_signed_out"
    trail.log(
        None,
        "account",
        "signed_out",
        ms=int((asyncio.get_running_loop().time() - began) * 1000),
        url=getattr(page, "url", ""),
    )
    return "signed_out"


async def _landing(page: Any, site: str, seconds: float) -> str:
    """After the start page was opened: "login", "signed_in", or "unknown" when neither showed in time."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        url = str(getattr(page, "url", ""))
        if _site(url) == site and urlsplit(url).path.startswith("/login"):
            return "login"
        if _signed_in_page(url, site):
            return "signed_in"
        if loop.time() >= deadline:
            return "unknown"
        await asyncio.sleep(_POLL)


def _at_onboarding(page: Any) -> bool:
    """Whether the page has come back to the site's onboarding page."""
    try:
        return urlsplit(str(getattr(page, "url", ""))).path.rstrip("/") == "/onboarding"
    except ValueError:
        return False


def _at_authentik(page: Any) -> bool:
    """Whether the page is on Authentik's sign-in flow: by its path, on whatever host."""
    try:
        path = urlsplit(str(getattr(page, "url", ""))).path.rstrip("/")
    except ValueError:
        return False
    return path == AUTHENTIK_FLOW_PATH or path.startswith(AUTHENTIK_FLOW_PATH + "/")


async def _reached_authentik(page: Any, seconds: float) -> bool:
    """Wait after SSO for the page to reach Authentik's flow, or to come straight to onboarding."""
    loop = asyncio.get_running_loop()
    began = loop.time()
    deadline = began + seconds
    while True:
        url = str(getattr(page, "url", ""))
        if _at_authentik(page) or _at_onboarding(page):
            _trail("authentik_reached", ms=int((loop.time() - began) * 1000), url=url)
            return True
        if loop.time() >= deadline:
            _trail(
                "authentik_not_reached",
                level="WARNING",
                ms=int((loop.time() - began) * 1000),
                url=url,
            )
            return False
        await asyncio.sleep(_POLL)


# Run in the page: what the shown stage offers, without a value. Authentik
# draws its forms inside open shadow roots, which are walked as well.
_STAGE_SHOWS = """() => {
  const inputs = [], seen = new Set(); let alerts = 0
  const shown = el => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0 }
  const walk = root => {
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot)
      if (el.matches('input, button[type=submit]') && shown(el) && !seen.has(el)) {
        seen.add(el)
        inputs.push([el.tagName.toLowerCase(), el.type || '', el.name || '', el.id || ''].join(':'))
      }
      if (el.matches('[role=alert], .pf-m-error, .pf-c-form__helper-text.pf-m-error') && shown(el)) alerts += 1
    }
  }
  walk(document)
  return { title: document.title || '', inputs: inputs.slice(0, 12), alerts }
}"""


async def _stage_shows(page: Any) -> dict[str, Any]:
    """For the trail: the shown stage's title, visible inputs and errors; never a value."""
    if trail.acting_for() is None:
        return {}
    try:
        found = await asyncio.wait_for(page.evaluate(_STAGE_SHOWS), 2.0)
    except Exception:  # noqa: BLE001 - a page between stages says nothing
        return {}
    if not isinstance(found, dict):
        return {}
    return {
        "title": str(found.get("title", ""))[:80],
        "inputs": found.get("inputs"),
        "alerts": found.get("alerts"),
    }


def _trail(event: str, **fields: Any) -> None:
    """A line of the onboarding trail, when this runs for an RPA onboarding; else nothing."""
    trail.log(None, "sign_in", event, **fields)


class Outcome(str):
    """What a sign-in did, in words fit for the log (no values).

    `stuck` when it did not get through and the page will not go on by
    itself; `again` when opening the page once more may get it through.
    """

    stuck: bool = False
    again: bool = False


def _stuck(said: str, again: bool = True) -> Outcome:
    outcome = Outcome(said)
    outcome.stuck, outcome.again = True, again
    return outcome


def _as(of: str, said: str) -> str:
    """`said`, as stuck as the outcome `of` it ends with."""
    if getattr(of, "stuck", False):
        return _stuck(said, getattr(of, "again", True))
    return said


def gave_up(outcome: Any) -> bool:
    """Whether a sign-in's outcome says it did not get through."""
    return bool(getattr(outcome, "stuck", False))


async def _wait_for_sign_in(page: Any, field: Any, seconds: float) -> bool:
    """Wait for the address field; a Cloudflare challenge is left for a person to press."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    deadline = started + seconds
    said = False
    while True:
        try:
            if await field.is_visible():
                _trail(
                    "email_field_shown",
                    ms=int((loop.time() - started) * 1000),
                    url=getattr(page, "url", ""),
                )
                return True
        except Exception:  # noqa: BLE001 - a page between scripts is asked again
            pass
        if not said and loop.time() - started >= 10:
            said = True
            try:
                title = str(await page.title()).lower()
            except Exception:  # noqa: BLE001 - no title is not a finding
                title = ""
            if "just a moment" in title or "security verification" in title:
                logger.info("Cloudflare challenge shown; press 'Verify you are human' by hand")
                _trail("cloudflare_challenge", url=getattr(page, "url", ""), title=title)
                deadline = max(deadline, started + CHALLENGE_WAIT)
            else:
                logger.info(f"Still waiting for the sign-in form (title={title!r})")
                _trail("still_waiting_for_email_field", url=getattr(page, "url", ""), title=title)
        if loop.time() >= deadline:
            _trail(
                "email_field_not_shown",
                level="WARNING",
                ms=int((loop.time() - started) * 1000),
                url=getattr(page, "url", ""),
            )
            return False
        await asyncio.sleep(_POLL)


# Authentik adds a form of its own straight under <html>, with plain
# username, password and code inputs, so that password managers find
# something to fill; what is typed there only reaches the real fields on a
# key press. Those inputs match the plain selectors and are never Authentik's
# stage: they are left out.
_AUTHENTIK_HELPER = (
    "el => { const form = el.closest('form');"
    " return !!form && form.parentElement === document.documentElement }"
)
#: Matches nothing: what is returned when only the helper's inputs are shown.
_NO_FIELD = "input#cpm-no-such-field"


async def _authentik_field(page: Any, selector: str) -> Any:
    """The first visible field of this selector that is Authentik's own, or one that is not visible."""
    found = page.locator(selector).filter(visible=True)
    try:
        count = await found.count()
    except Exception:  # noqa: BLE001 - a page that cannot count is asked the plain way
        return found.first
    for index in range(min(count, 8)):
        one = found.nth(index)
        try:
            if await one.evaluate(_AUTHENTIK_HELPER):
                continue
        except Exception:  # noqa: BLE001 - an input gone meanwhile is not the one
            continue
        return one
    return page.locator(_NO_FIELD).first


async def _authentik_password_field(page: Any) -> Any:
    """The visible password input of the current stage.

    Authentik's flow keeps password inputs from earlier stages in the page,
    hidden; the shown stage's input has `id=ak-stage-password-input`. The id is
    tried first, and the plain name only as a fallback for other pages.
    """
    for selector in (AUTHENTIK_PASSWORD_ID, AUTHENTIK_PASSWORD):
        field = await _authentik_field(page, selector)
        if await field.is_visible():
            return field
    return await _authentik_field(page, AUTHENTIK_PASSWORD)


async def _authentik_wait(page: Any, seconds: float) -> tuple[str, Any | None]:
    """Wait for the identity field, the password field, or Claude's onboarding page.

    Polled, so a page that never shows a form ends without an error. The first
    of the three is what the person would act on next. A page that is no longer
    on Authentik's flow is "left": its fields are not Authentik's, whatever they match.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        if _at_onboarding(page):
            return "onboarding", None
        if not _at_authentik(page):
            return "left", None
        identity = await _authentik_field(page, AUTHENTIK_IDENTITY)
        if await identity.is_visible():
            return "identity", identity
        password = await _authentik_password_field(page)
        if await password.is_visible():
            return "password", password
        if loop.time() >= deadline:
            return "none", None
        await asyncio.sleep(_POLL)


async def _authentik_form(page: Any) -> tuple[str, Any | None]:
    """Wait for Authentik's stage as `_authentik_wait` does, loading an empty page again.

    Authentik's page can come up with no field at all and stay that way;
    loaded again, it shows its form. "none" only when the page still shows no
    field after the reloads, or could not be loaded again.
    """
    loop = asyncio.get_running_loop()
    for reload in range(1, AUTHENTIK_RELOADS + 2):
        began = loop.time()
        kind, field = await _authentik_wait(page, AUTHENTIK_FORM_WAIT)
        if kind != "none" or reload > AUTHENTIK_RELOADS:
            return kind, field
        _trail(
            "authentik_reloading",
            level="WARNING",
            reload=reload,
            ms=int((loop.time() - began) * 1000),
            url=getattr(page, "url", ""),
            **await _stage_shows(page),
        )
        try:
            await page.reload(wait_until="commit", timeout=START_PAGE_TIMEOUT * 1000)
        except Exception as exc:  # noqa: BLE001 - a page that cannot be loaded again shows no form
            trail.error(None, "sign_in", "authentik_not_reloaded", exc, reload=reload)
            break
    return "none", None


async def _authentik_password_wait(page: Any, seconds: float) -> tuple[str, Any | None]:
    """After the identity was submitted, wait for the password stage or onboarding.

    The identity field can stay on the page for a moment while the flow moves
    on; it is not taken as the answer here. Only the password field, or the
    onboarding page, ends the wait.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    while True:
        if _at_onboarding(page):
            return "onboarding", None
        if not _at_authentik(page):
            return "left", None
        password = await _authentik_password_field(page)
        if await password.is_visible():
            return "password", password
        if loop.time() >= deadline:
            return "none", None
        await asyncio.sleep(_POLL)


async def _press_visible_submit(page: Any) -> None:
    """Press the shown submit button, or press Enter when it is in a shadow root."""
    button = page.locator('button[type="submit"]').filter(visible=True).first
    if await _pressable_within(button, 2.0):
        await button.click(timeout=5000)
    else:
        await page.keyboard.press("Enter")


async def _fill_authentik_password(page: Any, password: str) -> bool:
    """Fill and submit the password stage the person actually sees.

    The stage's input is tried by its id first. If that cannot be seen (it can
    be inside Authentik's component), the open shadow roots are walked, the
    shown input is focused, and the password is typed with the keyboard. An
    older hidden `input[name=password]` is never filled.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + AUTHENTIK_STEP_WAIT
    while True:
        if _at_onboarding(page):
            return True
        if not _at_authentik(page):
            return False
        field = await _authentik_field(page, AUTHENTIK_PASSWORD_ID)
        if await field.is_visible():
            await field.fill(password)
            form = field.locator("xpath=ancestor::form[1]")
            await _press_authentik(form, field)
            return True
        try:
            if await page.evaluate(FOCUS_PASSWORD):
                await page.keyboard.insert_text(password)
                await _press_visible_submit(page)
                return True
        except Exception:  # noqa: BLE001 - the page may be between stages
            pass
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(_POLL)


async def _press_authentik(form: Any, field: Any) -> None:
    """Press the visible submit button of the field's form; Enter is the fallback."""
    button = form.locator('button[type="submit"]').filter(visible=True).first
    if await _pressable_within(button, 5.0):
        await button.click(timeout=5000)
    else:
        await field.press("Enter")


def _said(done: list[str], extra: str) -> str:
    parts = list(done)
    if extra:
        parts.append(extra)
    return "; ".join(parts) or "nothing entered"


async def _authentik_login(page: Any, email: str, password: str) -> str:
    """Enter the identity and password on Authentik after Claude's SSO button.

    The identity field is this profile's address; it is written even when the
    page already holds one. The password is the shared one from Settings. A
    SAML flow can come back to the identity stage after a submit; then the two
    stages are entered again, at most twice, so a restart does not leave an
    empty form. A page that shows no field is loaded again before it is given
    up. Returns what was done, in words fit for the log (no values); stuck
    when no form came, or the sign-in page was still there after the last try.
    """
    done: list[str] = []
    loop = asyncio.get_running_loop()
    for attempt in range(1, 4):
        began = loop.time()
        kind, field = await _authentik_form(page)
        _trail(
            "authentik_stage",
            attempt=attempt,
            stage=kind,
            ms=int((loop.time() - began) * 1000),
            url=getattr(page, "url", ""),
            **await _stage_shows(page),
        )
        if kind == "onboarding":
            return _said(done, "already at onboarding")
        if kind == "left":
            _trail("authentik_left", level="WARNING", attempt=attempt)
            return _said(done, "the page left Authentik")
        if kind == "none":
            _trail("authentik_no_form", level="WARNING", attempt=attempt)
            return _stuck(_said(done, "no Authentik sign-in form appeared"))
        if kind == "identity":
            # The identity stage always comes with its field; only the others have none.
            assert field is not None
            try:
                await field.fill(email)
                await _press_authentik(field.locator("xpath=ancestor::form[1]"), field)
            except Exception as exc:  # noqa: BLE001 - a form changing under the press: look again
                trail.error(
                    None, "sign_in", "authentik_identity_not_submitted", exc, attempt=attempt
                )
                await asyncio.sleep(1.0)
                continue
            _trail("authentik_identity_submitted", attempt=attempt)
            if "identity entered" not in done:
                done.append("identity entered")
            # The identity form stays on the page while Authentik asks its server
            # for the next stage: it is not entered again until that has had time
            # to come. Only the password stage, onboarding, or leaving ends this wait.
            began = loop.time()
            after, _ = await _authentik_password_wait(page, AUTHENTIK_NEXT_STAGE_WAIT)
            _trail(
                "authentik_after_identity",
                attempt=attempt,
                stage=after,
                ms=int((loop.time() - began) * 1000),
                url=getattr(page, "url", ""),
                **await _stage_shows(page),
            )
            continue
        began = loop.time()
        try:
            filled = await _fill_authentik_password(page, password)
        except Exception as exc:  # noqa: BLE001 - a form changing under the press: look again
            trail.error(None, "sign_in", "authentik_password_not_submitted", exc, attempt=attempt)
            await asyncio.sleep(1.0)
            continue
        if not filled:
            _trail(
                "authentik_no_password_field",
                level="WARNING",
                attempt=attempt,
                ms=int((loop.time() - began) * 1000),
                url=getattr(page, "url", ""),
            )
            return _stuck(_said(done, "no Authentik password form appeared"))
        _trail(
            "authentik_password_submitted", attempt=attempt, ms=int((loop.time() - began) * 1000)
        )
        if "password entered and submitted" not in done:
            done.append("password entered and submitted")
        # The flow may have gone back to the identity stage (SAML restart) or
        # moved on to Claude; a short look tells which.
        began = loop.time()
        kind, _ = await _authentik_wait(page, 15.0)
        _trail(
            "authentik_after_password",
            attempt=attempt,
            stage=kind,
            ms=int((loop.time() - began) * 1000),
            url=getattr(page, "url", ""),
            **await _stage_shows(page),
        )
        if kind == "identity":
            continue
        return _said(done, "")
    _trail("authentik_gave_up", level="WARNING", url=getattr(page, "url", ""))
    # Entered three times and still asked: entering it again is not what it lacks.
    return _stuck(_said(done, "left on the sign-in page"), again=False)


async def _sign_in_with_sso(
    page: Any,
    url: str,
    email: str,
    sso_password: str | None = None,
    human: HumanInput | None = None,
) -> str:
    """Enter the profile's address on the start page and press its SSO button, once.

    Only what the person would otherwise do by hand on the page that was just
    opened for them. A field that already holds something is theirs and is left
    alone, as is a page that has gone to another site. The button is pressed
    only once it is shown and enabled, while the field still holds this address.
    With `sso_password`, the Authentik identity and password pages that follow
    are filled and submitted too; without it, the identity provider's page is
    for the person. Returns what was done, in words fit for the log (no values);
    stuck when it could not do its part.
    """
    site = _site(url)
    if not sso_password:
        human = None
    elif human is None:
        human = HumanInput()
    field = page.locator(EMAIL_FIELD).first
    try:
        ready = await asyncio.wait_for(
            _wait_for_sign_in(page, field, EMAIL_FIELD_WAIT),
            max(EMAIL_FIELD_WAIT, CHALLENGE_WAIT) + 20,
        )
    except asyncio.TimeoutError:
        # A challenge page can leave a Playwright call waiting; the row must not wait with it.
        logger.info("Waiting for the sign-in form timed out")
        _trail("email_field_wait_timed_out", level="WARNING", url=getattr(page, "url", ""))
        ready = False
    if not ready:
        # Signed in, a challenge, or it never loaded.
        return _stuck("no sign-in form appeared")
    if _site(page.url) != site:
        return _stuck("the page went to another site; nothing entered")
    held = await field.input_value()
    if held and not _same_address(held, email):
        _trail("email_field_held_something_else", level="WARNING")
        return _stuck("the email field already held something; left alone")
    if not held:
        if human is not None:
            await human_type(page, field, email, human=human)
        else:
            await field.fill(email)
    _trail("email_entered", already_there=bool(held), human=human is not None)
    button = (
        page.locator(SSO_BUTTON)
        .filter(has_text=_SSO_LABEL, has_not_text=_MAIL_LABEL, visible=True)
        .first
    )
    how = "address entered"
    if not await _pressable_within(button, SSO_WAIT_AFTER_FILL):
        # Filling sets the value in one step. A form that listens for keys has
        # seen none, so give it the keys before concluding there is no SSO.
        if _site(page.url) != site or not _same_address(await field.input_value(), email):
            return _stuck(f"{how}; the page or the field changed, nothing pressed")
        if human is not None:
            await human_type(page, field, email, human=human)
        else:
            await field.fill("")
            await field.press_sequentially(email)
        how = "address entered, then typed again as keys"
        _trail("email_typed_again_as_keys")
        if not await _pressable_within(button, SSO_WAIT_AFTER_TYPING):
            _trail("sso_button_not_offered", level="WARNING", url=getattr(page, "url", ""))
            return _stuck(f"{how}; no SSO button was offered, nothing pressed")
    if _site(page.url) != site or not _same_address(await field.input_value(), email):
        return _stuck(f"{how}; the page or the field changed, nothing pressed")
    # What is about to be pressed, read from the control itself.
    label = " ".join((await button.inner_text()).split())
    if not _SSO_LABEL.search(label) or _MAIL_LABEL.search(label):
        return _stuck(f"{how}; the SSO button changed, nothing pressed")
    if human is not None:
        await human_click(page, button, human=human)
    else:
        await button.click(timeout=10000)
    shown = label[:40] if "@" not in label else "the SSO button"
    _trail("sso_pressed", label=shown, url=getattr(page, "url", ""))
    if sso_password:
        # The start page's own address field matches Authentik's identity field
        # too; nothing is looked for until the page is on Authentik's flow.
        if not await _reached_authentik(page, AUTHENTIK_STEP_WAIT):
            return _stuck(f'{how}; pressed "{shown}"; the page did not reach Authentik')
        done = await _authentik_login(page, email, sso_password)
        return _as(done, f'{how}; pressed "{shown}"; {done}')
    return f'{how}; pressed "{shown}"'


async def _open_start_page(
    context: Any,
    url: str,
    email: str | None,
    profile_id: str,
    sso_password: str | None = None,
    human_level: str = "basic",
) -> str | None:
    """The start page, and on it the profile's address when it has one.

    Returns what the sign-in did, or None when there was none to do.
    """
    began = asyncio.get_running_loop().time()
    page = await _show_start_page(context, url)
    trail.log(
        None,
        "start_page",
        "shown" if page is not None else "already_on_site",
        ms=int((asyncio.get_running_loop().time() - began) * 1000),
        url=getattr(page, "url", url) if page is not None else url,
    )
    if page is None or not email:
        if page is not None:
            _trail("skipped", reason="automation_off")
        return None
    return await sign_in_on(page, url, email, profile_id, sso_password, human_level)


async def sign_in_on(
    page: Any,
    url: str,
    email: str,
    profile_id: str,
    sso_password: str | None = None,
    human_level: str = "basic",
) -> str:
    """On a page at `url`'s sign-in, enter the address, press SSO, and fill Authentik.

    What the start page does after a launch, for a page that is already
    there: a retry that finds its /new page signed out uses it on that page.

    With the Authentik password the whole sign-in is done here. When it did
    not get through, `url` is opened on the page once more and it is done
    again; what is still stuck after that is returned as stuck (`gave_up`),
    for whoever waits on the page to stop waiting. Without the password the
    rest is the person's: nothing is tried again and nothing is called stuck.

    Never raises; returns what was done, in words fit for the log.
    """
    outcome = await _sign_in_once(page, url, email, profile_id, sso_password, human_level)
    if not sso_password:
        return Outcome(outcome)
    if not gave_up(outcome) or not getattr(outcome, "again", False):
        return outcome
    _trail("trying_again", level="WARNING", after=str(outcome), url=getattr(page, "url", ""))
    try:
        await page.goto(url, wait_until="commit", timeout=START_PAGE_TIMEOUT * 1000)
    except Exception as exc:  # noqa: BLE001 - a page that cannot be opened again stays stuck
        trail.error(None, "sign_in", "not_tried_again", exc, url=getattr(page, "url", ""))
        return outcome
    return await _sign_in_once(page, url, email, profile_id, sso_password, human_level)


async def _sign_in_once(
    page: Any,
    url: str,
    email: str,
    profile_id: str,
    sso_password: str | None,
    human_level: str,
) -> str:
    """One go at the sign-in on this page. Never raises; stuck when it broke off."""
    began = asyncio.get_running_loop().time()
    human = human_for(human_level) if sso_password else None
    try:
        # A browser that kept another account's sign-in (the profile was given a
        # new address) is signed out first; this address's own is kept.
        if await _landing(page, _site(url), LANDING_WAIT) == "signed_in":
            account = await ensure_account(page, email)
            if account == "same":
                _trail("finished", outcome="already signed in as this account")
                return "already signed in as this account"
            if account == "not_signed_out":
                _trail(
                    "finished",
                    level="WARNING",
                    outcome="signed in as another account",
                    stuck=True,
                )
                return _stuck("signed in as another account; not signed out")
        outcome = await _sign_in_with_sso(page, url, email, sso_password, human=human)
    except Exception as exc:  # noqa: BLE001 - the window stays usable by hand
        # The type only: a driver error can quote the address it was typing.
        logger.info(
            f"Email not entered on the start page for profile {profile_id}: {type(exc).__name__}"
        )
        trail.error(
            None,
            "sign_in",
            "failed",
            exc,
            ms=int((asyncio.get_running_loop().time() - began) * 1000),
            url=getattr(page, "url", ""),
        )
        return _stuck("the sign-in broke off")
    waited = asyncio.get_running_loop().time() - began
    logger.info(f"Start page sign-in for profile {profile_id} after {waited:.0f}s: {outcome}")
    _trail(
        "finished",
        level="WARNING" if gave_up(outcome) else "INFO",
        ms=int(waited * 1000),
        outcome=str(outcome),
        url=getattr(page, "url", ""),
        stuck=True if gave_up(outcome) else None,
    )
    return outcome


async def _show_start_page(context: Any, url: str) -> Any:
    """Bring the start page up in a tab nobody is using, and return that tab.

    This runs after the launch on purpose. A URL handed to the browser as a
    startup argument is requested before the driver's handlers exist, and the
    proxy's credentials are among them. Tabs that already show something are
    left alone, and nothing is opened (and nothing returned) when a tab is
    already on the site.
    """
    pages = [page for page in context.pages if not page.is_closed()]
    if not pages:
        # The window's first tab can attach a moment after the launch returns.
        try:
            pages = [await context.wait_for_event("page", timeout=3000)]
        except Exception:  # noqa: BLE001 - no tab arrived; open one below
            pages = []
    site = _site(url)
    if any(_site(page.url) == site for page in pages):
        return None
    blank = next((page for page in pages if page.url in _BLANK_PAGES), None)
    page = blank if blank is not None else await context.new_page()
    # "commit": the address is on its way. Waiting for the whole page would only
    # keep this task alive while the person is already using the window.
    await page.goto(url, wait_until="commit", timeout=START_PAGE_TIMEOUT * 1000)
    return page


async def _new_tab(context: Any) -> Any:
    """An empty tab in a window that is already open, or None when none could be had.

    The driver's own `new_page()` always opens another window; it has no way to
    ask for a tab. A page that is already there can: the browser puts what such
    a page opens in a tab beside it. So a page of the window is asked for an
    empty tab, and the caller navigates that tab as it would any page of its
    own, which is the same request as from `new_page()`.

    Pages on a site or blank are asked, newest first; the browser's own
    settings pages cannot be scripted and are not. None is returned when there
    is no such page, or none answers in time, and the caller falls back.
    """
    pages = [page for page in context.pages if not page.is_closed()]
    askable = [
        page
        for page in reversed(pages)
        if page.url in _BLANK_PAGES or page.url.startswith(("https://", "http://"))
    ]
    for opener in askable[:_NEW_TAB_OPENERS]:
        try:
            # Only a blank tab is taken: a tab the person opens on a site in the
            # same moment is theirs.
            async with context.expect_page(
                predicate=lambda page: page.url in _BLANK_PAGES, timeout=NEW_TAB_TIMEOUT * 1000
            ) as arriving:
                await asyncio.wait_for(opener.evaluate(_BLANK_TAB), NEW_TAB_TIMEOUT)
            return await arriving.value
        except Exception:  # noqa: BLE001 - this page could not; another may, or a window will do
            continue
    return None


def _resolve_process_id(obj: Any) -> int | None:
    """Best-effort resolution of a driver/browser OS process id.

    Playwright does not expose this publicly, so this walks known internal
    attributes and returns ``None`` if none are available. It never fabricates a
    placeholder pid. Note: for a persistent context this is the Playwright driver
    process, used only as a forceful-kill fallback.
    """
    candidates = (
        lambda b: b._browser_process.pid,  # noqa: SLF001
        lambda b: b.browser._impl_obj._connection._transport._proc.pid,  # noqa: SLF001
        lambda b: b._impl_obj._connection._transport._proc.pid,  # noqa: SLF001
        lambda b: b._connection._transport._proc.pid,  # noqa: SLF001
        lambda b: b.browser._impl._connection._transport._proc.pid,  # noqa: SLF001
        lambda b: b._impl._connection._transport._proc.pid,  # noqa: SLF001
    )
    for getter in candidates:
        try:
            pid = getter(obj)
            if pid:
                return int(pid)
        except Exception:  # noqa: BLE001 - private attributes vary across versions
            continue
    return None


async def _drain_cleanup(task: asyncio.Task) -> Any:
    """Let owned teardown finish even when its request is cancelled repeatedly."""
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
    result = task.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


class BrowserSession:
    """A single running Camoufox browser tied to a profile."""

    def __init__(
        self,
        profile_id: str,
        camoufox: Any,
        process_id: int | None = None,
        socks_relay: SocksRelay | PipeRelay | None = None,
    ):
        self.profile_id = profile_id
        self.camoufox = camoufox  # AsyncCamoufox context manager instance
        self.process_id = process_id
        self._owned_processes = _OwnedProcessTree(process_id)
        self.started_at = datetime.now()
        self.monitor_task: asyncio.Task | None = None
        self.start_page_task: asyncio.Task | None = None
        self.on_exit: ExitHandler | None = None
        self.on_stopped: ExitHandler | None = None
        self._terminated = False
        self.socks_relay = socks_relay
        self._termination_task: asyncio.Task[None] | None = None
        self.context: Any = None

    async def terminate(self) -> None:
        """Drain one strongly owned teardown, including after caller cancellation."""
        if self._terminated:
            return
        if self._termination_task is None or self._termination_task.done():
            self._termination_task = asyncio.create_task(self._terminate())
        await _drain_cleanup(self._termination_task)

    async def _terminate(self) -> None:
        logger.info(f"Terminating browser session for profile {self.profile_id}")
        # Do not await the monitor: it may itself be waiting for this teardown.
        if self.monitor_task and not self.monitor_task.done():
            self.monitor_task.cancel()
        if self.start_page_task and not self.start_page_task.done():
            self.start_page_task.cancel()

        self._owned_processes.refresh()
        cancelled = False
        sdk_close_failed = False
        if self.socks_relay is not None:
            try:
                await self.socks_relay.close()
            except asyncio.CancelledError:
                cancelled = True
            except Exception as exc:
                logger.warning(f"Proxy relay close failed: {type(exc).__name__}")

        if self.camoufox is not None:
            try:
                await self.camoufox.__aexit__(None, None, None)
            except asyncio.CancelledError:
                cancelled = True
                sdk_close_failed = True
            except Exception as exc:
                sdk_close_failed = True
                logger.warning(f"Browser context close failed: {type(exc).__name__}")

        # Blocking process waits must not freeze API/event-loop admission. The
        # strongly owned task drains this worker even after caller cancellation.
        await asyncio.to_thread(self._owned_processes.finish)
        if sdk_close_failed and self._owned_processes.root is None:
            # Neither SDK acknowledgement nor a pinned process identity proves
            # exit. Retain the session/lease; an explicit SDK retry may recover.
            raise BrowserTerminationError(BROWSER_EXIT_UNCONFIRMED)
        self._terminated = True
        if cancelled:
            raise asyncio.CancelledError

    def info(self) -> dict[str, Any]:
        """Return a serializable summary of this session."""
        return {
            "profile_id": self.profile_id,
            "process_id": self.process_id,
            "started_at": self.started_at.isoformat(),
        }


class BrowserSessionManager:
    """Track and control the browsers currently running."""

    def __init__(self, storage: "StorageManager | None" = None, holder: str | None = None) -> None:
        self.active_sessions: dict[str, BrowserSession] = {}
        # Profile id -> how many launches are currently inside camoufox.start().
        # A count rather than a set, because two concurrent launches of one
        # profile both mark it and the first to leave would otherwise clear the
        # mark while the other is still starting.
        self._starting: dict[str, int] = {}
        # The event loop only holds weak references to tasks, so a teardown
        # suspended inside camoufox.__aexit__ could be garbage-collected and take
        # the primary cleanup path with it. Hold a strong reference until done.
        self._exit_tasks: set[asyncio.Task[None]] = set()
        # Pages still loading in tabs opened by `open_page`; held so they are not collected.
        self._page_tasks: set[asyncio.Task[None]] = set()
        self._closing: dict[str, asyncio.Task[bool]] = {}
        self._release_after_close: set[str] = set()
        # Lease bookkeeping. Without a storage and a holder id (unit tests, and
        # anything that only watches processes) every lease call below is a
        # no-op and this class behaves exactly as it did before leases existed.
        self._storage = storage
        self._holder = holder
        self.on_stopped: ExitHandler | None = None
        self._heartbeat_task: asyncio.Task[None] | None = None

    def start_heartbeat(self, interval: float = 30.0) -> None:
        """Begin renewing this process's leases in the background.

        The heartbeat is the difference between "this profile is running" and
        "this profile was running when someone last crashed": while it beats
        the lease stays alive, and when it stops — SIGKILL, a power cut — the
        lease outlives the browser by at most its TTL and then frees itself.
        """
        if self._storage is None or self._holder is None:
            return
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop(interval))

    async def stop_heartbeat(self) -> None:
        """Stop the renewal loop, and wait for the beat in flight to finish."""
        if self._heartbeat_task is None:
            return
        self._heartbeat_task.cancel()
        try:
            await self._heartbeat_task
        except asyncio.CancelledError:
            pass
        self._heartbeat_task = None

    async def _heartbeat_loop(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await self._renew_leases()
            except Exception as exc:  # noqa: BLE001 - one bad beat must not stop the loop
                logger.warning(f"Lease heartbeat failed: {exc}")

    async def _renew_leases(self) -> None:
        """Renew every lease we hold, and close any browser whose lease is gone."""
        if self._storage is None or self._holder is None or not self.active_sessions:
            return
        profile_ids = list(self.active_sessions)
        # The configured TTL, not a constant: a hardcoded value here would
        # shorten a deliberately long lease on every beat and let it expire
        # under a browser that is still running.
        ttl_seconds = get_settings().lease_ttl
        renewed = await self._storage.renew_lease(profile_ids, self._holder, ttl_seconds)
        if renewed == len(profile_ids):
            return
        # Something was taken from us. The bulk update already renewed whatever
        # survived; ask one at a time only to learn which ones those were.
        for profile_id in profile_ids:
            if await self._storage.renew_lease([profile_id], self._holder, ttl_seconds) > 0:
                continue
            logger.warning(
                f"Lost the lease on profile {profile_id} — another instance may be "
                "driving this identity; closing the browser."
            )
            # No attempt to take it back: whoever holds it now is already
            # running the profile, and racing them is the corruption itself.
            await self.close(profile_id)

    def is_running(self, profile_id: str) -> bool:
        """Return whether a browser is currently tracked for the profile."""
        return profile_id in self.active_sessions

    def is_live(self, profile_id: str) -> bool:
        """Whether a browser is running *or* still starting for the profile.

        ``is_running`` is false for the whole time ``camoufox.start()`` is
        being awaited, so a lease released on that answer can be taken away
        from a browser that is coming up. Lease decisions use this; the
        user-facing "is it open" answers stay on ``is_running``.
        """
        return profile_id in self.active_sessions or profile_id in self._starting

    def list_active(self) -> list[dict[str, Any]]:
        """Return summaries of the active sessions.

        A pure read: it used to drop sessions whose driver process had gone,
        which skipped ``terminate()`` and the exit handler and so leaked the
        Camoufox context. Teardown belongs to the close event and, failing that,
        to :meth:`_monitor`; both route through ``_handle_exit``.
        """
        return [session.info() for session in self.active_sessions.values()]

    async def launch(
        self,
        profile_id: str,
        launch_options: dict[str, Any],
        on_exit: ExitHandler | None = None,
    ) -> BrowserSession:
        """Launch a Camoufox browser and register a monitored session."""
        if not CAMOUFOX_AVAILABLE:
            raise BrowserLaunchError(
                "Camoufox is not installed. Reinstall Camoufox Profile Manager with its dependencies."
            )
        if profile_id in self.active_sessions:
            return self.active_sessions[profile_id]

        # Counted before the first await: from here until the session is
        # registered, is_live() says this profile is coming up, and nothing
        # may hand its lease away.
        self._starting[profile_id] = self._starting.get(profile_id, 0) + 1
        relay: SocksRelay | PipeRelay | None = None
        camoufox = None
        cookie_directory: Path | None = None
        pending_cookies = None
        try:
            try:
                options = _browser_launch_options(launch_options)
                proxy = options.get("proxy") or {}
                server = proxy.get("server", "")
                # A system proxy on this computer carries the connection to the
                # profile's proxy; without one the paths below are unchanged.
                dial, front = await front_dialer(server) if server else (None, None)
                if front is not None:
                    logger.info(f"Profile {profile_id} reaches its proxy through {front.label}")
                if server.startswith("socks4://") or (
                    server.startswith("socks5://")
                    and (proxy.get("username") or proxy.get("password"))
                    and dial is not None
                ):
                    # Camoucat handles SOCKS5 credentials and UDP itself on a
                    # direct launch. The TCP-only relay is still required for
                    # SOCKS4 and when a front proxy carries the connection.
                    chained: dict[str, Any] = {"connect": dial} if dial else {}
                    relay = SocksRelay(
                        proxy["server"],
                        proxy.get("username"),
                        proxy.get("password"),
                        **chained,
                    )
                    await relay.start()
                    options["proxy"] = relay.browser_proxy
                elif dial is not None:
                    relay = PipeRelay(server, dial, proxy.get("username"), proxy.get("password"))
                    await relay.start()
                    options["proxy"] = relay.browser_proxy
                if server.startswith(("socks4://", "socks5://")):
                    prefs = dict(options.get("firefox_user_prefs") or {})
                    prefs["network.proxy.socks_remote_dns"] = True
                    options["firefox_user_prefs"] = prefs
                if options.get("persistent_context") and options.get("user_data_dir"):
                    from .cookie_transfer import take_pending_cookies

                    cookie_directory = Path(options["user_data_dir"])
                    pending_cookies = take_pending_cookies(cookie_directory)
                with _linux_ime_startup_preferences(options):
                    camoufox = AsyncCamoufox(**options)
                    browser = await camoufox.start()
                    if options.get("persistent_context") and relay is None:
                        from camoufox.utils import proxy_auth_init_script, socks5_auth

                        _, proxy_auth = socks5_auth(proxy)
                        if proxy_auth:
                            # Playwright's persistent launch does not apply the
                            # launch-level CAMOU_PROXY_AUTH to its initial context.
                            # Install the same Juggler handoff Camoucat uses for
                            # new contexts before any destination page is opened.
                            await browser.add_init_script(
                                script=proxy_auth_init_script(proxy_auth)
                            )
                    if pending_cookies is not None:
                        from .cookie_transfer import apply_pending_cookies

                        assert cookie_directory is not None
                        await apply_pending_cookies(browser, pending_cookies, cookie_directory)
            except Exception as exc:  # noqa: BLE001
                raise BrowserLaunchError(f"Failed to launch browser: {exc}") from exc

            process_id = _resolve_process_id(browser) or _resolve_process_id(camoufox)
            session = BrowserSession(profile_id, camoufox, process_id, socks_relay=relay)
            # Expose the ready Playwright context; automation never reaches into
            # AsyncCamoufox internals or passes destination URLs at startup.
            session.context = browser
            session.on_exit = on_exit
            session.on_stopped = self.on_stopped
            self.active_sessions[profile_id] = session
        except (Exception, asyncio.CancelledError):
            # Keep the starting marker until both browser and relay teardown
            # finish. Cancelling the request must not release a live profile.
            failed_session = BrowserSession(
                profile_id, camoufox, _resolve_process_id(camoufox), socks_relay=relay
            )
            try:
                await failed_session.terminate()
            except BrowserTerminationError:
                # Startup may have produced a browser before the SDK failed.
                # Keep the lease fence and an explicit Close path until exit is
                # confirmed; never turn an unconfirmed child into "not running".
                failed_session.on_stopped = self.on_stopped
                self.active_sessions.setdefault(profile_id, failed_session)
                raise
            finally:
                if cookie_directory is not None and pending_cookies is not None:
                    from .cookie_transfer import discard_pending_ack
                    from .profile_operations import run_file_operation

                    await run_file_operation(
                        discard_pending_ack, cookie_directory, pending_cookies["nonce"]
                    )
            raise
        finally:
            remaining = self._starting.get(profile_id, 1) - 1
            if remaining > 0:
                self._starting[profile_id] = remaining
            else:
                self._starting.pop(profile_id, None)

        # Primary signal: the browser/context closing (e.g. the user closes the window).
        self._register_close_handler(browser, profile_id)
        # Fallback: poll the driver pid, only if we could resolve one.
        if process_id:
            session.monitor_task = asyncio.create_task(self._monitor(profile_id, process_id))

        logger.info(f"Browser launched for profile {profile_id} (pid={process_id})")
        return session

    def open_start_page(
        self,
        profile_id: str,
        url: str,
        email: str | None = None,
        sso_password: str | None = None,
        human_level: str = "basic",
    ) -> None:
        """Show `url` in the browser just launched for this profile, in the background.

        With `email`, the address is entered in the page's sign-in form and its
        SSO button is pressed, when the page has them. With `sso_password`, the
        Authentik identity and password pages that follow are filled too.

        The launch has already succeeded and stays that way: a page that cannot
        be loaded is the browser's to report in its own window, and a window
        closed meanwhile is nothing to report at all.
        """
        session = self.active_sessions.get(profile_id)
        if session is None or session.context is None:
            return
        if not url.startswith(("https://", "http://")):
            logger.warning("Ignoring the start page: it is not an http(s) address")
            return

        def finished(task: asyncio.Task[str | None]) -> None:
            failure = None if task.cancelled() else task.exception()
            if failure is not None:
                logger.info(
                    f"Start page not shown for profile {profile_id}: {type(failure).__name__}"
                )
                # Run in the context it was added in: the trail's only when an
                # RPA onboarding opened this page.
                trail.error(None, "start_page", "failed", failure)

        task = asyncio.create_task(
            _open_start_page(session.context, url, email, profile_id, sso_password, human_level)
        )
        task.add_done_callback(finished)
        session.start_page_task = task

    def sign_in_gave_up(self, profile_id: str) -> bool:
        """Whether the start page's own sign-in has ended, and ended stuck.

        False while it is still at it, when it got through, when there was
        none to do, and for a browser that does not run.
        """
        session = self.active_sessions.get(profile_id)
        task = None if session is None else session.start_page_task
        if task is None or not task.done() or task.cancelled() or task.exception() is not None:
            return False
        return gave_up(task.result())

    async def show_site(self, profile_id: str, url: str) -> bool:
        """Bring to the front a tab this profile's browser already has on `url`'s site.

        True when there was one. Nothing is opened, loaded, filled in or
        pressed: the tab is shown as it is. False when the browser has no tab
        on that site, or does not run.
        """
        session = self.active_sessions.get(profile_id)
        if session is None or session.context is None:
            return False
        site = _site(url)
        try:
            pages = [page for page in session.context.pages if not page.is_closed()]
            page = next((page for page in pages if site and _site(page.url) == site), None)
            if page is None:
                return False
            await page.bring_to_front()
        except Exception as exc:  # noqa: BLE001 - a browser closed meanwhile has no tab to show
            logger.info(f"No tab shown for profile {profile_id}: {type(exc).__name__}")
            return False
        return True

    async def open_page(self, profile_id: str, url: str) -> Literal["tab", "window"] | None:
        """Open `url` in a new tab of this profile's browser; says where, as `open_tab` does."""
        opened = await self.open_tab(profile_id, url)
        return None if opened is None else opened[0]

    async def open_tab(
        self, profile_id: str, url: str
    ) -> tuple[Literal["tab", "window"], Any] | None:
        """Open `url` in the browser running for this profile, in a new tab of its window.

        Returns where and the page: "tab" when it was opened in a tab of a
        window that was already there, and "window" when only a new window of
        the same browser could be had: no page to ask for a tab, or none that
        answered. None when nothing was opened: no browser runs for the
        profile, or it went away meanwhile. The page is handed back before it
        has gone anywhere, so that whoever asked can watch where it goes.

        Opening is all that is done: nothing is filled in or pressed on the
        page that is opened. The tab is brought up here and its page loads in
        the background, so a slow proxy does not hold the caller. The address
        is never logged: it may carry a secret.
        """
        session = self.active_sessions.get(profile_id)
        if session is None or session.context is None or not url.startswith("https://"):
            return None
        where: Literal["tab", "window"] = "tab"
        try:
            page = await _new_tab(session.context)
            if page is None:
                where = "window"
                page = await session.context.new_page()
        except Exception as exc:  # noqa: BLE001 - a browser closed meanwhile is not an error
            logger.info(f"No page opened for profile {profile_id}: {type(exc).__name__}")
            return None
        if where == "window":
            logger.info(f"No tab could be had for profile {profile_id}; a new window was opened")

        async def show() -> None:
            try:
                # A tab opened beside another is not always the one in front.
                await page.bring_to_front()
            except Exception:  # noqa: BLE001 - the page is there either way
                pass
            try:
                await page.goto(url)
            except Exception as exc:  # noqa: BLE001 - the browser reports it in its own window
                logger.info(f"Page not loaded for profile {profile_id}: {type(exc).__name__}")

        task = asyncio.create_task(show())
        self._page_tasks.add(task)
        task.add_done_callback(self._page_tasks.discard)
        return where, page

    def _register_close_handler(self, browser: Any, profile_id: str) -> None:
        """Wire Playwright close/disconnect events to session cleanup."""
        loop = asyncio.get_running_loop()

        def finished(task: asyncio.Task[None]) -> None:
            self._exit_tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                # Observe the exception even when no request awaits a natural
                # close event. Failed sessions remain tracked for explicit Close.
                logger.warning("Browser close callback did not complete; session remains tracked")

        def _on_close(*_: Any) -> None:
            task = loop.create_task(self._handle_exit(profile_id))
            self._exit_tasks.add(task)
            task.add_done_callback(finished)

        for event in ("close", "disconnected"):
            try:
                browser.on(event, _on_close)
            except Exception:  # noqa: BLE001 - Browser vs BrowserContext expose different events
                continue

    async def _handle_exit(self, profile_id: str) -> None:
        """Tear down a session exactly once and notify the exit handler."""
        await self._close_session(profile_id, release_lease=True, notify=True)

    async def _close_session(
        self, profile_id: str, *, release_lease: bool, notify: bool = False
    ) -> bool:
        task = self._closing.get(profile_id)
        if release_lease:
            self._release_after_close.add(profile_id)
        if task is None:
            session = self.active_sessions.get(profile_id)
            if session is None:
                self._release_after_close.discard(profile_id)
                return False

            async def finish() -> bool:
                try:
                    await session.terminate()
                    stopped = getattr(session, "on_stopped", self.on_stopped)
                    if stopped is not None:
                        await stopped(profile_id)
                    if profile_id in self._release_after_close:
                        await self._release_lease(profile_id)
                    if self.active_sessions.get(profile_id) is session:
                        self.active_sessions.pop(profile_id)
                    if notify and session.on_exit is not None:
                        try:
                            await session.on_exit(profile_id)
                        except Exception as exc:
                            logger.warning(f"on_exit handler failed for {profile_id}: {exc}")
                    return True
                finally:
                    self._closing.pop(profile_id, None)
                    self._release_after_close.discard(profile_id)

            task = asyncio.create_task(finish())
            self._closing[profile_id] = task
        return await _drain_cleanup(task)

    async def close(self, profile_id: str) -> bool:
        """Close one browser, keeping it tracked until teardown completes."""
        return await self._close_session(profile_id, release_lease=False)

    async def close_and_release(self, profile_id: str) -> bool:
        """Drain browser teardown, then release its lease in the same owned task."""
        return await self._close_session(profile_id, release_lease=True)

    async def _release_lease(self, profile_id: str) -> None:
        """Best-effort lease release. Teardown must not fail on bookkeeping."""
        if self._storage is None or self._holder is None:
            return
        try:
            await self._storage.release_lease(profile_id, self._holder)
        except Exception as exc:  # noqa: BLE001 - a stuck release must not block cleanup
            logger.warning(f"Could not release the lease on {profile_id}: {exc}")

    async def close_all(self) -> int:
        """Close every active browser and return how many were closed."""
        count = 0
        failed = False
        for profile_id in list(self.active_sessions.keys()):
            try:
                if await self.close_and_release(profile_id):
                    count += 1
            except BrowserTerminationError:
                failed = True
        if failed:
            raise BrowserTerminationError(BROWSER_EXITS_UNCONFIRMED)
        return count

    async def _monitor(self, profile_id: str, process_id: int) -> None:
        """Fallback watchdog: clean up if the driver process disappears."""
        while psutil.pid_exists(process_id):
            await asyncio.sleep(10)
        await self._handle_exit(profile_id)
