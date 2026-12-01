"""One queue row: the browser, the watcher, the sign-in, and the closing."""

from types import SimpleNamespace

import pytest

from camoufox_pm.core import onboarding_queue as oq


class FakeManager:
    def __init__(self, storage):
        self.storage = storage
        self.launched: list[str] = []
        self.closed: list[str] = []
        self.browser_sessions = SimpleNamespace(open_start_page=self._open)

    async def get_profile(self, profile_id):
        return SimpleNamespace(
            id=profile_id,
            email="user@example.com",
            group="group-1",
            name="Row one",
            deleted_at=None,
        )

    async def launch_browser(self, profile_id, headless=False):
        self.launched.append(profile_id)

    async def close_browser(self, profile_id):
        self.closed.append(profile_id)

    def _open(self, profile_id, url, email=None, sso_password=None, human_level="basic"):
        self.opened = (profile_id, url, email, sso_password, human_level)


@pytest.fixture
async def manager(storage, monkeypatch):
    from camoufox_pm.core.database import StorageManager

    created = StorageManager(str(storage))
    await created.initialize()
    monkeypatch.setattr(oq, "automation_enabled", lambda _storage: True)
    monkeypatch.setattr(oq, "authentik_password", lambda _storage: "shared-secret")
    monkeypatch.setattr(oq, "human_level", lambda _storage: "realistic")
    yield FakeManager(created)
    await created.close()


@pytest.fixture
def storage(tmp_path):
    return tmp_path / "row.db"


async def test_a_row_without_targets_is_skipped_without_a_browser(manager, monkeypatch):
    async def no_targets(_manager, _profile):
        return []

    monkeypatch.setattr(oq, "targets_for", no_targets)

    state, reason = await oq.run_row(manager, "p1", "user@example.com")

    assert state == "skipped"
    assert reason == "rpa_no_systems"
    assert manager.launched == []


async def test_a_row_launches_watches_signs_in_and_closes(manager, monkeypatch):
    watched = []

    async def targets(_manager, _profile):
        return [SimpleNamespace(code="onedayapi")]

    def watch_of(_manager):
        return SimpleNamespace(watch=lambda *args: watched.append(args))

    async def result(*args, **kwargs):
        return "done", None

    monkeypatch.setattr(oq, "targets_for", targets)
    monkeypatch.setattr(oq, "wait_for_result", result)
    from camoufox_pm.core.rpa_onboarding import watch as watch_module

    monkeypatch.setattr(watch_module, "of", watch_of)

    state, reason = await oq.run_row(manager, "p1", "user@example.com")

    assert (state, reason) == ("done", None)
    assert manager.launched == ["p1"]
    assert watched and watched[0][0] == "p1"
    assert manager.opened == (
        "p1",
        "https://claude.ai",
        "user@example.com",
        "shared-secret",
        "realistic",
    )
    assert manager.closed == ["p1"]


async def test_a_row_that_needs_the_retry_flow_is_skipped(manager, monkeypatch):
    from camoufox_pm.core.rpa_onboarding.store import RpaStore

    async def targets(_manager, _profile):
        return [SimpleNamespace(code="onedayapi")]

    RpaStore(manager.storage).add_record(
        "p1", "Row one", "user@example.com", "onedayapi", "OneDay", "failed"
    )
    monkeypatch.setattr(oq, "targets_for", targets)

    state, reason = await oq.run_row(manager, "p1", "user@example.com")

    assert (state, reason) == ("skipped", "rpa_retry_required")
    assert manager.launched == []
