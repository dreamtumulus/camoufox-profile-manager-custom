"""Authorize and Copy code are pressed with human-like input when automation is on."""

from types import SimpleNamespace

import pytest

from camoufox_pm.core.rpa_onboarding import watch


class FakeButton:
    def __init__(self):
        self.clicks = 0

    @property
    def first(self):
        return self

    async def is_visible(self):
        return True

    async def is_enabled(self):
        return True

    async def click(self, timeout=None):
        self.clicks += 1


class FakeLocator:
    def __init__(self, button):
        self._button = button

    @property
    def first(self):
        return self._button


class FakePage:
    def __init__(self, button, url="", code=""):
        self.button = button
        self.url = url
        self.code = code

    async def evaluate(self, *args, **kwargs):
        return self.code

    def get_by_role(self, *args, **kwargs):
        return self.button

    def locator(self, *args, **kwargs):
        return FakeLocator(self.button)


def make(watching, tab):
    manager = SimpleNamespace(storage=object())
    onboarding = watch.Onboarding(manager)
    onboarding.watches[watching.profile_id] = watching
    return onboarding


def a_watch(code="onedayapi", url="", code_text="", state=None):
    watching = SimpleNamespace(profile_id="p1", links={})
    tab = SimpleNamespace(
        page=FakePage(FakeButton(), url=url, code=code_text),
        target=SimpleNamespace(code=code),
        settled=False,
        state=state,
    )
    watching.links[code] = tab
    return watching, tab


@pytest.fixture
def automated(monkeypatch):
    monkeypatch.setattr(watch, "automation_enabled", lambda storage: True)
    monkeypatch.setattr(watch, "human_level", lambda storage: "basic")
    calls = []

    async def fake_click(page, button, **kwargs):
        calls.append(button)
        return "human"

    monkeypatch.setattr(watch, "human_click", fake_click)
    return calls


@pytest.fixture
def manual(monkeypatch):
    monkeypatch.setattr(watch, "automation_enabled", lambda storage: False)
    calls = []

    async def fake_click(page, button, **kwargs):
        calls.append(button)
        return "human"

    monkeypatch.setattr(watch, "human_click", fake_click)
    return calls


async def test_authorize_is_pressed_with_human_input(automated):
    watching, tab = a_watch(url="https://claude.ai/oauth/authorize?state=St4te")
    onboarding = make(watching, tab)

    await onboarding._auto_authorize(watching, tab)

    assert automated == [tab.page.button]
    assert tab.page.button.clicks == 0


async def test_copy_code_is_pressed_with_human_input(automated):
    watching, tab = a_watch(
        url="https://platform.claude.com/oauth/code/callback",
        code_text="c0de#St4te",
        state="St4te",
    )
    onboarding = make(watching, tab)

    await onboarding._auto_copy(watching, tab)

    assert automated == [tab.page.button]
    assert tab.page.button.clicks == 0


async def test_authorize_is_left_alone_when_automation_is_off(manual):
    watching, tab = a_watch(url="https://claude.ai/oauth/authorize?state=St4te")
    onboarding = make(watching, tab)

    await onboarding._auto_authorize(watching, tab)

    assert manual == []
    assert tab.page.button.clicks == 0


async def test_copy_code_is_left_alone_when_automation_is_off(manual):
    watching, tab = a_watch(
        url="https://platform.claude.com/oauth/code/callback",
        code_text="c0de#St4te",
        state="St4te",
    )
    onboarding = make(watching, tab)

    await onboarding._auto_copy(watching, tab)

    assert manual == []
    assert tab.page.button.clicks == 0
