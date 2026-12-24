"""What a browser takes from the computer it runs on (no real browser launched)."""

import json

import pytest

from camoufox_pm.core import host_device

# The real one: every test starts with it replaced, so that none reads a card.
this_computers_card = getattr(host_device, "card", None)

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


def test_a_modern_sample_can_keep_its_recorded_card(on):
    on("macos")

    kept = host_device.without_host_values(PIN, "macos", keep_gpu=True)

    assert kept["webGl:renderer"] == PIN["webGl:renderer"]
    assert kept["webGl:parameters"] == PIN["webGl:parameters"]
    assert kept["webGl2:supportedExtensions"] == PIN["webGl2:supportedExtensions"]
    assert "screen.width" not in kept
    assert [key for key in kept if key.startswith("window.")] == ["window.history.length"]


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
    # Nothing is drawn afresh in place of what was left out, and each profile gets its own salt.
    assert options["fingerprint_preset"] == host_device.replay_preset(options["config"], "macos")
    assert options["fingerprint_preset"]["screen"] == {}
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


# --- a machine that keeps its own screen ---------------------------------------


def test_a_machine_that_keeps_its_screen_loses_only_the_card(on):
    on("macos")

    kept = host_device.without_host_values(PIN, "macos", own_screen=True)

    assert kept == {key: value for key, value in PIN.items() if not key.startswith("webGl")}


def test_of_another_system_it_keeps_its_card_too(on):
    on("macos")

    assert host_device.without_host_values(PIN, "windows", own_screen=True) == PIN


def test_a_window_that_fits_its_screen_and_the_display_keeps_its_size():
    fitted = host_device.fitted_window(PIN, (1440, 900))

    assert (fitted["window.outerWidth"], fitted["window.outerHeight"]) == (1280, 720)
    assert {key: value for key, value in fitted.items() if key != "window.outerWidth"} == {
        key: value
        for key, value in PIN.items()
        if key not in ("window.outerWidth", "window.screenX")
    }


def test_its_corner_is_never_said():
    """A page learns where the window really is from the pointer."""
    config = {**PIN, "window.screenX": 984, "window.screenY": 30}

    fitted = host_device.fitted_window(config, (1440, 900))

    assert "window.screenX" not in fitted and "window.screenY" not in fitted
    assert fitted["window.history.length"] == 3
    assert config["window.screenX"] == 984


def test_a_window_larger_than_the_display_is_made_to_fit_it():
    """A 2560 wide window on a 1440 wide display would hang over its edge."""
    config = {
        "screen.width": 2560,
        "screen.height": 1440,
        "screen.availWidth": 2560,
        "screen.availHeight": 1364,
        "window.outerWidth": 2560,
        "window.outerHeight": 1364,
    }

    fitted = host_device.fitted_window(config, (1440, 900))

    # The screen is the machine's own; only the window gives way.
    assert {key: fitted[key] for key in config if key.startswith("screen.")} == {
        key: value for key, value in config.items() if key.startswith("screen.")
    }
    # As a normal window on this display: one that fills it is moved off its edge.
    assert (fitted["window.outerWidth"], fitted["window.outerHeight"]) == (1280, 729)
    assert config["window.outerWidth"] == 2560


def test_clamped_outer_window_drops_stale_inner_dimensions():
    config = {
        "screen.width": 1920,
        "screen.height": 1080,
        "screen.availWidth": 1920,
        "screen.availHeight": 1032,
        "window.outerWidth": 1920,
        "window.outerHeight": 1032,
        "window.innerWidth": 1920,
        "window.innerHeight": 946,
    }

    fitted = host_device.fitted_window(config, (3840, 1200))

    assert (fitted["window.outerWidth"], fitted["window.outerHeight"]) == (1880, 992)
    assert "window.innerWidth" not in fitted and "window.innerHeight" not in fitted


def test_only_the_side_that_does_not_fit_is_changed():
    config = {
        "screen.width": 1512,
        "screen.height": 982,
        "screen.availHeight": 906,
        "window.outerWidth": 1200,
        "window.outerHeight": 906,
    }

    fitted = host_device.fitted_window(config, (1440, 900))

    assert (fitted["window.outerWidth"], fitted["window.outerHeight"]) == (1200, 729)


def test_a_machine_without_a_window_gets_one_inside_its_own_screen():
    """Left to itself the window would be as wide as this display allows, wider than the screen."""
    config = {
        "screen.width": 1280,
        "screen.height": 720,
        "screen.availWidth": 1280,
        "screen.availHeight": 644,
    }

    fitted = host_device.fitted_window(config, (1440, 900))

    # With a margin: put a few pixels in from the corner, it is still inside the screen.
    assert (fitted["window.outerWidth"], fitted["window.outerHeight"]) == (1240, 604)


def test_a_window_as_large_as_its_own_screen_is_made_to_fit_inside_it():
    config = {"screen.width": 1280, "screen.height": 720, "window.outerWidth": 1280}

    assert host_device.fitted_window(config, (2560, 1440))["window.outerWidth"] == 1240


