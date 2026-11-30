"""What a browser takes from the computer it runs on (no real browser launched)."""

import json

import pytest

from camoufox_pm.core import host_device

PIN = {
    "navigator.userAgent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:158.0) Gecko/20100101 Firefox/158.0",
    "navigator.platform": "MacIntel",
    "navigator.hardwareConcurrency": 10,
    "screen.width": 1920,
    "screen.height": 1080,
    "screen.availWidth": 1920,
    "screen.availHeight": 1055,
    "screen.colorDepth": 30,
    "window.outerWidth": 1280,
    "window.outerHeight": 720,
    "window.screenX": 4,
    "window.history.length": 3,
    "webGl:vendor": "Apple",
    "webGl:renderer": "Apple M1, or similar",
    "webGl:parameters": {"3379": 16384},
    "webGl2:supportedExtensions": ["EXT_color_buffer_float"],
    "canvas:seed": 71,
    "fonts": ["Helvetica"],
}
NOT_HARDWARE = {
    key: value for key, value in PIN.items() if not key.startswith(("screen.", "window.", "webGl"))
}


@pytest.fixture
def on(monkeypatch):
    """Say which operating system this computer runs."""

    def set_host(name):
        monkeypatch.setattr(host_device, "host_os", lambda: name)

    return set_host


# --- a profile's pin -----------------------------------------------------------


def test_the_screen_the_window_and_the_card_are_left_to_this_computer(on):
    on("macos")

    kept = host_device.without_host_values(PIN, "macos")

    assert kept == {**NOT_HARDWARE, "window.history.length": 3}
    # The pin itself is as it was: only what is handed over differs.
    assert PIN["screen.width"] == 1920 and PIN["webGl:renderer"] == "Apple M1, or similar"


@pytest.mark.parametrize("pinned_os", ["windows", "linux", None])
def test_a_profile_of_another_system_keeps_its_card(on, pinned_os):
    """A Windows profile cannot claim a Mac's graphics card."""
    on("macos")

    kept = host_device.without_host_values(PIN, pinned_os)

    assert kept["webGl:renderer"] == "Apple M1, or similar"
    assert kept["webGl:parameters"] == {"3379": 16384}
    assert not [key for key in kept if key.startswith("screen.")]
    assert [key for key in kept if key.startswith("window.")] == ["window.history.length"]


def test_a_computer_whose_system_is_not_known_changes_no_card(on):
    on(None)

    assert "webGl:renderer" in host_device.without_host_values(PIN, None)
    assert "webGl:renderer" in host_device.without_host_values(PIN, "macos")


def test_a_launch_is_made_to_follow_this_computer(on, tmp_path, monkeypatch):
    on("macos")
    monkeypatch.setattr(host_device, "screen", lambda: (1440, 900))
    options = {"config": dict(PIN), "window": (1280, 720), "user_data_dir": str(tmp_path / "data")}

    host_device.leave_to_this_computer(options, "macos")

    assert options["config"] == {**NOT_HARDWARE, "window.history.length": 3}
    # Nothing is drawn afresh in place of what was left out, and no size is asked for.
    assert options["fingerprint_preset"] == {"screen": {}}
    assert "window" not in options and "screen" not in options
    assert options["no_viewport"] is True
    assert json.loads((tmp_path / "data" / "xulstore.json").read_text()) == {
        "chrome://browser/content/browser.xhtml": {
            "main-window": {
                "sizemode": "maximized",
                "screenX": "80",
                "screenY": "85",
                "width": "1280",
                "height": "729",
            }
        }
    }


def test_a_window_size_asked_for_with_the_launch_is_left_as_asked(on, tmp_path):
    on("macos")
    options = {"config": dict(PIN), "window": (1600, 900), "user_data_dir": str(tmp_path)}

    host_device.leave_to_this_computer(options, "macos", keep_window=True)

    assert options["window"] == (1600, 900)
    assert "no_viewport" not in options
    assert not (tmp_path / "xulstore.json").exists()
    # The screen and the card follow this computer all the same.
    assert "screen.width" not in options["config"]
    assert "webGl:renderer" not in options["config"]


