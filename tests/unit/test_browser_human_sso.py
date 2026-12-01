"""The sign-in path asks the human-input helpers when automation is on."""

import pytest

from camoufox_pm.core import browser_session as bs


class FakeMouse:
    async def move(self, x, y, steps=None):
        pass

    async def down(self):
        pass

    async def up(self):
        pass


class FakeKeyboard:
    async def type(self, text, delay=None):
        pass

    async def press(self, key):
        pass

    async def insert_text(self, text):
        pass


class FakeLocator:
    def __init__(self, page, kind):
        self.page = page
        self.kind = kind
        self.value = ""

    def filter(self, **kwargs):
        return self

    @property
    def first(self):
        return self

    async def is_visible(self):
        return True

    async def is_enabled(self, timeout=None):
        return True

    async def input_value(self):
        return self.value

    async def fill(self, text):
        self.value = text
        self.page.log.append(("fill", self.kind))

    async def press_sequentially(self, text):
        self.value = text
        self.page.log.append(("typed", self.kind))

    async def inner_text(self):
        return "Continue with SSO"

    async def click(self, timeout=None):
        self.page.log.append(("click", self.kind))

    async def bounding_box(self):
        return {"x": 10, "y": 10, "width": 120, "height": 30}

    async def scroll_into_view_if_needed(self, timeout=None):
        pass

    def locator(self, selector):
        return FakeLocator(self.page, "form-submit")

    async def press(self, key):
        self.page.log.append(("press", key))


class FakePage:
    def __init__(self, url):
        self.url = url
        self.log = []
        self.mouse = FakeMouse()
        self.keyboard = FakeKeyboard()

    def locator(self, selector):
        if selector == bs.EMAIL_FIELD:
            return FakeLocator(self, "email")
        if selector == bs.SSO_BUTTON:
            return FakeLocator(self, "button")
        if selector == bs.AUTHENTIK_IDENTITY:
            return FakeLocator(self, "identity")
        if selector == bs.AUTHENTIK_PASSWORD_ID:
            return FakeLocator(self, "password")
        return FakeLocator(self, "other")

    async def evaluate(self, script):
        return True


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(bs, "SSO_SETTLE", 0.0)
    monkeypatch.setattr(bs, "_POLL", 0.0)
    monkeypatch.setattr(bs, "AUTHENTIK_STEP_WAIT", 1.0)


@pytest.fixture
def human_calls(monkeypatch):
    calls = []

    async def fake_type(page, locator, text, **kwargs):
        calls.append(("type", locator.kind, text))
        locator.value = text
        return "human"

    async def fake_click(page, locator, **kwargs):
        calls.append(("click", locator.kind))
        return "human"

    monkeypatch.setattr(bs, "human_type", fake_type)
    monkeypatch.setattr(bs, "human_click", fake_click)
    return calls


async def test_sso_enters_the_address_and_presses_with_human_input(fast, human_calls, monkeypatch):
    seen = []

    async def fake_authentik(page, email, password):
        seen.append((email, password))
        return "identity entered"

    monkeypatch.setattr(bs, "_authentik_login", fake_authentik)
    page = FakePage("https://claude.ai/login")

    outcome = await bs._sign_in_with_sso(
        page, "https://claude.ai/login", "me@example.com", sso_password="secret"
    )

    assert "pressed" in outcome
    assert human_calls == [
        ("type", "email", "me@example.com"),
        ("click", "button"),
    ]
    assert ("fill", "email") not in page.log
    assert seen == [("me@example.com", "secret")]


async def test_manual_sign_in_keeps_fill_and_click(fast, human_calls):
    page = FakePage("https://claude.ai/login")

    outcome = await bs._sign_in_with_sso(page, "https://claude.ai/login", "me@example.com")

    assert "pressed" in outcome
    assert ("fill", "email") in page.log
    assert ("click", "button") in page.log
    assert human_calls == []


