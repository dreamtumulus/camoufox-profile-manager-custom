"""A browser for casual use, opened and closed from the RPA onboarding page.

It is the bundled Camoufox, the same build every profile runs in, but it is no
profile's browser and is deliberately not disguised:

* it reports this computer's own screen, system and graphics, since nothing
  about the device is made up (an empty preset leaves all of that to the
  browser);
* its window is maximized from the moment it appears, with a centred window to
  go back to: its new data folder says that is how the window was left, which
  Firefox reads before it draws one. An extension could do the same only some
  seconds after the window is up, and the window would sit small until then;
* it starts from nothing each time: its data is a new folder, removed when it
  closes, and what an unclean exit left behind is removed at the next start;
* it reaches the network as any browser on this computer does: it follows the
  system's proxy settings and uses no proxy of its own, none from the library
  and no profile's. A site sees whatever address this computer shows.

There is one at a time for the whole installation. Whoever may use the page
sees it open and may close it.

Since nothing names the graphics card, Camoufox reads this computer's own
before each first launch, by starting the whole browser once, window and all,
and closing it again. `known_gpu` has it read without a window where that is
known to give the same answer, and remembers the answer on this computer.
"""

import asyncio
import json
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal

from loguru import logger

from .. import browser_install
from ..browser_session import BrowserLaunchError, BrowserSessionManager, BrowserTerminationError
from ..onboarding import OnboardingError

State = Literal["closed", "opening", "open", "closing"]

#: What its session is tracked under. No profile has this id, and its sessions
#: are kept apart from the profiles' in a manager of their own.
NAME = "rpa-firefox"
#: Where its data folders are made, under the installation's data folder.
FOLDER = "rpa-firefox"
#: Firefox's `network.proxy.type` for following the operating system's proxy settings.
SYSTEM_PROXY = 5
#: Why it closed when no request asked it to: its window was closed by hand,
#: or the application stopped with it open.
WINDOW_CLOSED, APPLICATION_STOPPED = "window_closed", "application_stopped"
#: Its data folders are named so; only these are swept.
DATA_PREFIX = "window-"
#: The graphics card read for a browser build, kept beside the data folders.
GPU_FILE = "gpu.json"
#: Firefox's own record of how its windows were left, in a data folder.
WINDOW_FILE = "xulstore.json"
#: The window to go back to from maximized: this large at most, with at least
#: this much of the screen left around it.
NORMAL_SIZE, NORMAL_MARGIN = (1280, 729), (160, 171)
#: How long a browser may be without a window before it is taken for closed.
#: On macOS closing the last window leaves the application running.
EMPTY_FOR = 0.6


def launch_options(data: Path) -> dict[str, Any]:
    """What the bundled browser is started with: this computer as it is, the system's proxy included."""
    return {
        "headless": False,
        "persistent_context": True,
        "user_data_dir": str(data),
        # Nothing of the device is made up: the screen, the system and the
        # window are the browser's and the window manager's own.
        "fingerprint_preset": {"screen": {}},
        # Pages are laid out in the window as it is, not in a fixed box inside it.
        "no_viewport": True,
        "i_know_what_im_doing": True,
        # 5 is "use the system's proxy settings", Firefox's own default, said
        # outright so that nothing on the way to the launch decides otherwise.
        "firefox_user_prefs": {"network.proxy.type": SYSTEM_PROXY},
    }