def test_a_preset_the_launch_already_names_is_not_replaced(on, tmp_path):
    on("macos")
    options = {"config": {}, "fingerprint_preset": {"screen": {"width": 1}}}

    host_device.leave_to_this_computer(options, "macos")

    assert options["fingerprint_preset"] == {"screen": {"width": 1}}


def test_a_folder_that_cannot_be_written_does_not_stop_the_launch(on, tmp_path):
    on("macos")
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    options = {"config": dict(PIN), "user_data_dir": str(blocked / "data")}

    host_device.leave_to_this_computer(options, "macos")

    assert "screen.width" not in options["config"]


# --- how the window is left ----------------------------------------------------


def test_the_window_is_said_to_have_been_left_maximized_over_a_centred_one():
    assert host_device.window_left((1440, 900)) == {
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
    left = host_device.window_left(screen)

    assert tuple(int(left[key]) for key in ("screenX", "screenY", "width", "height")) == window
    x, y, width, height = window
    assert (x, y) == ((screen[0] - width) // 2, (screen[1] - height) // 2)
    assert left["sizemode"] == "maximized"


def test_without_a_display_to_ask_only_maximized_is_said():
    assert host_device.window_left(None) == {"sizemode": "maximized"}


def test_what_else_the_browser_recorded_of_its_layout_is_kept(tmp_path):
    """A profile's data folder is not new: the browser has written there before."""
    record = {
        "chrome://browser/content/browser.xhtml": {
            "main-window": {"sizemode": "normal", "width": "900", "height": "600"},
            "sidebar-box": {"sidebarcommand": "viewBookmarksSidebar"},
        },
        "chrome://browser/content/places/places.xhtml": {"placesContentSplitter": {"x": "1"}},
    }
    (tmp_path / "xulstore.json").write_text(json.dumps(record))

    host_device.write_window(tmp_path, (1440, 900))

    written = json.loads((tmp_path / "xulstore.json").read_text())
    browser = written["chrome://browser/content/browser.xhtml"]
    assert browser["main-window"] == host_device.window_left((1440, 900))
    assert browser["sidebar-box"] == {"sidebarcommand": "viewBookmarksSidebar"}
    assert written["chrome://browser/content/places/places.xhtml"] == {
        "placesContentSplitter": {"x": "1"}
    }


@pytest.mark.parametrize(
    "kept", ["", "not json", "[]", '{"chrome://browser/content/browser.xhtml": 7}']
)
def test_a_record_that_cannot_be_read_is_written_afresh(tmp_path, kept):
    (tmp_path / "xulstore.json").write_text(kept)

    host_device.write_window(tmp_path, None)

    written = json.loads((tmp_path / "xulstore.json").read_text())
    assert written["chrome://browser/content/browser.xhtml"]["main-window"] == {
        "sizemode": "maximized"
    }


def test_a_display_that_cannot_be_asked_is_no_display(monkeypatch):
    import camoufox.display

    def broken():
        raise RuntimeError("no monitors")

    monkeypatch.setattr(camoufox.display, "largest_display", broken)
    assert host_device.screen() is None
    monkeypatch.setattr(camoufox.display, "largest_display", lambda: None)
    assert host_device.screen() is None
    monkeypatch.setattr(
        camoufox.display, "largest_display", lambda: camoufox.display.DisplaySize(1440, 900)
    )
    assert host_device.screen() == (1440, 900)


# --- this computer's graphics card ---------------------------------------------

CARD = ("Intel Inc.", "Intel(R) HD Graphics, or similar")


class Asked:
    """Stands in for Camoufox's own way of reading the graphics card: a whole launch."""

    def __init__(self):
        self.answer = CARD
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
    """Ask as Camoufox does on the way to a launch."""
    from camoufox import utils

    host_device.remember_gpu(folder)
    return utils.host_gpu(browser, headless, {}, {})


def cards(folder):
    return json.loads((folder / "host-gpu.json").read_text())["cards"]


def test_the_graphics_card_is_read_once_and_remembered(tmp_path, asked, monkeypatch):
    monkeypatch.setattr(host_device.sys, "platform", "darwin")

    first = ask(tmp_path)
    again = ask(tmp_path)

    assert first == again == CARD
    assert len(asked.calls) == 1
    assert cards(tmp_path) == {"/browsers/158/camoufox|any": list(CARD)}


def test_on_macos_it_is_read_without_a_window_and_serves_both(tmp_path, asked, monkeypatch):
    monkeypatch.setattr(host_device.sys, "platform", "darwin")

    ask(tmp_path, headless=False)
    ask(tmp_path, headless=True)

    assert asked.calls == [("/browsers/158/camoufox", True)]


def test_elsewhere_it_is_read_as_camoufox_would_and_kept_apart(tmp_path, asked, monkeypatch):
    """A browser without a window may draw on another device there."""
    monkeypatch.setattr(host_device.sys, "platform", "win32")

    ask(tmp_path, headless=False)
    ask(tmp_path, headless=True)
    ask(tmp_path, headless=False)

    assert asked.calls == [("/browsers/158/camoufox", False), ("/browsers/158/camoufox", True)]
    assert set(cards(tmp_path)) == {
        "/browsers/158/camoufox|window",
        "/browsers/158/camoufox|headless",
    }


def test_another_build_of_the_browser_is_asked_anew_and_both_are_kept(tmp_path, asked):
    ask(tmp_path, browser="/browsers/158/camoufox")
    ask(tmp_path, browser="/browsers/159/camoufox")
    ask(tmp_path, browser="/browsers/158/camoufox")

    assert [call[0] for call in asked.calls] == ["/browsers/158/camoufox", "/browsers/159/camoufox"]
    assert len(cards(tmp_path)) == 2


@pytest.mark.parametrize("kept", ["", "not json", "[]", '{"cards": []}', '{"cards": {"x": 1}}'])
def test_what_cannot_be_read_back_is_asked_again(tmp_path, asked, kept):
    (tmp_path / "host-gpu.json").write_text(kept)

    assert ask(tmp_path) == CARD
    assert len(asked.calls) == 1
    assert ask(tmp_path) == CARD
    assert len(asked.calls) == 1


def test_a_computer_without_one_is_not_remembered_as_such(tmp_path, asked):
    asked.answer = None

    assert ask(tmp_path) is None
    assert ask(tmp_path) is None

    assert len(asked.calls) == 2
    assert not (tmp_path / "host-gpu.json").exists()


def test_camoufoxs_function_is_replaced_once_and_the_folder_last_named_is_used(tmp_path, asked):
    from camoufox import utils

    host_device.remember_gpu(tmp_path / "first")
    replaced = utils.host_gpu
    host_device.remember_gpu(tmp_path / "second")

    assert utils.host_gpu is replaced is not asked
    assert replaced.asks is asked
    utils.host_gpu("/browsers/158/camoufox", False, {}, {})
    assert (tmp_path / "second" / "host-gpu.json").is_file()
    assert not (tmp_path / "first").exists()


def test_a_camoufox_that_asks_differently_is_left_to_itself(tmp_path, monkeypatch):
    from camoufox import utils

    monkeypatch.delattr(utils, "host_gpu")

    host_device.remember_gpu(tmp_path)

    assert not hasattr(utils, "host_gpu")


def test_camoufox_still_asks_the_way_this_relies_on():
    """If this fails after an upgrade, a first launch shows a second window again."""
    import inspect

    from camoufox import utils

    asks = getattr(utils.host_gpu, "asks", utils.host_gpu)
    assert list(inspect.signature(asks).parameters) == [
        "executable_path",
        "headless",
        "env",
        "prefs",
    ]
    assert "host_gpu(" in inspect.getsource(utils.launch_options)
