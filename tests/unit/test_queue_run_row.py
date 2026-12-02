"""One queue row: the browser, the watcher, the sign-in, and the closing.

A row is an account of the account library. Its browser is stood in for: what
is checked is that the account's own is opened and closed.
"""

from types import SimpleNamespace

import pytest

from camoufox_pm.core import account_browser
from camoufox_pm.core import onboarding_queue as oq
from tests.support import accounts


class FakeManager:
    def __init__(self, storage, data_dir):
        self.storage = storage
        self.data_dir = data_dir
        self.launched: list[str] = []
        self.closed: list[str] = []
        self.browser_sessions = SimpleNamespace(open_start_page=self._open)

    def _open(self, profile_id, url, email=None, sso_password=None, human_level="basic"):
        self.opened = (profile_id, url, email, sso_password, human_level)


@pytest.fixture
async def manager(storage, monkeypatch, tmp_path):
    from camoufox_pm.core.database import StorageManager

    created = StorageManager(str(storage))
    await created.initialize()
    monkeypatch.setattr(oq, "automation_enabled", lambda _storage: True)
    monkeypatch.setattr(oq, "authentik_password", lambda _storage: "shared-secret")
    monkeypatch.setattr(oq, "human_level", lambda _storage: "realistic")

    async def opened(manager, account_id):
        manager.launched.append(account_id)

    async def closed(manager, account_id):
        manager.closed.append(account_id)

    monkeypatch.setattr(account_browser, "open", opened)
    monkeypatch.setattr(account_browser, "close", closed)
    yield FakeManager(created, tmp_path)
    await created.close()


@pytest.fixture
def p1(manager):
    """The id of the one account of the library."""
    return accounts.put(manager, "UK", "user@example.com")["id"]


@pytest.fixture
def storage(tmp_path):
    return tmp_path / "row.db"


async def test_a_row_without_targets_is_skipped_without_a_browser(manager, monkeypatch, p1):
    async def no_targets(_manager, _profile):
        return []

    monkeypatch.setattr(oq, "targets_for", no_targets)

    state, reason = await oq.run_row(manager, p1, "user@example.com")

    assert state == "skipped"
    assert reason == "rpa_no_systems"
    assert manager.launched == []


@pytest.mark.parametrize("which", ["deleted", "profile"])
async def test_a_row_that_is_no_account_is_skipped_without_a_browser(
    manager, monkeypatch, p1, which
):
    async def targets(_manager, _profile):
        return [SimpleNamespace(code="onedayapi")]

    monkeypatch.setattr(oq, "targets_for", targets)
    if which == "deleted":
        # Deleted from the account library since the list was made.
        accounts.remove(manager, p1)
    # Or a profile's id, of a run started before the library.
    row = p1 if which == "deleted" else "profile_3f9a1c"

    state, reason = await oq.run_row(manager, row, "user@example.com")

    assert (state, reason) == ("skipped", "rpa_row_unavailable")
    assert manager.launched == []


async def test_a_row_launches_watches_signs_in_and_closes(manager, monkeypatch, p1):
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

    state, reason = await oq.run_row(manager, p1, "user@example.com")

    assert (state, reason) == ("done", None)
    assert manager.launched == [p1]
    assert watched and watched[0][:2] == (p1, "user@example.com")
    assert manager.opened == (
        p1,
        "https://claude.ai",
        "user@example.com",
        "shared-secret",
        "realistic",
    )
    assert manager.closed == [p1]


async def test_a_row_that_failed_before_goes_through_the_retry_flow(manager, monkeypatch, p1):
    from camoufox_pm.core.rpa_onboarding import watch as watch_module
    from camoufox_pm.core.rpa_onboarding.store import RpaStore

    async def targets(_manager, _profile):
        return [SimpleNamespace(code="onedayapi")]

    RpaStore(manager.storage).add_record(
        p1, "", "user@example.com", "onedayapi", "OneDay", "failed"
    )
    retried, waited = [], []
    watching = SimpleNamespace(profile_id=p1)

    def watch_of(_manager):
        return SimpleNamespace(
            watch=lambda *args: watching,
            retry_now=lambda one: retried.append(one) or True,
        )

    async def result(*args, **kwargs):
        waited.append(kwargs.get("after"))
        return "done", None

    monkeypatch.setattr(oq, "targets_for", targets)
    monkeypatch.setattr(oq, "wait_for_result", result)
    monkeypatch.setattr(watch_module, "of", watch_of)

    state, reason = await oq.run_row(manager, p1, "user@example.com")

    # Not skipped: the browser is opened and the retry's way taken, from /new.
    assert (state, reason) == ("done", None)
    assert manager.launched == [p1] and retried == [watching]
    assert not hasattr(manager, "opened")
    # Only what is written from now on is waited for, not the failure that was there.
    assert waited == [RpaStore(manager.storage).newest_record_id()]
    assert manager.closed == [p1]


async def test_an_earlier_failure_is_not_taken_for_this_run_s_result(manager):
    from camoufox_pm.core.rpa_onboarding.store import RpaStore

    store = RpaStore(manager.storage)
    store.add_record("p1", "Row one", "user@example.com", "onedayapi", "OneDay", "failed")
    after = store.newest_record_id()

    assert store.latest_results([("p1", "user@example.com")]) == {"p1": {"onedayapi": "failed"}}
    assert store.latest_results([("p1", "user@example.com")], after=after) == {}
    store.add_record("p1", "Row one", "user@example.com", "onedayapi", "OneDay", "done")
    assert store.latest_results([("p1", "user@example.com")], after=after) == {
        "p1": {"onedayapi": "done"}
    }