def test_without_a_display_to_ask_the_window_fits_its_screen_alone():
    config = {"screen.width": 2560, "screen.height": 1440, "window.outerWidth": 3000}

    fitted = host_device.fitted_window(config, None)

    assert (fitted["window.outerWidth"], fitted["window.outerHeight"]) == (2520, 1400)


def test_on_a_small_display_the_window_is_at_least_half_of_it():
    config = {"screen.width": 1920, "screen.height": 1080}

    fitted = host_device.fitted_window(config, (300, 300))

    assert (fitted["window.outerWidth"], fitted["window.outerHeight"]) == (150, 150)


def test_a_machine_without_a_screen_is_left_its_size():
    assert host_device.fitted_window({"window.outerWidth": 5000}, None) == {
        "window.outerWidth": 5000
    }


def test_a_launch_is_made_to_show_its_own_screen(on, tmp_path, monkeypatch):
    on("macos")
    monkeypatch.setattr(host_device, "screen", lambda: (1440, 900))
    options = {"config": dict(PIN), "window": (1280, 720), "user_data_dir": str(tmp_path / "data")}

    host_device.keep_its_screen(options, "macos")

    config = options["config"]
    assert (config["screen.width"], config["screen.height"]) == (1920, 1080)
    assert (config["window.outerWidth"], config["window.outerHeight"]) == (1280, 720)
    assert "window.screenX" not in config
    # The card follows this computer all the same, and nothing is drawn in its place.
    assert not [key for key in config if key.startswith("webGl")]
    assert options["fingerprint_preset"] == host_device.replay_preset(config, "macos")
    assert options["fingerprint_preset"]["screen"] == {}
    assert "window" not in options and options["no_viewport"] is True
    # Its window is said to have been left in the middle of the display, not maximized.
    assert json.loads((tmp_path / "data" / "xulstore.json").read_text()) == {
        "chrome://browser/content/browser.xhtml": {
            "main-window": {
                "sizemode": "normal",
                "width": "1280",
                "height": "720",
                "screenX": "80",
                "screenY": "90",
            }
        }
    }


def test_a_folder_last_left_maximized_says_so_no_longer(on, tmp_path, monkeypatch):
    """An account opened before followed this computer's screen, maximized."""
    on("macos")
    monkeypatch.setattr(host_device, "screen", lambda: (1440, 900))
    host_device.write_window(tmp_path, (1440, 900))
    kept = json.loads((tmp_path / "xulstore.json").read_text())
    kept["chrome://browser/content/browser.xhtml"]["sidebar-box"] = {"width": "300"}
    (tmp_path / "xulstore.json").write_text(json.dumps(kept))
    options = {"config": dict(PIN), "user_data_dir": str(tmp_path)}

    host_device.keep_its_screen(options, "macos")

    document = json.loads((tmp_path / "xulstore.json").read_text())[
        "chrome://browser/content/browser.xhtml"
    ]
    assert document["main-window"]["sizemode"] == "normal"
    assert document["sidebar-box"] == {"width": "300"}


def test_a_folder_that_cannot_be_written_does_not_stop_a_launch_with_its_own_screen(on, tmp_path):
    on("macos")
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    options = {"config": dict(PIN), "user_data_dir": str(blocked / "data")}

    host_device.keep_its_screen(options, "macos")

    assert options["config"]["screen.width"] == 1920


def test_the_window_is_in_the_middle_of_the_display():
    config = {"screen.width": 2560, "screen.height": 1440}
    config.update({"window.outerWidth": 1280, "window.outerHeight": 729})

    assert host_device.window_in_the_middle(config, (1440, 900)) == {
        "sizemode": "normal",
        "width": "1280",
        "height": "729",
        "screenX": "80",
        "screenY": "85",
    }


def test_on_a_display_larger_than_its_screen_it_is_in_the_middle_of_that_screen():
    """The middle of the display would be outside the screen a page is told of."""
    config = {"screen.width": 1280, "screen.height": 720}
    config.update({"window.outerWidth": 1240, "window.outerHeight": 604})

    left = host_device.window_in_the_middle(config, (1440, 900))

    assert (left["screenX"], left["screenY"]) == ("20", "58")


def test_without_a_display_to_ask_it_is_in_the_middle_of_its_screen():
    config = {"screen.width": 1920, "screen.height": 1080}
    config.update({"window.outerWidth": 1280, "window.outerHeight": 720})

    left = host_device.window_in_the_middle(config, None)

    assert (left["screenX"], left["screenY"]) == ("320", "180")


