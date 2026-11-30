"""The casual browser of the RPA onboarding page (no real browser launched)."""

import asyncio
import json
from pathlib import Path

import pytest

from camoufox_pm.core import browser_install, host_device
from camoufox_pm.core import browser_session as bs
from camoufox_pm.core.browser_session import BrowserLaunchError
from camoufox_pm.core.onboarding import OnboardingError
from camoufox_pm.core.rpa_onboarding import firefox


class Listened:
    def __init__(self):
        self.handlers: dict[str, list] = {}

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def fire(self, event, *arguments):
        for handler in self.handlers.get(event, []):
            handler(*arguments)


class Page(Listened):
    pass


class Context(Listened):
    """The browser as a launch hands it back: its windows are its pages."""

    def __init__(self):
        super().__init__()
        self.pages = [Page()]

    def close_page(self, page):
        self.pages.remove(page)
        page.fire("close")

    def open_page(self):
        page = Page()
        self.pages.append(page)
        self.fire("page", page)
        return page


class Camoufox:
    def __init__(self, options, fail=None):
        self.options = options
        self.context = Context()
        self.fail = fail
        self.exits = 0
        self.exit_error = None

    async def start(self):
        if self.fail is not None:
            raise self.fail
        return self.context

    async def __aexit__(self, *_exc):
        self.exits += 1
        if self.exit_error is not None:
            raise self.exit_error


class Launched(list):
    """Every browser a test starts, in order; set `fail` to have the next one not start."""

    fail: Exception | None = None


@pytest.fixture
def launched(monkeypatch):
    made = Launched()

    def start(**options):
        made.append(Camoufox(options, made.fail))
        return made[-1]

    monkeypatch.setattr(bs, "CAMOUFOX_AVAILABLE", True)
    monkeypatch.setattr(bs, "AsyncCamoufox", start)
    monkeypatch.setattr(browser_install, "ensure_browser_ready", lambda: None)
    monkeypatch.setattr(firefox, "EMPTY_FOR", 0.01)
    monkeypatch.setattr(host_device, "screen", lambda: (1440, 900))
    return made


@pytest.fixture
def browser(tmp_path, launched):
    return firefox.Firefox(tmp_path)


def folders(browser):
    """Its data folders; the graphics card it remembers is kept beside them and is not one."""
    return sorted(browser.root.glob("window-*")) if browser.root.is_dir() else []


async def settled(browser):
    """Let what a closed window or page scheduled run to its end."""
    for _ in range(50):
        await asyncio.sleep(0.01)
        pending = [*browser._checks, *browser.sessions._exit_tasks]
        if not pending:
            return
    raise AssertionError("teardown did not settle")


def refusal(error) -> tuple[int, str]:
    return error.value.status_code, error.value.code


# --- what it is started with ---------------------------------------------------


def test_it_is_this_computer_as_it_is_on_the_systems_own_proxy_settings(tmp_path):
    options = firefox.launch_options(tmp_path / "data")

    assert options["headless"] is False
    # Nothing of the device is made up, and no window size is asked for.
    assert options["fingerprint_preset"] == {"screen": {}}
    assert not {"config", "screen", "window", "os", "fingerprint"} & options.keys()
    assert options["no_viewport"] is True
    # No proxy of its own, from the library or a profile; the system's settings are followed.
    assert "proxy" not in options
    assert options["firefox_user_prefs"]["network.proxy.type"] == 5
    assert (options["persistent_context"], options["user_data_dir"]) == (
        True,
        str(tmp_path / "data"),
    )


def test_no_extension_of_ours_is_loaded(tmp_path):
    """One could only maximize the window some seconds after it is up."""
    assert "addons" not in firefox.launch_options(tmp_path)
    assert not (Path(firefox.__file__).parent / "window_layout").exists()


# --- how the window is left ----------------------------------------------------


async def test_how_the_window_was_left_is_in_the_folder_before_the_browser_reads_it(
    browser, launched, monkeypatch
):
    seen = {}

    class Reading(Camoufox):
        async def start(self):
            seen["record"] = json.loads(
                (Path(self.options["user_data_dir"]) / "xulstore.json").read_text()
            )
            return await super().start()

    monkeypatch.setattr(bs, "AsyncCamoufox", lambda **options: Reading(options))

    await browser.open()

    assert seen["record"] == {
        "chrome://browser/content/browser.xhtml": {
            "main-window": host_device.window_left((1440, 900))
        }
    }


async def test_a_computer_whose_display_cannot_be_asked_still_opens(browser, launched, monkeypatch):
    monkeypatch.setattr(host_device, "screen", lambda: None)

    assert await browser.open() == "open"

    (data,) = folders(browser)
    assert json.loads((data / "xulstore.json").read_text()) == {
        "chrome://browser/content/browser.xhtml": {"main-window": {"sizemode": "maximized"}}
    }


