"""The auto-onboarding queue: order, failures, pause, stop and restart."""

import asyncio

import pytest

from camoufox_pm.core import onboarding_queue as oq
from camoufox_pm.core.database import StorageManager
from camoufox_pm.core.rpa_onboarding.store import RpaStore


class FakeManager:
    def __init__(self, storage):
        self.storage = storage
        self.closed: list[str] = []

    async def close_browser(self, profile_id):
        self.closed.append(profile_id)


@pytest.fixture
async def storage(tmp_path):
    storage = StorageManager(str(tmp_path / "queue.db"))
    await storage.initialize()
    yield storage
    await storage.close()


@pytest.fixture
async def manager(storage, monkeypatch):
    monkeypatch.setattr(oq, "automation_enabled", lambda _storage: True)
    return FakeManager(storage)


async def test_rows_run_in_order_and_the_run_ends_done(manager):
    seen = []

    async def runner(_manager, profile_id, _email):
        seen.append(profile_id)
        return "done", None

    queue = oq.OnboardingQueue(manager, runner)
    await queue.start([("p1", "a@x"), ("p2", "b@x")])
    await queue._task

    assert seen == ["p1", "p2"]
    status = queue.status()
    assert status["state"] == "done"
    assert [row["state"] for row in status["rows"]] == ["done", "done"]


async def test_a_failed_row_is_skipped_and_the_next_one_runs(manager):
    seen = []

    async def runner(_manager, profile_id, _email):
        seen.append(profile_id)
        if profile_id == "p2":
            return "failed", "platform_refused"
        return "done", None

    queue = oq.OnboardingQueue(manager, runner)
    await queue.start([("p1", "a@x"), ("p2", "b@x"), ("p3", "c@x")])
    await queue._task

    assert seen == ["p1", "p2", "p3"]
    rows = queue.status()["rows"]
    assert [row["state"] for row in rows] == ["done", "failed", "done"]
    assert rows[1]["reason"] == "platform_refused"


async def test_pause_stops_between_rows_and_resume_finishes(manager):
    started = []

    async def runner(_manager, profile_id, _email):
        started.append(profile_id)
        await asyncio.sleep(0.02)
        return "done", None

    queue = oq.OnboardingQueue(manager, runner)
    await queue.start([("p1", "a@x"), ("p2", "b@x"), ("p3", "c@x")])
    await asyncio.sleep(0.01)
    await queue.pause()

    await asyncio.sleep(0.05)
    status = queue.status()
    assert status["state"] == "paused"
    assert started == ["p1"]
    assert [row["state"] for row in status["rows"]] == ["done", "queued", "queued"]

    await queue.resume()
    await queue._task
    assert started == ["p1", "p2", "p3"]
    assert queue.status()["state"] == "done"


async def test_stop_cancels_the_rest_and_closes_the_running_browser(manager):
    async def runner(_manager, _profile_id, _email):
        await asyncio.sleep(0.05)
        return "done", None

    queue = oq.OnboardingQueue(manager, runner)
    await queue.start([("p1", "a@x"), ("p2", "b@x")])
    await asyncio.sleep(0.01)
    await queue.stop()

    assert queue.status()["state"] == "cancelled"
    assert manager.closed == ["p1"]
    await asyncio.sleep(0.1)
    assert queue.status()["state"] == "cancelled"


async def test_a_restart_marks_the_running_row_interrupted_and_continues(manager):
    store = RpaStore(manager.storage)
    store.save_run("r1", "group", [("p1", "a@x"), ("p2", "b@x")])
    store.set_row("r1", 0, state="running", started_at="2026-12-01T00:00:00+00:00")
    seen = []

    async def runner(_manager, profile_id, _email):
        seen.append(profile_id)
        return "done", None

    queue = oq.OnboardingQueue(manager, runner)
    await queue.recover()
    await queue._task

    rows = queue.status()["rows"]
    assert [row["state"] for row in rows] == ["interrupted", "done"]
    assert rows[0]["reason"] == "restarted"
    assert seen == ["p2"]
    assert queue.status()["state"] == "done"


async def test_a_restart_with_automation_off_waits_paused(manager, monkeypatch):
    store = RpaStore(manager.storage)
    store.save_run("r1", "group", [("p1", "a@x")])
    store.set_row("r1", 0, state="running")
    monkeypatch.setattr(oq, "automation_enabled", lambda _storage: False)

    queue = oq.OnboardingQueue(manager, runner=lambda *args: None)
    await queue.recover()

    status = queue.status()
    assert status["state"] == "paused"
    assert status["pause_reason"] == "automation_off"
    assert status["rows"][0]["state"] == "interrupted"


async def test_start_is_refused_while_automation_is_off(manager, monkeypatch):
    monkeypatch.setattr(oq, "automation_enabled", lambda _storage: False)
    queue = oq.OnboardingQueue(manager, runner=lambda *args: None)

    with pytest.raises(oq.QueueError) as refused:
        await queue.start([("p1", "a@x")])

    assert refused.value.code == "rpa_automation_off"


async def test_start_is_refused_with_nothing_to_do(manager):
    queue = oq.OnboardingQueue(manager, runner=lambda *args: None)

    with pytest.raises(oq.QueueError) as refused:
        await queue.start([])

    assert refused.value.code == "rpa_no_rows"
