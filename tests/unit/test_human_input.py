"""Tests for the human-like input primitives (no browser launched)."""

import pytest

from camoufox_pm.core import human_input as hu


class FakeMouse:
    def __init__(self):
        self.calls: list[tuple] = []

    async def move(self, x, y, steps=None):
        self.calls.append(("move", x, y))

    async def down(self):
        self.calls.append(("down",))

    async def up(self):
        self.calls.append(("up",))


class FakeKeyboard:
    def __init__(self):
        self.calls: list[tuple] = []

    async def type(self, text, delay=None):
        self.calls.append(("type", text))

    async def press(self, key):
        self.calls.append(("press", key))

    @property
    def typed(self) -> str:
        return "".join(text for kind, text in self.calls if kind == "type")


class FakePage:
    def __init__(self):
        self.mouse = FakeMouse()
        self.keyboard = FakeKeyboard()
        self.focus = True

    async def evaluate(self, script):
        return self.focus


_DEFAULT_BOX = {"x": 100, "y": 100, "width": 200, "height": 40}


class FakeLocator:
    def __init__(self, box=_DEFAULT_BOX):
        self.box = box
        self.clicks = 0
        self.fills: list[str] = []
        self.typed: list[str] = []
        self.value = ""
        self.scrolled = 0
        self.raise_on_move = False
        self.raise_on_box = False
        self.raise_on_type = False

    async def scroll_into_view_if_needed(self, timeout=None):
        self.scrolled += 1

    async def bounding_box(self):
        if self.raise_on_box:
            raise RuntimeError("gone")
        return None if self.box is None else dict(self.box)

    async def click(self, timeout=None):
        self.clicks += 1

    async def press_sequentially(self, text, delay=None):
        if self.raise_on_type:
            raise RuntimeError("no type")
        self.typed.append(text)
        self.value += text

    async def input_value(self):
        return self.value

    async def fill(self, text):
        self.fills.append(text)
        self.value = text


@pytest.fixture
def pauses(monkeypatch):
    recorded: list[float] = []

    async def fake_pause(seconds):
        recorded.append(seconds)

    monkeypatch.setattr(hu, "_pause", fake_pause)
    return recorded


async def test_human_click_moves_then_presses(pauses):
    page, locator = FakePage(), FakeLocator()
    result = await hu.human_click(page, locator, human=hu.HumanInput(seed=3))

    assert result == "human"
    assert locator.clicks == 0
    kinds = [call[0] for call in page.mouse.calls]
    assert kinds == ["move", "move", "down", "up"]
    assert pauses and all(0.04 <= value <= 0.3 for value in pauses)


async def test_human_click_falls_back_without_box(pauses):
    page, locator = FakePage(), FakeLocator(box=None)
    result = await hu.human_click(page, locator, human=hu.HumanInput(seed=3))

    assert result == "fallback"
    assert locator.clicks == 1
    assert page.mouse.calls == []


async def test_human_click_falls_back_when_box_raises(pauses):
    page, locator = FakePage(), FakeLocator()
    locator.raise_on_box = True

    assert await hu.human_click(page, locator, human=hu.HumanInput(seed=3)) == "fallback"
    assert locator.clicks == 1


async def test_level_off_uses_native_click(pauses):
    page, locator = FakePage(), FakeLocator()
    result = await hu.human_click(page, locator, human=hu.HumanInput(level="off"))

    assert result == "fallback"
    assert locator.clicks == 1
    assert page.mouse.calls == []


async def test_human_click_never_clicks_twice_after_press(pauses):
    """A failure after the button went down must not fall back to a second click."""
    page, locator = FakePage(), FakeLocator()

    async def broken_up():
        raise RuntimeError("driver gone")

    page.mouse.up = broken_up

    assert await hu.human_click(page, locator, human=hu.HumanInput(seed=3)) == "human"
    assert locator.clicks == 0


async def test_human_type_types_char_by_char(pauses):
    page, locator = FakePage(), FakeLocator()
    result = await hu.human_type(page, locator, "ab@c", human=hu.HumanInput(seed=5))

    assert result == "human"
    assert locator.fills == []
    assert locator.typed == ["a", "b", "@", "c"]
    assert locator.value == "ab@c"
    assert any(call[0] == "down" for call in page.mouse.calls)


async def test_human_type_clears_with_keyboard(pauses):
    page, locator = FakePage(), FakeLocator()
    await hu.human_type(page, locator, "x", human=hu.HumanInput(seed=1))

    pressed = [value for kind, value in page.keyboard.calls if kind == "press"]
    assert pressed[:2] == ["ControlOrMeta+a", "Backspace"]


async def test_human_type_falls_back_on_error(pauses):
    page, locator = FakePage(), FakeLocator()
    locator.raise_on_type = True

    assert (
        await hu.human_type(page, locator, "me@example.com", human=hu.HumanInput(seed=1))
        == "fallback"
    )
    assert locator.fills == ["me@example.com"]


async def test_level_off_types_with_fill(pauses):
    page, locator = FakePage(), FakeLocator()
    assert (
        await hu.human_type(page, locator, "a@b.c", human=hu.HumanInput(level="off")) == "fallback"
    )
    assert locator.fills == ["a@b.c"]
    assert page.keyboard.calls == []


async def test_a_field_that_did_not_take_the_keys_is_filled(pauses):
    page, locator = FakePage(), FakeLocator()

    async def only_first(text, delay=None):
        locator.typed.append(text)
        if len(locator.typed) == 1:
            locator.value += text

    locator.press_sequentially = only_first

    assert (
        await hu.human_type(page, locator, "me@example.com", human=hu.HumanInput(seed=1))
        == "fallback"
    )
    assert locator.fills == ["me@example.com"]


def test_the_realistic_level_hovers_and_pauses_longer_than_basic():
    basic = hu.human_for("basic")
    realistic = hu.human_for("realistic")

    assert realistic.level == "realistic"
    assert realistic.hover_ms[1] > basic.hover_ms[1]
    assert realistic.pause_ms[1] > basic.pause_ms[1]
    assert hu.human_for("off").level == "off"
