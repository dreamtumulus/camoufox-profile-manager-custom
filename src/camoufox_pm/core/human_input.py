"""Input that a page reads as a person's, for the pages the program drives.

Pages watch how a field is filled and a button is pressed: how the pointer got
there, how long it hovered, how long the button was down, and whether the text
arrived one key at a time. `fill()` and a bare `click()` answer none of that.

These helpers move the pointer in two steps, pause, press, and type character
by character. They are best-effort: a page that will not give a box, a driver
that fails halfway, or the ``off`` level falls back to the call that was used
before, so an onboarding never fails for want of manners.

Timing is drawn per call; a seed makes a run repeatable for tests. The values
are periods a person would plausibly take, not a claim of being undetectable.
"""

import asyncio
import random
from dataclasses import dataclass
from typing import Any, Literal

from loguru import logger

Level = Literal["off", "basic", "realistic"]


@dataclass(frozen=True)
class HumanInput:
    """How one run should look and how long it may take.

    ``hover_ms`` is how long the pointer rests before pressing, ``press_ms`` is
    the time between down and up, ``iki_ms`` is the gap between keys, and
    ``pause_ms`` is the longer pause taken every ``pause_every`` characters.
    """

    level: Level = "basic"
    hover_ms: tuple[int, int] = (100, 250)
    press_ms: tuple[int, int] = (50, 120)
    iki_ms: tuple[int, int] = (60, 150)
    pause_ms: tuple[int, int] = (200, 600)
    pause_every: int = 15
    timeout_s: float = 8.0
    seed: int | None = None


def human_for(level: str) -> HumanInput:
    """The timing a level asks for: `realistic` hovers and pauses longer than `basic`."""
    if level == "off":
        return HumanInput(level="off")
    if level == "realistic":
        return HumanInput(
            level="realistic",
            hover_ms=(150, 350),
            press_ms=(70, 150),
            iki_ms=(70, 180),
            pause_ms=(300, 900),
            pause_every=12,
        )
    return HumanInput(level="basic")


async def _pause(seconds: float) -> None:
    """The one place time passes, so a test can take none."""
    await asyncio.sleep(seconds)


def _milliseconds(seconds: float) -> int:
    return max(1, int(seconds * 1000))


def _point(box: dict[str, float], rng: random.Random) -> tuple[float, float]:
    width, height = float(box["width"]), float(box["height"])
    x = float(box["x"]) + width * rng.uniform(0.35, 0.65)
    y = float(box["y"]) + height * rng.uniform(0.35, 0.65)
    return x, y


def _approach(x: float, y: float, rng: random.Random) -> tuple[float, float]:
    """A point short of the target, as a person's pointer passes through."""
    return max(0.0, x - rng.uniform(30, 60)), max(0.0, y - rng.uniform(20, 40))


async def human_click(page: Any, locator: Any, *, human: HumanInput | None = None) -> str:
    """Press `locator` the way a person would; ``"human"`` or ``"fallback"``.

    The pointer passes a nearby point, rests over the element, presses down,
    holds, and lifts. Once the button is down a failure is not turned into a
    second click: that would press twice.
    """
    human = human or HumanInput()
    timeout = _milliseconds(human.timeout_s)
    if human.level == "off":
        await locator.click(timeout=timeout)
        return "fallback"

    rng = random.Random(human.seed)
    try:
        await locator.scroll_into_view_if_needed(timeout=timeout)
        box = await locator.bounding_box()
    except Exception:  # noqa: BLE001 - a page that will not say falls back below
        box = None
    if not box or float(box.get("width") or 0) < 2 or float(box.get("height") or 0) < 2:
        await locator.click(timeout=timeout)
        return "fallback"

    x, y = _point(box, rng)
    approach_x, approach_y = _approach(x, y, rng)
    pressed = False
    try:
        await page.mouse.move(approach_x, approach_y)
        await _pause(rng.uniform(*human.hover_ms) / 1000)
        await page.mouse.move(x, y)
        await _pause(rng.uniform(*human.hover_ms) / 1000)
        await page.mouse.down()
        pressed = True
        await _pause(rng.uniform(*human.press_ms) / 1000)
        await page.mouse.up()
        await _pause(rng.uniform(0.05, 0.1))
        return "human"
    except Exception as exc:  # noqa: BLE001 - the page or the driver may go away
        if pressed:
            try:
                await page.mouse.up()
            except Exception:  # noqa: BLE001 - it was already lifted or gone
                pass
            return "human"
        logger.info(f"Human click fell back: {type(exc).__name__}")
        await locator.click(timeout=timeout)
        return "fallback"


async def human_click_at(page: Any, x: float, y: float, *, human: HumanInput | None = None) -> str:
    """Press a point the way a person would; for controls inside another frame.

    A Turnstile checkbox sits in a cross-origin frame: its page cannot be
    reached, but the pointer can be moved to where it is drawn.
    """
    human = human or HumanInput()
    if human.level == "off":
        return "fallback"
    rng = random.Random(human.seed)
    approach_x, approach_y = _approach(x, y, rng)
    try:
        await page.mouse.move(approach_x, approach_y)
        await _pause(rng.uniform(*human.hover_ms) / 1000)
        await page.mouse.move(x, y)
        await _pause(rng.uniform(*human.hover_ms) / 1000)
        await page.mouse.down()
        await _pause(rng.uniform(*human.press_ms) / 1000)
        await page.mouse.up()
        await _pause(rng.uniform(0.05, 0.1))
        return "human"
    except Exception as exc:  # noqa: BLE001 - the caller decides what to do next
        logger.info(f"Human point click failed: {type(exc).__name__}")
        return "fallback"


async def human_type(
    page: Any,
    locator: Any,
    text: str,
    *,
    human: HumanInput | None = None,
    clear: bool = True,
) -> str:
    """Focus `locator` with a click and type `text` one key at a time.

    ``"human"`` or ``"fallback"``. The field is cleared with the keyboard, not
    by a value assignment, so the page sees the same keys a person would send.
    """
    human = human or HumanInput()
    if human.level == "off":
        await locator.fill(text)
        return "fallback"

    rng = random.Random(human.seed)
    try:
        focused = await page.evaluate("() => document.hasFocus()")
    except Exception:  # noqa: BLE001 - a page that will not say is not asked again
        focused = True
    if focused is False:
        logger.info("The page does not have focus; typing anyway")

    try:
        await human_click(page, locator, human=human)
        if clear:
            await page.keyboard.press("ControlOrMeta+a")
            await _pause(0.03)
            await page.keyboard.press("Backspace")
            await _pause(0.05)
        for index, char in enumerate(text):
            # The element is focused for every key: a page that redraws its
            # field after the first keystroke would otherwise take the rest.
            await locator.press_sequentially(char)
            await _pause(rng.uniform(*human.iki_ms) / 1000)
            if human.pause_every > 0 and index and index % human.pause_every == 0:
                await _pause(rng.uniform(*human.pause_ms) / 1000)
        landed = None
        try:
            landed = await locator.input_value()
        except Exception:  # noqa: BLE001 - a field that will not say keeps what was typed
            landed = None
        if landed is not None and landed != text:
            # It looked typed but the page did not take it: the value matters
            # more than the way it arrived.
            await locator.fill(text)
            return "fallback"
        return "human"
    except Exception as exc:  # noqa: BLE001 - a driver that fails is worked around
        logger.info(f"Human typing fell back: {type(exc).__name__}")
        await locator.fill(text)
        return "fallback"
