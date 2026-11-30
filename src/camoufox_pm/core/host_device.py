"""What a browser takes from the computer it runs on, whichever profile it runs for.

A profile's fingerprint is pinned at its first launch and replayed on every
later one, so that the profile is the same machine each time. Three things are
left out of that and follow the computer the application is being used on:

* the screen, which a page then sees as this computer's own, at its scaling;
* the window, which opens maximized, with a centred window to go back to;
* the graphics card, when the profile is of this computer's operating system.
  One of another system cannot claim this computer's card, and keeps its own.

Everything else of the pin is used as before: the browser's name and version,
the processor, the fonts, and what canvas and audio draw with.

The pin itself is not changed. It still holds the screen, the window and the
card it was made with; they are only not handed to the browser.
"""

import json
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
_GPU = ("webGl:", "webGl2:", "webGl.", "webGl2.")
# Session state, never pinned, and nothing to do with the size of anything.
_KEPT = frozenset({"window.history.length"})
_HOST_OS = {"darwin": "macos", "win32": "windows", "linux": "linux"}


def host_os() -> str | None:
    """This computer's operating system, as a profile's settings name one."""
    return _HOST_OS.get(sys.platform)


def screen() -> tuple[int, int] | None:
    """This computer's largest display, in the units Firefox lays windows out in."""
    try:
        from camoufox.display import largest_display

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


def write_window(data: Path, screen: tuple[int, int] | None) -> None:
    """Say in a data folder how its window was left, before the browser reads it.

    Firefox reads this before it draws a window, so the window is maximized
    from its first frame; an extension could only maximize it some seconds
    later. Whatever else the browser recorded there is kept. A record that
    cannot be read is replaced: it is the browser's own notes on its layout,
    and it writes them afresh.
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
    document[_MAIN_WINDOW[1]] = window_left(screen)
    data.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(record), encoding="utf-8")


# --- a profile's pin -----------------------------------------------------------


def without_host_values(config: dict[str, Any], pinned_os: str | None) -> dict[str, Any]:
    """A pinned configuration without what this computer decides.

    The screen and the window always; the graphics card when the pin is of
    this computer's operating system.
    """
    left_out = _SCREEN + (_GPU if pinned_os is not None and pinned_os == host_os() else ())
    return {
        key: value for key, value in config.items() if key in _KEPT or not key.startswith(left_out)
    }


def leave_to_this_computer(
    options: dict[str, Any], pinned_os: str | None, keep_window: bool = False
) -> None:
    """Have a profile's browser, about to be started with a window, follow this computer.

    `options` are the launch options with the pin already in `config`. With
    `keep_window` the caller asked for a window of a size of its own, which is
    left as asked; the screen and the card follow this computer all the same.
    """
    options["config"] = without_host_values(options.get("config") or {}, pinned_os)
    # Nothing is drawn afresh in place of what was left out: an empty preset
    # leaves the screen and the window to the browser and the window manager.
    options.setdefault("fingerprint_preset", {"screen": {}})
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