def test_a_window_without_a_size_has_no_place_to_be_said():
    assert host_device.window_in_the_middle({"screen.width": 1920}, (1440, 900)) is None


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
    import camoucore.display

    def broken():
        raise RuntimeError("no monitors")

    monkeypatch.setattr(camoucore.display, "largest_display", broken)
    assert host_device.screen() is None
    monkeypatch.setattr(camoucore.display, "largest_display", lambda: None)
    assert host_device.screen() is None
    monkeypatch.setattr(
        camoucore.display, "largest_display", lambda: camoucore.display.DisplaySize(1440, 900)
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


# --- the card a page is shown on this computer -----------------------------------


@pytest.fixture
def browser_in_use(monkeypatch):
    from camoufox import pkgman

    monkeypatch.setattr(pkgman, "launch_path", lambda browser_path=None: "/browsers/158/camoufox")
    monkeypatch.setattr(host_device.sys, "platform", "darwin")


def test_this_computers_card_is_the_one_remembered_for_the_browser_in_use(
    tmp_path, asked, browser_in_use
):
    (tmp_path / "host-gpu.json").write_text(
        json.dumps({"cards": {"/browsers/158/camoufox|any": list(CARD)}})
    )

    assert this_computers_card(tmp_path) == CARD
    assert asked.calls == []


def test_a_card_not_read_yet_is_read_without_a_window_and_remembered(
    tmp_path, asked, browser_in_use
):
    assert this_computers_card(tmp_path) == CARD
    assert this_computers_card(tmp_path) == CARD

    assert asked.calls == [("/browsers/158/camoufox", True)]
    assert cards(tmp_path) == {"/browsers/158/camoufox|any": list(CARD)}


def test_a_computer_without_a_card_has_none(tmp_path, asked, browser_in_use):
    asked.answer = None

    assert this_computers_card(tmp_path) is None


def test_a_card_that_cannot_be_read_is_not_known(tmp_path, browser_in_use, monkeypatch):
    from camoufox import utils

    def broken(executable_path, headless, env, prefs):
        raise RuntimeError("the browser did not start")

    monkeypatch.setattr(utils, "host_gpu", broken)

    assert this_computers_card(tmp_path) is None


# --- a machine that could have this computer's card -------------------------------

APPLE = ("Apple", "Apple M1, or similar")


@pytest.fixture
def having(monkeypatch):
    """This computer, by its system and the card its pages are shown."""

    def having(card, platform="darwin"):
        asked_for = []
        monkeypatch.setattr(host_device.sys, "platform", platform)
        monkeypatch.setattr(host_device, "card", lambda folder: asked_for.append(folder) or card)
        return asked_for

    return having


@pytest.mark.parametrize(
    ("cores", "screen", "fits"),
    [
        (8, (1440, 900), True),
        (2, (1920, 1080), True),
        (12, (2560, 1440), True),
        # No Mac drawing on an Intel card has ten cores, or a notched panel.
        (10, (2560, 1440), False),
        (8, (1512, 982), False),
        (10, (1728, 1117), False),
    ],
)
def test_a_mac_with_an_intel_card_has_its_own_cores_and_screens(
    having, tmp_path, cores, screen, fits
):
    having(CARD)

    assert host_device.fits_this_computer(tmp_path, "macos", cores, *screen) is fits


@pytest.mark.parametrize(
    ("cores", "screen", "fits"),
    [
        (10, (1512, 982), True),
        (8, (1440, 900), True),
        # Apple's own processors start at eight cores.
        (2, (1920, 1080), False),
    ],
)
def test_a_mac_with_an_apple_card_has_its_own_cores(having, tmp_path, cores, screen, fits):
    having(APPLE)

    assert host_device.fits_this_computer(tmp_path, "macos", cores, *screen) is fits


@pytest.mark.parametrize("pinned_os", ["windows", "linux", None])
def test_a_machine_of_another_system_is_not_held_to_this_card(having, tmp_path, pinned_os):
    # It keeps the card of its own pin, so this computer's is not asked for.
    asked_for = having(CARD)

    assert host_device.fits_this_computer(tmp_path, pinned_os, 10, 1512, 982) is True
    assert asked_for == []


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_on_a_computer_that_is_no_mac_every_mac_fits(having, tmp_path, platform):
    asked_for = having(CARD, platform)

    assert host_device.fits_this_computer(tmp_path, "macos", 10, 1512, 982) is True
    assert asked_for == []


@pytest.mark.parametrize(
    "card",
    [
        None,
        # Drawn in software, or a card Firefox was never seen with on a Mac:
        # Camoufox then gives the page a card of its own choosing, that fits.
        ("Mesa", "llvmpipe (LLVM 15.0.7, 256 bits)"),
        ("Somebody", "A card nobody recorded"),
    ],
)
def test_without_a_card_of_its_own_to_show_every_machine_fits(having, tmp_path, card):
    having(card)

    assert host_device.fits_this_computer(tmp_path, "macos", 10, 1512, 982) is True


def test_a_machine_whose_cores_or_screen_are_not_known_fits(having, tmp_path):
    having(CARD)

    assert host_device.fits_this_computer(tmp_path, "macos", None, None, None) is True
