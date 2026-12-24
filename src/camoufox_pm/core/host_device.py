"""What a browser takes from the computer it runs on, whichever profile it runs for.

A profile's fingerprint is pinned at its first launch and replayed on every
later one, so that the profile is the same machine each time. Three things are
left out of that and follow the computer the application is being used on:

* the screen, which a page then sees as this computer's own, at its scaling;
* the window, which opens maximized, with a centred window to go back to;
* the graphics card, when the profile is of this computer's operating system.
  One of another system cannot claim this computer's card, and keeps its own.
  A modern real-device sample also keeps its recorded card and WebGL parameters.

Everything else of the pin is used as before: the browser's name and version,
the processor, the fonts, and what canvas and audio draw with.

The pin itself is not changed. It still holds the screen, the window and the
card it was made with; they are only not handed to the browser.

An account of the account library is the exception: it is told apart from
another by its screen, so its browser shows the screen of its own machine, in
a window that fits both that screen and this computer's display and opens in
the middle. Its card follows this computer like any other. See
`keep_its_screen`.

So the card a page is shown and the cores and the screen it is shown come from
two places, and together they can be a machine that was never made: ten cores
beside the card of an Intel Mac. A machine drawn for a new account is therefore
asked first whether it could have this computer's card: `fits_this_computer`.
"""

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

from loguru import logger

#: Firefox's own record of how its windows were left, in a data folder.
WINDOW_FILE = "xulstore.json"
_MAIN_WINDOW = ("chrome://browser/content/browser.xhtml", "main-window")
#: The window to go back to from maximized: this large at most, with at least
#: this much of the screen left around it.
NORMAL_SIZE, NORMAL_MARGIN = (1280, 729), (160, 171)
#: The graphics cards read on this computer, in the application's data folder.
GPU_FILE = "host-gpu.json"

_SCREEN = ("screen.", "window.")
_GPU = ("webGl:", "webGl2:", "webGl.", "webGl2.", "cpu:")
# Session state, never pinned, and nothing to do with the size of anything.
_KEPT = frozenset({"window.history.length"})
_HOST_OS = {"darwin": "macos", "win32": "windows", "linux": "linux"}
_TARGET_OS = {"windows": "win", "macos": "mac", "linux": "lin"}
_PLATFORM_FOR_OS = {"windows": "Win32", "macos": "MacIntel", "linux": "Linux x86_64"}
_PIN_SALT_KEYS = (
    "navigator.userAgent",
    "navigator.platform",
    "navigator.hardwareConcurrency",
    "screen.width",
    "screen.height",
    "webGl:vendor",
    "webGl:renderer",
    "canvas:seed",
)


def has_supported_hardware_gpu(config: dict[str, Any] | None, pinned_os: str | None) -> bool:
    """Whether `config` names a recorded hardware GPU that Camoucat can replay directly.

    Windows and Linux have multiple sanitized hardware GPU buckets in fpgen, so
    keeping each profile's recorded GPU prevents every profile on one host from
    collapsing onto the host's single GPU. macOS machines stay governed by
    `fits_this_computer` (nearly all modern Macs share the Apple Silicon bucket).
    """
    if not config or pinned_os not in ("windows", "linux"):
        return False
    vendor = config.get("webGl:vendor")
    renderer = config.get("webGl:renderer")
    target = _TARGET_OS.get(pinned_os)
    if (
        not isinstance(vendor, str)
        or not vendor
        or not isinstance(renderer, str)
        or not renderer
        or not target
    ):
        return False
    try:
        import camoufox.coherence as coherence  # type: ignore[import-untyped]
        from camoufox.fingerprints import is_software_renderer
        from camoufox.webgl import firefox_gpus

        return (
            not is_software_renderer(renderer)
            and renderer != "Mozilla"
            and coherence.gpu_fits_os(renderer, target)
            and (vendor, renderer) in firefox_gpus(target)
        )
    except Exception:  # noqa: BLE001 - fall back cleanly if camoufox internals are absent
        return False


def replay_preset(
    config: dict[str, Any] | None = None, pinned_os: str | None = None
) -> dict[str, Any]:
    """Build a minimal replay preset that suppresses fresh fpgen screen draws
    while giving each pinned profile its own deterministic identity salt and OS.

    Passing a bare ``{"screen": {}}`` caused Camoucat to hash the same empty dict
    for every profile (`_identity_salt`) and made `from_preset` default an empty
    platform to macOS when filling missing fields.
    """
    cfg = config or {}
    preset: dict[str, Any] = {"screen": {}}
    platform = cfg.get("navigator.platform") or _PLATFORM_FOR_OS.get(pinned_os or "", "")
    if isinstance(platform, str) and platform:
        preset["navigator"] = {"platform": platform}
    pin_identity = {key: cfg[key] for key in _PIN_SALT_KEYS if key in cfg}
    if pin_identity:
        preset["_pin"] = pin_identity
    return preset