async def test_authentik_fills_and_clicks_without_human_input(fast, human_calls, monkeypatch):
    page = FakePage("https://auth.example.com/if/flow/")

    async def fake_wait(page, seconds):
        return "identity", FakeLocator(page, "identity")

    monkeypatch.setattr(bs, "_authentik_wait", fake_wait)

    outcome = await bs._authentik_login(page, "me@example.com", "secret")

    assert outcome == "identity entered; password entered and submitted"
    assert human_calls == []
    assert ("fill", "identity") in page.log
    assert ("fill", "password") in page.log
    assert ("click", "form-submit") in page.log


async def test_authentik_keeps_fill_after_the_identity_step(fast, human_calls, monkeypatch):
    page = FakePage("https://auth.example.com/if/flow/")

    async def fake_wait(page, seconds):
        return "identity", FakeLocator(page, "identity")

    monkeypatch.setattr(bs, "_authentik_wait", fake_wait)

    await bs._authentik_login(page, "me@example.com", "secret")

    assert ("fill", "identity") in page.log
    assert ("fill", "password") in page.log
    assert human_calls == []


class TurnstileFrame:
    def __init__(self, box):
        self.box = box

    @property
    def first(self):
        return self

    def nth(self, index):
        return self

    async def count(self):
        return 1

    async def is_visible(self):
        return True

    async def bounding_box(self):
        return dict(self.box)


class TurnstileToken:
    def __init__(self, value=""):
        self.value = value

    @property
    def first(self):
        return self

    async def count(self):
        return 1

    async def input_value(self):
        return self.value


class VisibleField(FakeLocator):
    def __init__(self, page, visible):
        super().__init__(page, "email")
        self.visible = visible

    async def is_visible(self):
        return self.visible


class FrameList:
    def __init__(self, frames):
        self.frames = frames

    async def count(self):
        return len(self.frames)

    def nth(self, index):
        return self.frames[index]


class TurnstilePage(FakePage):
    def __init__(self, visible=False):
        super().__init__("https://claude.ai/login")
        self.field = VisibleField(self, visible)
        self.frame = TurnstileFrame({"x": 100, "y": 200, "width": 300, "height": 65})
        self.token = TurnstileToken("")

    def locator(self, selector):
        if selector == bs.TURNSTILE_TOKEN:
            return self.token
        if selector == "iframe":
            return FrameList([])
        if selector == bs.TURNSTILE_HOST:
            return self.frame
        if selector == bs.EMAIL_FIELD:
            return self.field
        return super().locator(selector)


async def test_a_turnstile_is_clicked_before_the_sign_in_form(monkeypatch):
    page = TurnstilePage(visible=False)
    monkeypatch.setattr(bs, "_POLL", 0.0)
    clicked = []

    async def fake_click_at(page, x, y, **kwargs):
        clicked.append((x, y))
        page.field.visible = True
        return "human"

    monkeypatch.setattr(bs, "human_click_at", fake_click_at)
    field = page.locator(bs.EMAIL_FIELD).first

    assert await bs._wait_for_sign_in(page, field, bs.HumanInput(), 1.0) is True
    assert clicked == [(134.0, 232.5)]


async def test_no_turnstile_click_once_the_form_is_there(monkeypatch):
    page = TurnstilePage(visible=True)
    clicked = []

    async def fake_click_at(page, x, y, **kwargs):
        clicked.append((x, y))
        return "human"

    monkeypatch.setattr(bs, "human_click_at", fake_click_at)
    field = page.locator(bs.EMAIL_FIELD).first

    assert await bs._wait_for_sign_in(page, field, bs.HumanInput(), 1.0) is True
    assert clicked == []


class EmptyThing:
    @property
    def first(self):
        return self

    async def count(self):
        return 0

    async def input_value(self):
        return ""


class NoWidgetPage(FakePage):
    def locator(self, selector):
        if selector in (bs.TURNSTILE_TOKEN, "iframe", bs.TURNSTILE_HOST):
            return EmptyThing()
        return super().locator(selector)


async def test_a_challenge_page_without_a_widget_is_not_an_error():
    page = NoWidgetPage("https://claude.ai/login")
    assert await bs._turnstile_point(page) is None