# --- this computer's graphics card ---------------------------------------------


async def test_this_computers_card_is_remembered_beside_the_installations_data(
    browser, launched, monkeypatch, tmp_path
):
    from camoufox import utils

    calls = []

    def own(executable_path, headless, env, prefs):
        calls.append(headless)
        return ("Intel Inc.", "Intel(R) HD Graphics, or similar")

    monkeypatch.setattr(utils, "host_gpu", own)

    class Asking(Camoufox):
        async def start(self):
            # As Camoufox does on the way to a launch.
            utils.host_gpu("/browsers/158/camoufox", False, {}, {})
            return await super().start()

    monkeypatch.setattr(bs, "AsyncCamoufox", lambda **options: Asking(options))

    await browser.open()
    await browser.close()
    await browser.open()

    assert len(calls) == 1
    # Shared with the profiles' browsers, so not among its own data folders.
    assert (tmp_path / "host-gpu.json").is_file()
    assert not (browser.root / "gpu.json").exists()


# --- opening and closing -------------------------------------------------------


async def test_it_is_closed_until_it_is_opened(browser, launched):
    assert browser.state == "closed"
    assert launched == [] and folders(browser) == []


async def test_opening_starts_one_browser_on_a_folder_of_its_own(browser, launched, tmp_path):
    assert await browser.open() == "open"

    assert browser.state == "open"
    (data,) = folders(browser)
    assert data.parent == tmp_path / "rpa-firefox"
    assert launched[0].options["user_data_dir"] == str(data)
    # Kept apart from the profiles' browsers.
    assert list(browser.sessions.active_sessions) == [firefox.NAME]


async def test_one_at_a_time(browser, launched):
    await browser.open()

    assert await browser.open() == "open"
    assert len(launched) == 1 and len(folders(browser)) == 1


async def test_two_openings_at_once_start_one_browser(browser, launched):
    assert await asyncio.gather(browser.open(), browser.open()) == ["open", "open"]

    assert len(launched) == 1


async def test_closing_ends_the_browser_and_removes_its_data(browser, launched):
    await browser.open()
    (data,) = folders(browser)
    (data / "cookies.sqlite").write_text("signed in")

    assert await browser.close() == "closed"

    assert browser.state == "closed"
    assert launched[0].exits == 1
    assert folders(browser) == []
    assert browser.sessions.active_sessions == {}


async def test_closing_what_is_closed_is_fine(browser, launched):
    assert await browser.close() == "closed"
    await browser.open()
    await browser.close()

    assert await browser.close() == "closed"
    assert launched[0].exits == 1


async def test_every_opening_starts_from_nothing(browser, launched):
    await browser.open()
    (first,) = folders(browser)
    await browser.close()

    await browser.open()

    (second,) = folders(browser)
    # Nothing in it but how the window is to open.
    assert second != first and [item.name for item in second.iterdir()] == ["xulstore.json"]
    assert len(launched) == 2


# --- when it cannot ------------------------------------------------------------


async def test_a_browser_that_is_not_installed_is_said(browser, launched, monkeypatch):
    def missing():
        raise BrowserLaunchError("The browser needs setup.")

    monkeypatch.setattr(browser_install, "ensure_browser_ready", missing)

    with pytest.raises(OnboardingError) as error:
        await browser.open()

    assert refusal(error) == (409, "rpa_firefox_not_installed")
    assert browser.state == "closed"
    assert launched == [] and folders(browser) == []


async def test_a_browser_that_does_not_start_leaves_nothing(browser, launched):
    launched.fail = RuntimeError("no display")

    with pytest.raises(OnboardingError) as error:
        await browser.open()

    assert refusal(error) == (503, "rpa_firefox_failed")
    # What went wrong is logged, not handed to the page.
    assert "no display" not in str(error.value)
    assert browser.state == "closed"
    assert folders(browser) == []
    launched.fail = None
    assert await browser.open() == "open"


async def test_a_browser_whose_exit_is_not_confirmed_is_still_open(browser, launched):
    await browser.open()
    launched[0].exit_error = RuntimeError("driver gone")

    with pytest.raises(OnboardingError) as error:
        await browser.close()

    assert refusal(error) == (503, "rpa_firefox_not_closed")
    assert browser.state == "open"
    assert len(folders(browser)) == 1
    launched[0].exit_error = None
    assert await browser.close() == "closed"
    assert folders(browser) == []


# --- closed by hand ------------------------------------------------------------


