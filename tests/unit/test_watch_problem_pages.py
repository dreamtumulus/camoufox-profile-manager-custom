"""Pages that end an onboarding instead of offering Authorize are recorded at once."""

from types import SimpleNamespace

import pytest

from camoufox_pm.core.database import StorageManager
from camoufox_pm.core.rpa_onboarding import watch
from camoufox_pm.core.rpa_onboarding.store import RpaStore


class FakeButton:
    async def is_visible(self):
        return False

    async def is_enabled(self):
        return False


class FakePage:
    def __init__(self, text):
        self.text = text
        self.closed = False
        self.url = "https://claude.ai/oauth/authorize?code=true"

    async def evaluate(self, script):
        return self.text

    def get_by_role(self, *args, **kwargs):
        return FakeButton()

    async def close(self):
        self.closed = True


class FakeManager:
    def __init__(self, storage):
        self.storage = storage
        self.browser_sessions = SimpleNamespace(close_and_release=self._release)

    async def _release(self, profile_id):
        pass


@pytest.fixture
async def manager(tmp_path, monkeypatch):
    storage = StorageManager(str(tmp_path / "watch.db"))
    await storage.initialize()
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    yield FakeManager(storage)
    await storage.close()


def arrange(manager, page, code="onedayapi"):
    target = watch.Target(code, "OneDay", "1", None, {})
    tab = watch.LinkTab(page, target, 1, "ODAY-1", None)
    progress = watch.Progress()
    watching = SimpleNamespace(
        profile_id="p1",
        name="Row one",
        email="user@example.com",
        links={code: tab},
        progress={code: progress},
    )
    onboarding = watch.Onboarding(manager)
    onboarding.watches["p1"] = watching

    async def settled(*args, **kwargs):
        return None

    onboarding._close_if_done = settled
    return onboarding, watching, tab, progress


async def test_a_no_seat_page_fails_the_link_and_names_the_reason(manager):
    page = FakePage("You don’t have a seat on Xuyan. Ask your admin for one, then sign in again.")
    onboarding, watching, tab, progress = arrange(manager, page)

    await onboarding._auto_authorize(watching, tab)

    assert tab.settled is True
    assert page.closed is True
    assert watching.links == {}
    assert (progress.state, progress.reason) == ("failed", "rpa_no_seat")
    results = RpaStore(manager.storage).latest_results([("p1", "user@example.com")])
    assert results["p1"]["onedayapi"] == "failed"


async def test_an_unavailable_claude_code_page_fails_the_link(manager):
    page = FakePage("Unable to access Claude Code. There was an issue accessing Claude Code.")
    onboarding, watching, tab, progress = arrange(manager, page)

    await onboarding._auto_authorize(watching, tab)

    assert tab.settled is True
    assert (progress.state, progress.reason) == ("failed", "rpa_claude_code_unavailable")


async def test_a_no_seat_new_page_ends_the_whole_row(manager):
    class NewPage:
        async def evaluate(self, script):
            return "New session. No seat assigned. You don't have a seat on Xuyan."

    target = watch.Target("onedayapi", "OneDay", "1", None, {})
    progress = watch.Progress()
    watching = watch.Watch(
        "p2",
        "other@example.com",
        SimpleNamespace(),
        [target],
        None,
        lambda _watching: None,
        "Row two",
    )
    watching.progress["onedayapi"] = progress
    onboarding = watch.Onboarding(manager)
    onboarding.watches["p2"] = watching

    await onboarding._check_visit(watching, NewPage())

    assert (progress.state, progress.reason) == ("failed", "rpa_no_seat")
    results = RpaStore(manager.storage).latest_results([("p2", "other@example.com")])
    assert results["p2"]["onedayapi"] == "failed"
    assert watching.checking is False


async def test_the_same_row_is_refused_only_once(manager):
    class NewPage:
        async def evaluate(self, script):
            return "No seat assigned"

    target = watch.Target("onedayapi", "OneDay", "1", None, {})
    watching = watch.Watch(
        "p3",
        "third@example.com",
        SimpleNamespace(),
        [target],
        None,
        lambda _watching: None,
        "Row three",
    )
    watching.progress["onedayapi"] = watch.Progress()
    onboarding = watch.Onboarding(manager)
    onboarding.watches["p3"] = watching

    await onboarding._check_visit(watching, NewPage())
    await onboarding._check_visit(watching, NewPage())

    count = manager.storage.db._connection.execute(
        "SELECT COUNT(*) FROM rpa_onboarding_record"
    ).fetchone()[0]
    assert count == 1