def window_left(screen: tuple[int, int] | None) -> dict[str, str]:
    """How the window is said to have been left: maximized, over a centred normal window.

    `screen` is the display's size as Firefox counts it; without one only
    "maximized" is said, and the normal window is wherever Firefox puts it.
    """
    left = {"sizemode": "maximized"}
    if screen is not None:
        width, height = (
            max(min(most, have - margin), have // 2)
            for most, have, margin in zip(NORMAL_SIZE, screen, NORMAL_MARGIN, strict=True)
        )
        left.update(
            screenX=str((screen[0] - width) // 2),
            screenY=str((screen[1] - height) // 2),
            width=str(width),
            height=str(height),
        )
    return left


def _screen() -> tuple[int, int] | None:
    """This computer's largest display, in the units Firefox lays windows out in."""
    try:
        from camoufox.display import largest_display

        display = largest_display()
    except Exception:  # noqa: BLE001 - no display to ask is not a reason to fail the launch
        return None
    return None if display is None else (int(display.width), int(display.height))


def write_window(data: Path, screen: tuple[int, int] | None) -> None:
    """Say in a new data folder how its window was left, before the browser first reads it."""
    record = {"chrome://browser/content/browser.xhtml": {"main-window": window_left(screen)}}
    (data / WINDOW_FILE).write_text(json.dumps(record), encoding="utf-8")


def _remembered_gpu(file: Path, browser: str) -> tuple[str, str] | None:
    try:
        kept = json.loads(file.read_text(encoding="utf-8"))
        vendor, renderer = kept["gpu"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (
        kept.get("browser") != browser
        or not isinstance(vendor, str)
        or not isinstance(renderer, str)
    ):
        return None
    return vendor, renderer


@contextmanager
def known_gpu(folder: Path) -> Iterator[None]:
    """While a launch is made, answer Camoufox's question about this computer's graphics card.

    Camoufox asks by starting the browser, with a window when the launch has
    one, and remembers the answer only until the application stops. Here the
    answer is kept in `folder` for the browser build it was read from, so the
    question costs a launch once per build; and on macOS, where the same card
    is found without a window, that one launch shows none. Elsewhere it is
    asked as Camoufox would ask, since a browser without a window may draw on
    another device there.

    `host_gpu` is Camoufox's own function, looked up by name each time it
    asks; a Camoufox without it is left to ask in its own way.
    """
    try:
        from camoufox import utils as camoufox_utils
    except ImportError:
        yield
        return
    ask = getattr(camoufox_utils, "host_gpu", None)
    if ask is None:
        yield
        return
    file = folder / GPU_FILE

    def host_gpu(executable_path: Any, headless: bool, env: Any, prefs: Any) -> Any:
        browser = str(executable_path)
        remembered = _remembered_gpu(file, browser)
        if remembered is not None:
            return remembered
        found = ask(executable_path, True if sys.platform == "darwin" else headless, env, prefs)
        if found:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                file.write_text(json.dumps({"browser": browser, "gpu": list(found)}), "utf-8")
            except OSError as exc:
                logger.warning(f"The graphics card could not be remembered: {exc}")
        return found

    camoufox_utils.host_gpu = host_gpu
    try:
        yield
    finally:
        camoufox_utils.host_gpu = ask


def _remove(folder: Path) -> None:
    shutil.rmtree(folder, ignore_errors=True)


class Firefox:
    """The one casual browser of an installation."""

    def __init__(self, root: Path):
        self.root = Path(root) / FOLDER
        self.sessions = BrowserSessionManager()
        self.state: State = "closed"
        self._lock = asyncio.Lock()
        self._data: Path | None = None
        # Held so that the checks a closed page schedules are not collected.
        self._checks: set[asyncio.Task[None]] = set()
        #: Told why, each time it closes without a request having asked: for the
        #: audit log, which a request's own closing is written to by its route.
        self.on_closed_unasked: Callable[[str], Awaitable[None]] | None = None

    def sweep(self) -> None:
        """Remove the data an unclean exit left behind. For when nothing is open."""
        if self.root.is_dir():
            for left in self.root.glob(f"{DATA_PREFIX}*"):
                _remove(left)

    async def open(self) -> State:
        """Open it, or leave it open. Raises OnboardingError when it cannot be started."""
        async with self._lock:
            if self.sessions.is_running(NAME):
                self.state = "open"
                return self.state
            try:
                browser_install.ensure_browser_ready()
            except BrowserLaunchError as exc:
                raise OnboardingError(
                    "The bundled browser is not installed yet", 409, "rpa_firefox_not_installed"
                ) from exc
            self.state = "opening"
            data: Path | None = None
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                data = Path(tempfile.mkdtemp(prefix=DATA_PREFIX, dir=self.root))
                write_window(data, await asyncio.to_thread(_screen))
                with known_gpu(self.root):
                    session = await self.sessions.launch(
                        NAME, launch_options(data), on_exit=self._window_closed
                    )
            except BaseException as exc:
                self.state = "closed"
                if data is not None:
                    await asyncio.to_thread(_remove, data)
                if isinstance(exc, (BrowserLaunchError, OSError)):
                    logger.warning(f"The casual browser did not start: {exc}")
                    raise OnboardingError(
                        "The bundled browser could not be started", 503, "rpa_firefox_failed"
                    ) from exc
                raise
            self._data = data
            self.state = "open"
            self._watch(session.context)
            return self.state

    async def close(self, unasked: str | None = None) -> State:
        """Close it, or leave it closed. Raises OnboardingError when its exit is not confirmed.

        `unasked` says why when no request asked for it; it is then reported as
        any other closing nobody asked for.
        """
        async with self._lock:
            if self.sessions.is_running(NAME):
                self.state = "closing"
                try:
                    await self.sessions.close(NAME)
                except BrowserTerminationError as exc:
                    self.state = "open"
                    raise OnboardingError(
                        "The bundled browser could not be closed", 503, "rpa_firefox_not_closed"
                    ) from exc
            was_open = await self._gone(NAME)
        if was_open and unasked is not None:
            await self._report(unasked)
        return self.state

    async def _gone(self, _name: str) -> bool:
        """It is closed, by this page or by whoever closed its window: drop its data.

        Says whether this call is the one that found it open, so that one
        closing is reported once however many paths notice it. Takes no lock:
        it is also called from inside the teardown `close` waits on.
        """
        was_open = self.state != "closed"
        data, self._data = self._data, None
        self.state = "closed"
        if data is not None:
            await asyncio.to_thread(_remove, data)
        return was_open

    async def _window_closed(self, name: str) -> None:
        """The browser went away by itself: its window was closed, or it was quit."""
        if await self._gone(name):
            await self._report(WINDOW_CLOSED)

    async def _report(self, why: str) -> None:
        """Tell whoever keeps the audit log. Closing never fails for want of a log entry."""
        if self.on_closed_unasked is None:
            return
        try:
            await self.on_closed_unasked(why)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"The casual browser's closing ({why}) was not recorded: {exc}")

    # --- a browser left without a window ------------------------------------------

    def _watch(self, context: Any) -> None:
        """Take the browser for closed once its last window is.

        The context's own close is the usual signal and is already listened
        for. On macOS it does not come when the last window is closed, since
        the application keeps running without one.
        """
        if context is None or not hasattr(context, "pages"):
            return

        def closed(*_: Any) -> None:
            task = asyncio.get_running_loop().create_task(self._close_if_empty(context))
            self._checks.add(task)
            task.add_done_callback(self._checks.discard)

        def opened(page: Any) -> None:
            page.on("close", closed)

        for page in context.pages:
            opened(page)
        context.on("page", opened)

    async def _close_if_empty(self, context: Any) -> None:
        # A window being replaced has no page for a moment; only one that stays empty is closed.
        await asyncio.sleep(EMPTY_FOR)
        session = self.sessions.active_sessions.get(NAME)
        if session is None or session.context is not context or context.pages:
            return
        try:
            await self.sessions.close(NAME)
        except BrowserTerminationError:
            return
        await self._window_closed(NAME)


_firefox: Firefox | None = None


def of(root: Path) -> Firefox:
    """The casual browser of the installation whose data is under `root`."""
    global _firefox
    if _firefox is None or _firefox.root != Path(root) / FOLDER:
        _firefox = Firefox(root)
    return _firefox


async def shutdown() -> None:
    """Close it when the application stops; its data goes with it."""
    if _firefox is not None:
        try:
            await _firefox.close(unasked=APPLICATION_STOPPED)
        except OnboardingError as exc:
            logger.warning(f"The casual browser was not closed on shutdown: {exc}")
