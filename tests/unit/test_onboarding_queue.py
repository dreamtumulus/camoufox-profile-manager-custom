"""The auto-onboarding queue: order, failures, pause, stop and restart.

The rows are accounts of the account library: `p1`, `p2` and `p3` below are the
ids of three that are there.
"""

import asyncio
from types import SimpleNamespace

import pytest

from camoufox_pm.core import onboarding_queue as oq
from camoufox_pm.core.database import StorageManager
from camoufox_pm.core.rpa_onboarding.store import RpaStore
from tests.support import accounts


class FakeManager:
    def __init__(self, storage, data_dir):
        self.storage = storage
        self.data_dir = data_dir
        self.closed: list[str] = []
        # Closing an account's browser is the session manager's doing.
        self.browser_sessions = SimpleNamespace(close_and_release=self._close)

    async def _close(self, account_id):
        self.closed.append(account_id)
        return True


@pytest.fixture
async def storage(tmp_path):
    storage = StorageManager(str(tmp_path / "queue.db"))
    await storage.initialize()
    yield storage
    await storage.close()


@pytest.fixture
async def manager(storage, monkeypatch, tmp_path):
    monkeypatch.setattr(oq, "automation_enabled", lambda _storage: True)
    manager = FakeManager(storage, tmp_path)
    connection = storage.db._connection
    for name in ("p1", "p2", "p3"):
        made = accounts.put(manager, "UK", f"{name}@x.test")
        # Known by a short name here, so that what is run and closed reads plainly.
        with connection:
            connection.execute("UPDATE account_library SET id = ? WHERE id = ?", (name, made["id"]))
    return manager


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


async def test_a_restart_marks_the_running_row_interrupted_and_continues(manager, monkeypatch):
    store = RpaStore(manager.storage)
    store.save_run("r1", "group", [("p1", "a@x"), ("p2", "b@x")])
    store.set_row("r1", 0, state="running", started_at="2026-12-01T00:00:00+00:00")
    seen = []

    async def runner(_manager, profile_id, _email):
        seen.append(profile_id)
        return "done", None

    async def readable(_manager):
        return True

    monkeypatch.setattr(oq, "systems_readable", readable)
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


async def test_a_live_run_of_another_instance_is_left_alone(manager, monkeypatch):
    store = RpaStore(manager.storage)
    store.save_run("r1", "group", [("p1", "a@x")])
    store.set_row("r1", 0, state="running")
    store.set_run("r1", owner_instance="other-instance", heartbeat_at=oq._now())
    seen = []

    async def runner(_manager, profile_id, _email):
        seen.append(profile_id)
        return "done", None

    async def readable(_manager):
        return True

    monkeypatch.setattr(oq, "systems_readable", readable)
    queue = oq.OnboardingQueue(manager, runner)
    await queue.recover()

    assert queue._task is None
    assert seen == []
    assert queue.status()["rows"][0]["state"] == "running"
    # The run is looked at again once the other instance's heartbeat can be stale.
    assert queue._retry_task is not None
    queue._retry_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queue._retry_task


async def test_a_stale_owner_is_taken_over(manager, monkeypatch):
    store = RpaStore(manager.storage)
    store.save_run("r1", "group", [("p1", "a@x"), ("p2", "b@x")])
    store.set_row("r1", 0, state="running")
    store.set_run("r1", owner_instance="other-instance", heartbeat_at="2026-01-01T00:00:00+00:00")
    seen = []

    async def runner(_manager, profile_id, _email):
        seen.append(profile_id)
        return "done", None

    async def readable(_manager):
        return True

    monkeypatch.setattr(oq, "systems_readable", readable)
    queue = oq.OnboardingQueue(manager, runner)
    await queue.recover()
    await queue._task

    assert seen == ["p2"]
    assert [row["state"] for row in queue.status()["rows"]] == ["interrupted", "done"]


async def test_a_restart_without_a_readable_platform_waits_paused(manager, monkeypatch):
    store = RpaStore(manager.storage)
    store.save_run("r1", "group", [("p1", "a@x")])
    store.set_row("r1", 0, state="running")

    async def unreadable(_manager):
        return False

    monkeypatch.setattr(oq, "systems_readable", unreadable)
    queue = oq.OnboardingQueue(manager, runner=lambda *args: None)
    await queue.recover()

    status = queue.status()
    assert status["state"] == "paused"
    assert status["pause_reason"] == "disconnected"
    assert status["rows"][0]["state"] == "interrupted"


async def test_two_challenge_rows_pause_the_queue(manager):
    async def runner(_manager, profile_id, _email):
        return ("challenge", "rpa_challenge") if profile_id in ("p2", "p3") else ("done", None)

    queue = oq.OnboardingQueue(manager, runner)
    await queue.start([("p1", "a@x"), ("p2", "b@x"), ("p3", "c@x")])
    await queue._task

    status = queue.status()
    assert status["state"] == "paused"
    assert status["pause_reason"] == "challenge"
    assert [row["state"] for row in status["rows"]] == ["done", "challenge", "challenge"]


async def test_stopping_an_idle_queue_keeps_the_last_result(manager):
    async def runner(_manager, _profile_id, _email):
        return "done", None

    queue = oq.OnboardingQueue(manager, runner)
    await queue.start([("p1", "a@x")])
    await queue._task
    done = queue.status()["state"]

    await queue.stop()

    assert done == "done"
    assert queue.status()["state"] == "done"


async def test_an_in_page_turnstile_counts_as_a_challenge(manager):
    from types import SimpleNamespace

    class Page:
        url = "https://claude.ai/login"

        def is_closed(self):
            return False

        async def evaluate(self, script):
            return "Performing security verification. Verify you are human"

    manager.browser_sessions = SimpleNamespace(
        active_sessions={"p1": SimpleNamespace(context=SimpleNamespace(pages=[Page()]))}
    )

    assert await oq.challenge_seen(manager, "p1") is True


@pytest.mark.parametrize("state", ["running", "paused"])
async def test_a_run_of_profiles_from_before_the_library_is_not_gone_on_with(
    manager, monkeypatch, state
):
    store = RpaStore(manager.storage)
    # None of its rows is an account: they are profiles, as every run was then.
    store.save_run("old", "grp_3f9a1c", [("profile_a", "a@x"), ("profile_b", "b@x")])
    store.set_row("old", 0, state="done")
    if state == "paused":
        store.set_run("old", state="paused", pause_reason="paused")
    seen = []

    async def runner(_manager, profile_id, _email):
        seen.append(profile_id)
        return "done", None

    async def readable(_manager):
        return True

    monkeypatch.setattr(oq, "systems_readable", readable)
    queue = oq.OnboardingQueue(manager, runner)
    await queue.recover()

    assert queue._task is None and seen == []
    status = queue.status()
    assert status["state"] == "cancelled"
    # What its rows came to is left as it was.
    assert [row["state"] for row in status["rows"]] == ["done", "queued"]
    # Another can be started.
    await queue.start([("p1", "a@x")])
    await queue._task
    assert seen == ["p1"]