async def test_a_browser_quit_by_hand_is_closed_and_its_data_removed(browser, launched):
    await browser.open()

    launched[0].context.fire("close")
    await settled(browser)

    assert browser.state == "closed"
    assert folders(browser) == []
    assert await browser.open() == "open"
    assert len(launched) == 2


async def test_a_browser_left_without_a_window_is_closed(browser, launched):
    """On macOS closing the last window leaves the application running."""
    await browser.open()
    context = launched[0].context

    context.close_page(context.pages[0])
    await settled(browser)

    assert browser.state == "closed"
    assert launched[0].exits == 1
    assert folders(browser) == []


async def test_closing_one_of_two_windows_leaves_it_open(browser, launched):
    await browser.open()
    context = launched[0].context
    second = context.open_page()

    context.close_page(second)
    await settled(browser)

    assert browser.state == "open"
    assert launched[0].exits == 0
    # The window opened later is watched too.
    third = context.open_page()
    context.close_page(context.pages[0])
    context.close_page(third)
    await settled(browser)
    assert browser.state == "closed"


async def test_a_window_replaced_at_once_does_not_close_it(browser, launched):
    await browser.open()
    context = launched[0].context

    context.close_page(context.pages[0])
    context.open_page()
    await settled(browser)

    assert browser.state == "open"
    assert launched[0].exits == 0


# --- closings nobody asked for -------------------------------------------------


@pytest.fixture
def told(browser):
    """Why the browser closed, each time it did without a request asking."""
    reasons: list[str] = []

    async def note(why):
        reasons.append(why)

    browser.on_closed_unasked = note
    return reasons


async def test_a_closing_that_was_asked_for_is_not_reported_as_unasked(browser, launched, told):
    await browser.open()

    await browser.close()
    await browser.close()

    assert told == []


async def test_a_browser_quit_by_hand_is_reported_once(browser, launched, told):
    await browser.open()

    launched[0].context.fire("close")
    launched[0].context.fire("close")
    await settled(browser)

    assert told == ["window_closed"]
    # Closing what is already closed adds nothing.
    await browser.close()
    assert told == ["window_closed"]


async def test_a_browser_left_without_a_window_is_reported_once(browser, launched, told):
    await browser.open()
    context = launched[0].context

    context.close_page(context.pages[0])
    await settled(browser)
    # The application quitting afterwards is the same closing, not another.
    context.fire("close")
    await settled(browser)

    assert told == ["window_closed"]


async def test_every_opening_that_is_closed_by_hand_is_reported(browser, launched, told):
    for index in range(2):
        await browser.open()
        launched[index].context.fire("close")
        await settled(browser)

    assert told == ["window_closed", "window_closed"]


async def test_a_report_that_fails_does_not_keep_it_from_closing(browser, launched):
    async def broken(_why):
        raise RuntimeError("the audit log is locked")

    browser.on_closed_unasked = broken
    await browser.open()

    launched[0].context.fire("close")
    await settled(browser)

    assert browser.state == "closed"
    assert folders(browser) == []


# --- what is left behind -------------------------------------------------------


async def test_what_an_unclean_exit_left_is_swept(tmp_path, launched):
    left = tmp_path / "rpa-firefox" / "window-old"
    left.mkdir(parents=True)
    (left / "cookies.sqlite").write_text("x")
    (tmp_path / "rpa-firefox" / "gpu.json").write_text("{}")
    (tmp_path / "profiles").mkdir()

    firefox.Firefox(tmp_path).sweep()

    assert not left.exists()
    # Where an earlier version kept the card it had read; it is kept elsewhere now.
    assert not (tmp_path / "rpa-firefox" / "gpu.json").exists()
    # Nothing else of the installation is touched.
    assert (tmp_path / "profiles").is_dir()
    # Nothing to sweep is nothing to do.
    firefox.Firefox(tmp_path / "elsewhere").sweep()


async def test_there_is_one_for_an_installation_and_it_closes_with_the_application(
    tmp_path, launched, monkeypatch
):
    monkeypatch.setattr(firefox, "_firefox", None)
    await firefox.shutdown()
    browser = firefox.of(tmp_path)
    assert firefox.of(tmp_path) is browser
    await browser.open()

    reasons: list[str] = []

    async def note(why):
        reasons.append(why)

    browser.on_closed_unasked = note

    await firefox.shutdown()

    assert browser.state == "closed"
    assert launched[0].exits == 1
    assert folders(browser) == []
    # Nobody asked: the application stopped with it open. Stopping again adds nothing.
    assert reasons == ["application_stopped"]
    await firefox.shutdown()
    assert reasons == ["application_stopped"]
    assert firefox.of(tmp_path / "other") is not browser