def host_os() -> str | None:
    """This computer's operating system, as a profile's settings name one."""
    return _HOST_OS.get(sys.platform)


def screen() -> tuple[int, int] | None:
    """This computer's largest display, in the units Firefox lays windows out in."""
    try:
        from camoucore.display import largest_display

        display = largest_display()
    except Exception:  # noqa: BLE001 - no display to ask is not a reason to fail a launch
        return None
    return None if display is None else (int(display.width), int(display.height))


# --- the window ----------------------------------------------------------------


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


def write_window(
    data: Path, screen: tuple[int, int] | None, left: dict[str, str] | None = None
) -> None:
    """Say in a data folder how its window was left, before the browser reads it.

    Firefox reads this before it draws a window, so the window is maximized
    from its first frame; an extension could only maximize it some seconds
    later. Whatever else the browser recorded there is kept. A record that
    cannot be read is replaced: it is the browser's own notes on its layout,
    and it writes them afresh.

    With `left` that is what is said instead of maximized on `screen`.
    """
    file = data / WINDOW_FILE
    try:
        record = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    if not isinstance(record, dict):
        record = {}
    document = record.get(_MAIN_WINDOW[0])
    if not isinstance(document, dict):
        document = record[_MAIN_WINDOW[0]] = {}
    document[_MAIN_WINDOW[1]] = window_left(screen) if left is None else left
    data.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(record), encoding="utf-8")


# --- a profile's pin -----------------------------------------------------------


def without_host_values(
    config: dict[str, Any], pinned_os: str | None, own_screen: bool = False, keep_gpu: bool = False
) -> dict[str, Any]:
    """A pinned configuration without what this computer decides.

    The screen and the window, unless the machine keeps its `own_screen`; the
    graphics card when the pin is of this computer's operating system.
    """
    left_out = (() if own_screen else _SCREEN) + (
        _GPU if not keep_gpu and pinned_os is not None and pinned_os == host_os() else ()
    )
    return {
        key: value for key, value in config.items() if key in _KEPT or not key.startswith(left_out)
    }


def leave_to_this_computer(
    options: dict[str, Any],
    pinned_os: str | None,
    keep_window: bool = False,
    keep_gpu: bool = False,
) -> None:
    """Have a profile's browser, about to be started with a window, follow this computer.

    `options` are the launch options with the pin already in `config`. With
    `keep_window` the caller asked for a window of a size of its own, which is
    left as asked; the screen follows this computer all the same. `keep_gpu`
    retains a modern sample's own recorded card and WebGL parameters.
    """
    options["config"] = without_host_values(
        options.get("config") or {}, pinned_os, keep_gpu=keep_gpu
    )
    # Nothing is drawn afresh in place of what was left out: a minimal replay
    # preset leaves the screen and the window to the browser and the window
    # manager while keeping a per-profile identity salt.
    options.setdefault("fingerprint_preset", replay_preset(options["config"], pinned_os))
    if keep_window:
        return
    options.pop("window", None)
    # Pages are laid out in the window as it is, not in a fixed box inside it.
    options["no_viewport"] = True
    data = options.get("user_data_dir")
    if data:
        try:
            write_window(Path(data), screen())
        except OSError as exc:
            # The browser still starts; its window is then as it last left it.
            logger.warning(f"The window's layout could not be written: {type(exc).__name__}")


# --- a machine that keeps its own screen ---------------------------------------


#: What is left free of its own screen around the window of a machine that keeps
#: that screen, so that the window is inside it wherever the system puts it.
OWN_SCREEN_MARGIN = (40, 40)
_CORNER = ("window.screenX", "window.screenY")


