"""The casual browser of the RPA onboarding page (no real browser launched)."""

import asyncio
import json
from pathlib import Path

import pytest

from camoufox_pm.core import browser_install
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
    monkeypatch.setattr(firefox, "_screen", lambda: (1440, 900))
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


def test_the_window_is_said_to_have_been_left_maximized_over_a_centred_one():
    assert firefox.window_left((1440, 900)) == {
        "sizemode": "maximized",
        "screenX": "80",
        "screenY": "85",
        "width": "1280",
        "height": "729",
    }


@pytest.mark.parametrize(
    ("screen", "window"),
    [
        # A large display: the usual size, in the middle.
        ((2560, 1440), (640, 355, 1280, 729)),
        ((1920, 1080), (320, 175, 1280, 729)),
        # A small one: room is left around the window.
        ((1366, 768), (80, 85, 1206, 597)),
        # A very small one: never less than half the display each way.
        ((300, 200), (75, 50, 150, 100)),
    ],
)
def test_the_normal_window_is_centred_and_fits_the_display(screen, window):
    left = firefox.window_left(screen)

    assert tuple(int(left[key]) for key in ("screenX", "screenY", "width", "height")) == window
    x, y, width, height = window
    assert (x, y) == ((screen[0] - width) // 2, (screen[1] - height) // 2)
    assert left["sizemode"] == "maximized"


def test_without_a_display_to_ask_only_maximized_is_said():
    assert firefox.window_left(None) == {"sizemode": "maximized"}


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
        "chrome://browser/content/browser.xhtml": {"main-window": firefox.window_left((1440, 900))}
    }


async def test_a_computer_whose_display_cannot_be_asked_still_opens(browser, launched, monkeypatch):
    monkeypatch.setattr(firefox, "_screen", lambda: None)

    assert await browser.open() == "open"

    (data,) = folders(browser)
    assert json.loads((data / "xulstore.json").read_text()) == {
        "chrome://browser/content/browser.xhtml": {"main-window": {"sizemode": "maximized"}}
    }


# --- this computer's graphics card ---------------------------------------------


class Asked:
    """Stands in for Camoufox's own way of reading the graphics card: a whole launch."""

    def __init__(self, answer=("Intel Inc.", "Intel(R) HD Graphics, or similar")):
        self.answer = answer
        self.calls: list[tuple] = []

    def __call__(self, executable_path, headless, env, prefs):
        self.calls.append((str(executable_path), headless))
        return self.answer


@pytest.fixture
def asked(monkeypatch):
    from camoufox import utils

    stand_in = Asked()
    monkeypatch.setattr(utils, "host_gpu", stand_in)
    return stand_in


def ask(folder, browser="/browsers/158/camoufox", headless=False):
    """Ask as Camoufox does while a launch is made."""
    from camoufox import utils

    with firefox.known_gpu(folder):
        return utils.host_gpu(browser, headless, {}, {})


def test_the_graphics_card_is_read_once_and_remembered(tmp_path, asked):
    first = ask(tmp_path)
    again = ask(tmp_path)

    assert first == again == ("Intel Inc.", "Intel(R) HD Graphics, or similar")
    assert len(asked.calls) == 1
    assert json.loads((tmp_path / "gpu.json").read_text()) == {
        "browser": "/browsers/158/camoufox",
        "gpu": ["Intel Inc.", "Intel(R) HD Graphics, or similar"],
    }


@pytest.mark.parametrize(("platform", "windowless"), [("darwin", True), ("win32", False)])
def test_it_is_read_without_a_window_only_where_that_is_known_to_agree(
    tmp_path, asked, monkeypatch, platform, windowless
):
    monkeypatch.setattr(firefox.sys, "platform", platform)

    ask(tmp_path, headless=False)

    assert asked.calls == [("/browsers/158/camoufox", windowless)]


def test_another_build_of_the_browser_is_asked_anew(tmp_path, asked):
    ask(tmp_path, browser="/browsers/158/camoufox")

    ask(tmp_path, browser="/browsers/159/camoufox")

    assert [call[0] for call in asked.calls] == ["/browsers/158/camoufox", "/browsers/159/camoufox"]
    assert json.loads((tmp_path / "gpu.json").read_text())["browser"] == "/browsers/159/camoufox"


@pytest.mark.parametrize("kept", ["", "not json", "[]", '{"browser": "/browsers/158/camoufox"}'])
def test_what_cannot_be_read_back_is_asked_again(tmp_path, asked, kept):
    (tmp_path / "gpu.json").write_text(kept)

    assert ask(tmp_path) == asked.answer
    assert len(asked.calls) == 1


def test_a_computer_without_one_is_not_remembered_as_such(tmp_path, asked):
    asked.answer = None

    assert ask(tmp_path) is None
    assert ask(tmp_path) is None

    assert len(asked.calls) == 2
    assert not (tmp_path / "gpu.json").exists()


def test_camoufoxs_own_way_of_asking_is_back_once_the_launch_is_made(tmp_path, asked):
    from camoufox import utils

    with firefox.known_gpu(tmp_path):
        assert utils.host_gpu is not asked
    assert utils.host_gpu is asked

    with pytest.raises(RuntimeError), firefox.known_gpu(tmp_path):
        raise RuntimeError("the launch failed")
    assert utils.host_gpu is asked


def test_a_camoufox_that_asks_differently_is_left_to_itself(tmp_path, monkeypatch):
    from camoufox import utils

    monkeypatch.delattr(utils, "host_gpu")

    with firefox.known_gpu(tmp_path):
        assert not hasattr(utils, "host_gpu")


def test_camoufox_still_asks_the_way_this_relies_on():
    """If this fails after an upgrade, the first launch shows a second window again."""
    import inspect

    from camoufox import utils

    assert list(inspect.signature(utils.host_gpu).parameters) == [
        "executable_path",
        "headless",
        "env",
        "prefs",
    ]
    assert "host_gpu(" in inspect.getsource(utils.launch_options)


async def test_the_card_is_asked_for_while_the_browser_is_started(
    browser, launched, asked, monkeypatch
):
    from camoufox import utils

    class Asking(Camoufox):
        async def start(self):
            # As Camoufox does on the way to a launch.
            utils.host_gpu("/browsers/158/camoufox", False, {}, {})
            return await super().start()

    monkeypatch.setattr(bs, "AsyncCamoufox", lambda **options: Asking(options))

    await browser.open()
    await browser.close()
    await browser.open()

    assert len(asked.calls) == 1
    assert (browser.root / "gpu.json").is_file()
    assert utils.host_gpu is asked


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
    # The graphics card is remembered across starts; nothing else of the installation is touched.
    assert (tmp_path / "rpa-firefox" / "gpu.json").is_file()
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