async def test_an_auto_row_is_on_the_onboarding_trail_from_start_to_close(
    manager, monkeypatch, tmp_path, p1
):
    import json

    from camoufox_pm.core.rpa_onboarding import trail
    from camoufox_pm.core.rpa_onboarding import watch as watch_module

    async def targets(_manager, _profile):
        return [SimpleNamespace(code="onedayapi")]

    async def result(*args, **kwargs):
        return "done", None

    monkeypatch.setattr(oq, "targets_for", targets)
    monkeypatch.setattr(oq, "wait_for_result", result)
    monkeypatch.setattr(watch_module, "of", lambda _m: SimpleNamespace(watch=lambda *a: None))
    path = trail.open_in(tmp_path / "trail")
    try:
        await oq.run_row(manager, p1, "user@example.com")
        trail._handler.flush()
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    finally:
        trail.close()
        trail._runs.clear()

    assert [(line["step"], line["event"]) for line in lines] == [
        ("queue", "row_started"),
        ("press", "pressed"),
        ("press", "systems_chosen"),
        ("launch", "launched"),
        ("start_page", "opening"),
        ("queue", "waiting_for_result"),
        ("queue", "result_waited"),
        ("close", "row_browser_closed"),
    ]
    # One run, the automatic one, with the account's id and address on every line.
    # An account has no name: it is called by its address.
    assert {(line["run_id"], line["trigger"]) for line in lines} == {(lines[0]["run_id"], "auto")}
    assert {(line["profile"], line["name"], line["email"]) for line in lines} == {
        (p1, "", "user@example.com")
    }
    assert lines[2]["systems"] == [{"code": "onedayapi"}]
    assert lines[6]["result"] == "done"
    assert "shared-secret" not in path.read_text(encoding="utf-8")


async def test_the_queue_row_s_first_line_carries_the_account_and_its_place(
    manager, monkeypatch, tmp_path, p1
):
    import json

    from camoufox_pm.core.rpa_onboarding import trail

    async def no_targets(_manager, _profile):
        return []

    monkeypatch.setattr(oq, "targets_for", no_targets)
    path = trail.open_in(tmp_path / "trail")
    token = oq._QUEUE_ROW.set({"queue_run": "q1", "position": 3})
    try:
        await oq.run_row(manager, p1, "user@example.com")
        trail._handler.flush()
        first = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
    finally:
        oq._QUEUE_ROW.reset(token)
        trail.close()
        trail._runs.clear()

    assert (first["step"], first["event"]) == ("queue", "row_started")
    assert (first["profile"], first["email"], first["trigger"]) == (
        p1,
        "user@example.com",
        "auto",
    )
    assert (first["queue_run"], first["position"]) == ("q1", 3)
    assert first["run_id"]


# --- a row whose own sign-in is stuck is not waited for until the row runs out of time ---


def waited_row(monkeypatch, manager, state="waiting", gave_up=True, retry_task=None, running=False):
    """A watched row as `wait_for_result` finds it, and whether its sign-in gave up."""
    from camoufox_pm.core.rpa_onboarding import watch as watch_module

    watching = SimpleNamespace(
        progress={"onedayapi": watch_module.Progress(state)},
        running=lambda: running,
        retry_task=retry_task,
    )
    monkeypatch.setattr(
        watch_module, "of", lambda _manager: SimpleNamespace(watches={"p1": watching})
    )
    monkeypatch.setattr(oq, "POLL", 0.01)
    manager.browser_sessions = SimpleNamespace(sign_in_gave_up=lambda profile_id: gave_up)
    return watching


async def test_a_row_whose_sign_in_gave_up_fails_at_once(manager, monkeypatch):
    waited_row(monkeypatch, manager)

    result = await oq.wait_for_result(manager, "p1", "user@example.com", ["onedayapi"], 30.0)

    assert result == ("failed", "rpa_sign_in_failed")


@pytest.mark.parametrize(
    "row",
    [
        {"gave_up": False},  # still signing in, or signed in
        {"state": "opened"},  # the page came to onboarding after all: its link is open
        {"running": True},  # a round is under way
    ],
)
async def test_a_row_that_may_still_come_through_is_waited_for(manager, monkeypatch, row):
    waited_row(monkeypatch, manager, **row)

    result = await oq.wait_for_result(manager, "p1", "user@example.com", ["onedayapi"], 0.1)

    assert result == ("timeout", "rpa_row_timeout")


async def test_a_retry_s_sign_in_is_the_retry_s_to_report(manager, monkeypatch):
    import asyncio

    # A retry reports its own page's sign-in; the start page's task is not asked about.
    unfinished = asyncio.get_running_loop().create_future()
    waited_row(monkeypatch, manager, state="waiting_login", retry_task=unfinished)

    result = await oq.wait_for_result(manager, "p1", "user@example.com", ["onedayapi"], 0.1)

    assert result == ("timeout", "rpa_row_timeout")
    unfinished.cancel()