def _size(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def fitted_window(config: dict[str, Any], display: tuple[int, int] | None) -> dict[str, Any]:
    """A configuration whose window fits its own screen and this computer's display.

    The screen is left as the machine has it; a page is told of that one. The
    window is the machine's own where it fits. Along a side where it does not,
    or where the machine has none, it is as large as fits both what the screen
    says is free, less a margin, and the display, less what is left around a
    normal window there: a window larger than the screen a page is told of
    gives the machine away, and one that fills the display is moved by the
    system until part of it is off the display.

    Its corner is never said. A page learns where the window really is from
    the pointer, and a corner that says otherwise contradicts it.
    """
    fitted = {key: value for key, value in config.items() if key not in _CORNER}
    dpr = config.get("window.devicePixelRatio")
    linux_scale = (
        float(dpr)
        if sys.platform.startswith("linux")
        and isinstance(dpr, int | float)
        and not isinstance(dpr, bool)
        and float(dpr) > 1.0
        else 1.0
    )
    for index, (axis, side) in enumerate((("Width", "width"), ("Height", "height"))):
        free = _size(config.get(f"screen.avail{axis}")) or _size(config.get(f"screen.{side}"))
        raw_have = _size(display[index]) if display is not None else None
        have = (
            int(raw_have / linux_scale) if raw_have is not None and linux_scale > 1.0 else raw_have
        )
        bounds = [
            max(most - margin, most // 2)
            for most, margin in ((free, OWN_SCREEN_MARGIN[index]), (have, NORMAL_MARGIN[index]))
            if most is not None
        ]
        if not bounds:
            continue
        asked = _size(config.get(f"window.outer{axis}"))
        if asked is None or asked > min(bounds):
            fitted[f"window.outer{axis}"] = min(bounds)
            # Let Firefox measure the live content viewport after resizing outer bounds.
            fitted.pop(f"window.inner{axis}", None)
    return fitted


def window_in_the_middle(
    config: dict[str, Any], display: tuple[int, int] | None
) -> dict[str, str] | None:
    """How a fitted window is said to have been left: not maximized, in the middle.

    In the middle of what this computer's display and the machine's own screen
    both have room for. On a display larger than that screen, the middle of the
    display would put the window outside the screen a page is told of. None
    when the configuration names no size for the window.
    """
    width = _size(config.get("window.outerWidth"))
    height = _size(config.get("window.outerHeight"))
    if width is None or height is None:
        return None
    left = {"sizemode": "normal", "width": str(width), "height": str(height)}
    sides = (("screenX", "width", width), ("screenY", "height", height))
    for index, (corner, side, size) in enumerate(sides):
        own = _size(config.get(f"screen.{side}"))
        have = _size(display[index]) if display is not None else None
        rooms = [room for room in (own, have) if room is not None]
        if rooms:
            left[corner] = str(max(0, (min(rooms) - size) // 2))
    return left


def keep_its_screen(options: dict[str, Any], pinned_os: str | None, keep_gpu: bool = False) -> None:
    """Have a browser, about to be started with a window, show the screen of its own machine.

    `options` are the launch options with the pin already in `config`. Two
    machines that differ in nothing a page can read but the screen are told
    apart by it, which following this computer's screen would undo. The card
    follows this computer as in `leave_to_this_computer` unless `keep_gpu` is
    set; the window is not maximized: it is fitted by `fitted_window` and opens
    in the middle.
    """
    display = screen()
    config = without_host_values(
        options.get("config") or {}, pinned_os, own_screen=True, keep_gpu=keep_gpu
    )
    options["config"] = fitted_window(config, display)
    # Nothing is drawn afresh in place of any card that was left out, while
    # preserving a per-profile identity salt.
    options.setdefault("fingerprint_preset", replay_preset(options["config"], pinned_os))
    # The size is the configuration's, and pages are laid out in the window as it is.
    options.pop("window", None)
    options["no_viewport"] = True
    # Where the window is can only be said in the data folder, in the record
    # Firefox keeps of how its windows were left: a corner in the configuration
    # is told to pages and moves nothing. A folder that was last left maximized
    # says so no longer.
    data = options.get("user_data_dir")
    left = window_in_the_middle(options["config"], display)
    if data and left is not None:
        try:
            write_window(Path(data), display, left)
        except OSError as exc:
            # The browser still starts; its window is then where it last left it.
            logger.warning(f"The window's place could not be written: {type(exc).__name__}")


# --- this computer's graphics card ---------------------------------------------

_folder: Path | None = None
_asking = threading.Lock()


def _card_key(executable_path: Any, headless: bool) -> str:
    # On macOS the same card is found with a window and without one. Elsewhere
    # a browser without a window may draw on another device, so each is kept.
    mode = "any" if sys.platform == "darwin" else ("headless" if headless else "window")
    return f"{executable_path}|{mode}"


def _remembered(file: Path, key: str) -> tuple[str, str] | None:
    try:
        vendor, renderer = json.loads(file.read_text(encoding="utf-8"))["cards"][key]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(vendor, str) or not isinstance(renderer, str):
        return None
    return vendor, renderer


def _remember(file: Path, key: str, card: Any) -> None:
    try:
        kept = json.loads(file.read_text(encoding="utf-8"))["cards"]
        if not isinstance(kept, dict):
            kept = {}
    except (OSError, ValueError, KeyError, TypeError):
        kept = {}
    kept[key] = list(card)
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"cards": kept}), encoding="utf-8")
    except OSError as exc:
        logger.warning(f"The graphics card could not be remembered: {type(exc).__name__}")


def remember_gpu(folder: Path) -> None:
    """Have Camoufox's question about this computer's graphics card answered from `folder`.

    With no card named, Camoufox reads this computer's own before a launch by
    starting the whole browser once, window and all, and closing it again; and
    it remembers the answer only until the process ends. From here on the
    answer is kept in `folder` for the browser build it was read from, so the
    question costs a launch once per build, and on macOS that one launch shows
    no window.

    Camoufox looks its `host_gpu` function up by name each time it asks, so it
    is replaced once, for the life of the process; calling this again only
    says which folder to use. A Camoufox without that function is left to ask
    in its own way.
    """
    global _folder
    _folder = Path(folder)
    try:
        from camoufox import utils
    except ImportError:
        return
    ask = getattr(utils, "host_gpu", None)
    if ask is None or getattr(ask, "remembering", False):
        return

    def host_gpu(executable_path: Any, headless: bool, env: Any, prefs: Any) -> Any:
        # One at a time: two launches started together read the card once.
        with _asking:
            file = (_folder or Path(folder)) / GPU_FILE
            key = _card_key(executable_path, headless)
            found = _remembered(file, key)
            if found is None:
                windowless = True if sys.platform == "darwin" else headless
                found = ask(executable_path, windowless, env, prefs)
                if found:
                    _remember(file, key, found)
            return found

    host_gpu.remembering = True  # type: ignore[attr-defined]
    host_gpu.asks = ask  # type: ignore[attr-defined]
    utils.host_gpu = host_gpu


def card(folder: Path) -> tuple[str, str] | None:
    """The graphics card a page is shown on this computer: its vendor and its name.

    Asked the way Camoufox asks on its way to a launch, about the browser a
    launch starts, so a card read before is told from `folder`, and one not
    read yet is read now and kept there. None for a computer without one, and
    when it cannot be read.
    """
    remember_gpu(folder)
    try:
        from camoufox import pkgman, utils

        found = utils.host_gpu(pkgman.launch_path(), False, dict(os.environ), {})
    except Exception as exc:  # noqa: BLE001 - a card that is not known holds nothing up
        logger.warning(f"This computer's graphics card could not be read: {type(exc).__name__}")
        return None
    if (
        not isinstance(found, tuple | list)
        or len(found) != 2
        or not all(isinstance(part, str) for part in found)
    ):
        return None
    return found[0], found[1]


#: Camoufox's rules about which cores and screens a Mac with a given card has.
_HARDWARE_RULES = frozenset({"intel-mac-hardware", "apple-silicon-cores"})


def fits_this_computer(
    folder: Path, pinned_os: str | None, cores: Any, width: Any, height: Any
) -> bool:
    """Whether a machine with these cores and this screen could have this computer's card.

    A machine of this computer's system is shown this computer's card, whatever
    card it was drawn with. Camoufox knows which Macs were made: one drawing on
    an Intel card has 2, 4, 6, 8, 12 or 16 cores and no notched panel, one with
    Apple's own card has eight cores or more. It reports a machine that breaks
    this and repairs nothing, leaving whoever drew the machine to draw another.

    Only Macs are known that well, so everything else fits: a machine of
    another system, which keeps the card of its own pin; any machine on a
    computer that is no Mac; and one on a computer whose card is not known, is
    drawn in software, or was never seen with Firefox, since Camoufox then
    gives the page a card of its own choosing.
    """
    if pinned_os != "macos" or host_os() != "macos":
        return True
    found = card(folder)
    if found is None:
        return True
    try:
        from camoufox import coherence
        from camoufox.host_rendering import renders_on_hardware
        from camoufox.webgl import firefox_gpus

        if not renders_on_hardware(found) or found not in firefox_gpus("mac"):
            return True
        broken = coherence.validate(
            {
                "webGl:vendor": found[0],
                "webGl:renderer": found[1],
                "navigator.hardwareConcurrency": cores,
                "screen.width": width,
                "screen.height": height,
            },
            "mac",
        )
    except Exception as exc:  # noqa: BLE001 - a Camoufox without these rules holds nothing up
        logger.warning(
            f"Whether a machine fits this computer was not checked: {type(exc).__name__}"
        )
        return True
    return not any(violation.rule in _HARDWARE_RULES for violation in broken)
