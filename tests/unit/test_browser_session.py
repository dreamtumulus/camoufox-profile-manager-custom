"""Tests for the browser session registry (no real browser launched)."""

import asyncio
import os
from types import SimpleNamespace

import psutil
import pytest

from camoufox_pm.core import browser_session as bs
from camoufox_pm.core.browser_session import (
    BrowserLaunchError,
    BrowserSession,
    BrowserSessionManager,
    _resolve_process_id,
)


class FakeBrowser:
    """Stands in for the Playwright browser/context returned by a launch.

    Records the handlers registered on it so that a user closing the window can
    be simulated, which is the primary teardown signal in production.
    """

    def __init__(self, pid: int | None = None):
        self.handlers: dict[str, list] = {}
        self.init_scripts: list[str] = []
        if pid is not None:
            self._browser_process = type("Proc", (), {"pid": pid})()

    async def add_init_script(self, script: str) -> None:
        self.init_scripts.append(script)

    def on(self, event: str, handler) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def fire(self, event: str) -> None:
        for handler in self.handlers.get(event, []):
            handler()


class FakeCamoufox:
    """Stands in for AsyncCamoufox, counting how often it was started and closed."""

    def __init__(self, browser: FakeBrowser | None = None, fail: Exception | None = None):
        self.browser = browser if browser is not None else FakeBrowser()
        self.fail = fail
        self.starts = 0
        self.exits = 0
        self.exit_error: BaseException | None = None

    async def start(self):
        self.starts += 1
        if self.fail is not None:
            raise self.fail
        return self.browser

    async def __aexit__(self, *_exc):
        self.exits += 1
        if self.exit_error is not None:
            raise self.exit_error


@pytest.fixture
def installed(monkeypatch):
    """Pretend Camoufox is installed and hand every launch the given stand-in."""

    def install(camoufox: FakeCamoufox) -> FakeCamoufox:
        monkeypatch.setattr(bs, "CAMOUFOX_AVAILABLE", True)
        monkeypatch.setattr(bs, "AsyncCamoufox", lambda **_options: camoufox)
        return camoufox

    return install


async def settle(manager: BrowserSessionManager) -> None:
    """Await the teardown tasks a close event scheduled.

    The manager keeps strong references to them, so this is deterministic: no
    sleeping and no polling.
    """
    while manager._exit_tasks:
        await asyncio.gather(*list(manager._exit_tasks))


def test_register_and_list_active():
    mgr = BrowserSessionManager()
    mgr.active_sessions["p1"] = BrowserSession("p1", camoufox=None, process_id=None)
    active = mgr.list_active()
    assert active[0]["profile_id"] == "p1"


def test_is_running_guard():
    mgr = BrowserSessionManager()
    mgr.active_sessions["p1"] = BrowserSession("p1", camoufox=None, process_id=None)
    assert mgr.is_running("p1") is True
    assert mgr.is_running("p2") is False


@pytest.mark.asyncio
async def test_close_unknown_returns_false():
    mgr = BrowserSessionManager()
    assert await mgr.close("missing") is False


@pytest.mark.asyncio
async def test_close_removes_session():
    mgr = BrowserSessionManager()
    mgr.active_sessions["p1"] = BrowserSession("p1", camoufox=None, process_id=None)
    assert await mgr.close("p1") is True
    assert mgr.is_running("p1") is False


@pytest.mark.asyncio
async def test_terminate_is_idempotent():
    session = BrowserSession("p1", camoufox=None, process_id=None)
    await session.terminate()
    assert session._terminated is True
    # A second call (e.g. close event racing the fallback monitor) must not raise.
    await session.terminate()


@pytest.mark.asyncio
async def test_handle_exit_notifies_once_and_prunes():
    """A user-closed browser routes through _handle_exit exactly once."""
    mgr = BrowserSessionManager()
    calls = []
    session = BrowserSession("p1", camoufox=None, process_id=None)

    async def on_exit(profile_id):
        calls.append(profile_id)

    session.on_exit = on_exit
    mgr.active_sessions["p1"] = session

    await mgr._handle_exit("p1")
    assert calls == ["p1"]
    assert mgr.is_running("p1") is False

    # Fallback monitor firing after the close event must be a no-op.
    await mgr._handle_exit("p1")
    assert calls == ["p1"]


# -- Launching ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_launching_a_profile_twice_reuses_the_running_browser(installed):
    """Two windows on one profile would have them writing the same databases."""
    camoufox = installed(FakeCamoufox())
    mgr = BrowserSessionManager()

    first = await mgr.launch("p1", {})
    second = await mgr.launch("p1", {})

    assert second is first
    assert camoufox.starts == 1


@pytest.mark.asyncio
async def test_a_failed_launch_leaves_nothing_running(installed):
    """A half-registered session would make the profile unlaunchable forever:
    every later attempt would report it as already running."""
    installed(FakeCamoufox(fail=RuntimeError("no display")))
    mgr = BrowserSessionManager()

    with pytest.raises(BrowserLaunchError, match="no display"):
        await mgr.launch("p1", {})

    assert mgr.is_running("p1") is False
    assert mgr.list_active() == []


@pytest.mark.asyncio
async def test_without_camoufox_installed_the_error_says_how_to_install_it(monkeypatch):
    monkeypatch.setattr(bs, "CAMOUFOX_AVAILABLE", False)
    mgr = BrowserSessionManager()

    with pytest.raises(
        BrowserLaunchError, match="Reinstall Camoufox Profile Manager with its dependencies"
    ):
        await mgr.launch("p1", {})


@pytest.mark.asyncio
async def test_no_watchdog_is_started_when_no_process_id_could_be_resolved(installed):
    """The watchdog tears the session down as soon as its pid stops existing, so
    starting one for a pid we never resolved would close the browser at once."""
    installed(FakeCamoufox(FakeBrowser(pid=None)))
    mgr = BrowserSessionManager()

    session = await mgr.launch("p1", {})

    assert session.process_id is None
    assert session.monitor_task is None


# -- The user closes the window ------------------------------------------------


@pytest.mark.asyncio
async def test_closing_the_window_tears_the_session_down(installed):
    camoufox = installed(FakeCamoufox())
    mgr = BrowserSessionManager()
    closed = []

    async def on_exit(profile_id):
        closed.append(profile_id)

    await mgr.launch("p1", {}, on_exit=on_exit)
    camoufox.browser.fire("close")
    await settle(mgr)

    assert closed == ["p1"]
    assert mgr.is_running("p1") is False
    assert camoufox.exits == 1


@pytest.mark.asyncio
async def test_close_and_disconnected_together_tear_down_only_once(installed):
    """Playwright fires both for one window; the profile must not be logged as
    closed twice, nor the context closed twice."""
    camoufox = installed(FakeCamoufox())
    mgr = BrowserSessionManager()
    closed = []

    async def on_exit(profile_id):
        closed.append(profile_id)

    await mgr.launch("p1", {}, on_exit=on_exit)
    camoufox.browser.fire("close")
    camoufox.browser.fire("disconnected")
    await settle(mgr)

    assert closed == ["p1"]
    assert camoufox.exits == 1


@pytest.fixture
def vanished_driver(monkeypatch):
    pid = 4242

    def missing_process(requested_pid):
        assert requested_pid == pid
        raise psutil.NoSuchProcess(requested_pid)

    def pid_exists(requested_pid):
        assert requested_pid == pid
        return False

    # Registration and the watchdog must agree about this synthetic PID.
    monkeypatch.setattr(psutil, "Process", missing_process)
    monkeypatch.setattr(psutil, "pid_exists", pid_exists)
    return pid


@pytest.mark.asyncio
async def test_a_session_whose_process_vanished_is_still_listed(vanished_driver):
    """Listing used to prune those sessions, which skipped terminate() and the
    exit handler and so leaked the Camoufox context. Listing is a pure read."""
    mgr = BrowserSessionManager()
    mgr.active_sessions["p1"] = BrowserSession("p1", camoufox=None, process_id=vanished_driver)

    assert [s["profile_id"] for s in mgr.list_active()] == ["p1"]
    assert mgr.is_running("p1") is True


@pytest.mark.asyncio
async def test_the_watchdog_tears_down_when_the_process_disappears(vanished_driver):
    mgr = BrowserSessionManager()
    camoufox = FakeCamoufox()
    session = BrowserSession("p1", camoufox=camoufox, process_id=vanished_driver)
    closed = []

    async def on_exit(profile_id):
        closed.append(profile_id)

    session.on_exit = on_exit
    mgr.active_sessions["p1"] = session

    await mgr._monitor("p1", vanished_driver)

    assert closed == ["p1"]
    assert mgr.is_running("p1") is False
    assert camoufox.exits == 1


@pytest.mark.asyncio
async def test_terminating_stops_the_watchdog():
    """A watchdog outliving its session would tear down whatever session took its
    place under the same profile id."""
    session = BrowserSession("p1", camoufox=None, process_id=None)
    session.monitor_task = asyncio.create_task(asyncio.sleep(3600))

    await session.terminate()

    assert session.monitor_task.cancelled()


# -- Teardown that goes wrong ---------------------------------------------------


@pytest.mark.asyncio
async def test_failed_sdk_close_is_forgotten_after_owned_driver_exit_is_confirmed(
    installed, monkeypatch
):
    """A verified dead owned driver permits recovery despite a stale SDK error."""
    camoufox = installed(FakeCamoufox(FakeBrowser(pid=4242)))
    monkeypatch.setattr(
        bs.psutil,
        "Process",
        lambda pid: SimpleNamespace(
            pid=pid,
            parents=lambda: [SimpleNamespace(pid=os.getpid())],
            children=lambda recursive: [],
            is_running=lambda: camoufox.exits == 0,
            terminate=lambda: None,
        ),
    )
    camoufox.exit_error = RuntimeError("connection already closed")
    mgr = BrowserSessionManager()

    await mgr.launch("p1", {})

    assert await mgr.close("p1") is True
    assert mgr.is_running("p1") is False


@pytest.mark.asyncio
async def test_an_exit_handler_that_raises_does_not_break_teardown(installed):
    camoufox = installed(FakeCamoufox())
    mgr = BrowserSessionManager()

    async def on_exit(_profile_id):
        raise RuntimeError("database gone")

    await mgr.launch("p1", {}, on_exit=on_exit)
    camoufox.browser.fire("close")
    await settle(mgr)

    assert mgr.is_running("p1") is False
    assert camoufox.exits == 1


@pytest.mark.asyncio
async def test_a_driver_that_survived_the_close_is_killed(monkeypatch):
    """The graceful close is the primary path; the pid is the backstop, and a
    surviving driver process holds the profile directory open."""
    actions = []

    class FakeProcess:
        def __init__(self, pid):
            self.pid = pid
            self.alive = True
            actions.append(("open", pid))

        def parents(self):
            return [SimpleNamespace(pid=os.getpid())]

        def children(self, recursive=False):
            return []

        def terminate(self):
            actions.append(("terminate", None))

        def is_running(self):
            return self.alive

        def wait(self, timeout=None):
            actions.append(("wait", timeout))
            self.alive = False
            return 0

    monkeypatch.setattr(bs.psutil, "Process", FakeProcess)
    session = BrowserSession("p1", camoufox=FakeCamoufox(), process_id=4242)

    await session.terminate()

    assert actions[0] == ("open", 4242)
    assert actions[1] == ("terminate", None)
    assert [item for item in actions if item[0] == "wait"]


@pytest.mark.asyncio
async def test_a_driver_that_ignores_terminate_is_killed(monkeypatch):
    killed = []

    class StubbornProcess:
        def __init__(self, pid):
            self.pid = pid

        def parents(self):
            return [SimpleNamespace(pid=os.getpid())]

        def children(self, recursive=False):
            return []

        def terminate(self):
            pass

        def wait(self, timeout=None):
            if not killed:
                raise psutil.TimeoutExpired(timeout)
            return 0

        def is_running(self):
            return not killed

        def kill(self):
            killed.append(True)

    monkeypatch.setattr(bs.psutil, "Process", StubbornProcess)
    session = BrowserSession("p1", camoufox=FakeCamoufox(), process_id=4242)

    await session.terminate()

    assert killed == [True]


@pytest.mark.asyncio
async def test_a_process_that_is_already_gone_is_not_an_error(monkeypatch):
    def gone(_pid):
        raise psutil.NoSuchProcess(_pid)

    monkeypatch.setattr(bs.psutil, "Process", gone)
    session = BrowserSession("p1", camoufox=FakeCamoufox(), process_id=4242)

    await session.terminate()  # must not raise


@pytest.mark.asyncio
async def test_close_all_closes_every_browser(installed):
    installed(FakeCamoufox())
    mgr = BrowserSessionManager()
    for profile_id in ("p1", "p2", "p3"):
        mgr.active_sessions[profile_id] = BrowserSession(profile_id, camoufox=FakeCamoufox())

    assert await mgr.close_all() == 3
    assert mgr.list_active() == []


# -- Resolving a process id -----------------------------------------------------


def test_a_process_id_is_never_fabricated():
    """Returning a placeholder pid would make the watchdog kill an unrelated
    process, and would start a watchdog that immediately tears the session down."""

    class Opaque:
        pass

    assert _resolve_process_id(Opaque()) is None


def test_a_process_id_is_found_through_the_nested_transport():
    """Playwright does not expose the pid, so it is read from internals that move
    between versions; each known shape must keep working."""

    class Nested:
        pass

    obj = Nested()
    obj.browser = Nested()
    obj.browser._impl = Nested()
    obj.browser._impl._connection = Nested()
    obj.browser._impl._connection._transport = Nested()
    obj.browser._impl._connection._transport._proc = Nested()
    obj.browser._impl._connection._transport._proc.pid = 777

    assert _resolve_process_id(obj) == 777


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["close", "natural", "failure", "cancel"])
async def test_socks_relay_follows_session_lifetime(monkeypatch, ending):
    from camoufox_pm.core.socks_relay import SocksRelay

    relays = []
    options_seen = []
    started = asyncio.Event()
    fake = FakeCamoufox()

    class RecordingRelay(SocksRelay):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            relays.append(self)

    async def start():
        started.set()
        if ending == "failure":
            raise RuntimeError("launch failed")
        if ending == "cancel":
            await asyncio.Future()
        return fake.browser

    fake.start = start

    def launch(**options):
        options_seen.append(options)
        return fake

    monkeypatch.setattr(bs, "CAMOUFOX_AVAILABLE", True)
    monkeypatch.setattr(bs, "AsyncCamoufox", launch)
    monkeypatch.setattr(bs, "SocksRelay", RecordingRelay)
    manager = BrowserSessionManager()
    original = {"proxy": {"server": "socks4://127.0.0.1:1"}}
    task = asyncio.create_task(manager.launch("p", original))
    await started.wait()
    if ending == "failure":
        with pytest.raises(BrowserLaunchError):
            await task
    elif ending == "cancel":
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        session = await task
        assert session.socks_relay is relays[0]
        if ending == "natural":
            fake.browser.fire("close")
            await settle(manager)
        else:
            assert await manager.close("p")
    assert set(options_seen[0]["proxy"]) == {"server"}
    assert options_seen[0]["firefox_user_prefs"]["network.proxy.socks_remote_dns"] is True
    assert not manager.is_live("p")
    assert relays[0]._closed and not relays[0]._tasks
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", relays[0].port)


@pytest.mark.asyncio
async def test_authenticated_socks5_uses_camoucat_native_transport(monkeypatch):
    fake = FakeCamoufox()
    options_seen = []
    monkeypatch.setattr(bs, "CAMOUFOX_AVAILABLE", True)
    monkeypatch.setattr(bs, "AsyncCamoufox", lambda **options: options_seen.append(options) or fake)
    monkeypatch.setattr(
        bs,
        "SocksRelay",
        lambda *_args, **_kwargs: pytest.fail("A direct SOCKS5 launch must keep native UDP support"),
    )
    manager = BrowserSessionManager()
    original = {
        "persistent_context": True,
        "proxy": {
            "server": "socks5://provider:1080",
            "username": "user",
            "password": "secret",
        },
    }

    session = await manager.launch("p", original)

    assert session.socks_relay is None
    assert options_seen[0]["proxy"] == original["proxy"]
    assert len(fake.browser.init_scripts) == 1
    assert "camoufoxProxyAuth" in fake.browser.init_scripts[0]
    assert "provider" in fake.browser.init_scripts[0]
    assert options_seen[0]["firefox_user_prefs"]["network.proxy.socks_remote_dns"] is True
    assert original["proxy"]["password"] == "secret"
    await manager.close("p")


@pytest.mark.asyncio
async def test_cancelled_close_drains_browser_relay_and_lease_before_untracking():
    from unittest.mock import AsyncMock

    entered = asyncio.Event()
    finish_relay = asyncio.Event()

    class PendingRelay:
        async def close(self):
            entered.set()
            await finish_relay.wait()

    storage = type("Storage", (), {"release_lease": AsyncMock()})()
    manager = BrowserSessionManager(storage=storage, holder="holder")
    camoufox = FakeCamoufox()
    session = BrowserSession("p", camoufox, socks_relay=PendingRelay())
    manager.active_sessions["p"] = session
    close = asyncio.create_task(manager.close_and_release("p"))
    await entered.wait()
    close.cancel()
    await asyncio.sleep(0)
    assert manager.is_live("p")
    assert not close.done() and not session._terminated
    assert camoufox.exits == 0
    storage.release_lease.assert_not_called()
    # A second cancellation must not cancel the owned teardown either.
    close.cancel()
    await asyncio.sleep(0)
    assert manager.is_live("p")
    finish_relay.set()
    with pytest.raises(asyncio.CancelledError):
        await close
    assert camoufox.exits == 1 and session._terminated
    assert not manager.is_live("p")
    storage.release_lease.assert_awaited_once_with("p", "holder")
    await session.terminate()
    assert camoufox.exits == 1


@pytest.mark.asyncio
async def test_cancel_during_failed_launch_cleanup_keeps_starting_until_drained(monkeypatch):
    entered = asyncio.Event()
    finish_relay = asyncio.Event()

    class PendingRelay:
        def __init__(self, *args):
            pass

        async def start(self):
            pass

        @property
        def browser_proxy(self):
            return {"server": "socks5://127.0.0.1:1"}

        async def close(self):
            entered.set()
            await finish_relay.wait()

    camoufox = FakeCamoufox(fail=RuntimeError("failed"))
    monkeypatch.setattr(bs, "CAMOUFOX_AVAILABLE", True)
    monkeypatch.setattr(bs, "SocksRelay", PendingRelay)
    monkeypatch.setattr(bs, "AsyncCamoufox", lambda **kwargs: camoufox)
    manager = BrowserSessionManager()
    launch = asyncio.create_task(
        manager.launch(
            "p", {"proxy": {"server": "socks4://provider:1080"}}
        )
    )
    await entered.wait()
    launch.cancel()
    await asyncio.sleep(0)
    assert manager.is_live("p") and not launch.done()
    assert camoufox.exits == 0
    finish_relay.set()
    with pytest.raises(asyncio.CancelledError):
        await launch
    assert camoufox.exits == 1 and not manager.is_live("p")


@pytest.mark.asyncio
async def test_monitor_can_initiate_shared_cleanup_without_deadlock(monkeypatch):
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: False)
    manager = BrowserSessionManager()
    camoufox = FakeCamoufox()
    session = BrowserSession("p", camoufox)
    manager.active_sessions["p"] = session
    session.monitor_task = asyncio.create_task(manager._monitor("p", 123))
    await asyncio.wait_for(asyncio.gather(session.monitor_task, return_exceptions=True), 1)
    assert camoufox.exits == 1 and not manager.is_live("p")


async def test_stopped_intent_is_durable_before_lease_release(installed):
    from unittest.mock import AsyncMock

    installed(FakeCamoufox())
    events = []

    async def release(*_):
        events.append("release")

    storage = type("Storage", (), {"release_lease": AsyncMock(side_effect=release)})()
    manager = BrowserSessionManager(storage=storage, holder="holder")

    async def stopped(profile_id):
        assert profile_id == "p"
        events.append("persisted")

    manager.on_stopped = stopped
    await manager.launch("p", {})
    assert await manager.close_and_release("p")
    assert events == ["persisted", "release"]


async def test_failed_stopped_intent_retains_local_lease_for_retry(installed):
    from unittest.mock import AsyncMock

    installed(FakeCamoufox())
    storage = type("Storage", (), {"release_lease": AsyncMock()})()
    manager = BrowserSessionManager(storage=storage, holder="holder")

    async def stopped(_):
        raise OSError("disk full")

    manager.on_stopped = stopped
    await manager.launch("p", {})
    with pytest.raises(OSError):
        await manager.close_and_release("p")
    storage.release_lease.assert_not_called()
    assert "p" in manager.active_sessions


@pytest.mark.asyncio
@pytest.mark.parametrize("late_descendant", [False, "sdk", "grace"])
async def test_close_drains_owned_browser_child_after_driver_disappears(
    tmp_path, monkeypatch, late_descendant
):
    """A close acknowledgement must follow the owned child's native profile lock."""
    import subprocess
    import sys
    import threading

    from camoufox_pm.sync import quiescence
    from camoufox_pm.sync.quiescence import browser_profile_lock

    profile = tmp_path / "profile"
    profile.mkdir()
    child_code = (
        "import os,sys,time; from pathlib import Path; "
        "from camoufox_pm.sync import quiescence as q; "
        "q.assert_no_browser_process=lambda _: None; "
        "guard=q.browser_profile_lock(Path(sys.argv[1])); guard.__enter__(); "
        "print(os.getpid(),flush=True); time.sleep(60)"
    )
    parent_code = (
        "import subprocess,sys,time; "
        "subprocess.Popen([sys.executable,'-u','-c',sys.argv[1],sys.argv[2]]); time.sleep(60)"
    )
    if late_descendant:
        broker_code = (
            "import subprocess,sys,time,os; print(os.getpid(),flush=True); "
            "sys.stdin.readline(); "
            "subprocess.Popen([sys.executable,'-u','-c',sys.argv[1],sys.argv[2]]); time.sleep(60)"
        )
        if late_descendant == "grace":
            broker_code = (
                "import subprocess,sys,time,os\nfrom pathlib import Path\n"
                "print(os.getpid(),flush=True)\n"
                "trigger=Path(sys.argv[2]).parent/'spawn-late'\n"
                "while not trigger.exists():\n time.sleep(0.01)\n"
                "subprocess.Popen([sys.executable,'-u','-c',sys.argv[1],sys.argv[2]])\n"
                "time.sleep(60)"
            )
        parent_code = (
            "import subprocess,sys,time; "
            "broker=subprocess.Popen([sys.executable,'-u','-c',sys.argv[1],sys.argv[2],sys.argv[3]],"
            "stdin=subprocess.PIPE,text=True); "
            "sys.stdin.readline(); broker.stdin.write('go\\n'); broker.stdin.flush(); time.sleep(60)"
        )
        arguments = [broker_code, child_code, str(profile)]
    else:
        arguments = [child_code, str(profile)]
    driver = subprocess.Popen(
        [sys.executable, "-u", "-c", parent_code, *arguments],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    children = []
    close = None
    waiting, spawned = threading.Event(), threading.Event()
    try:
        assert driver.stdout is not None
        line = await asyncio.wait_for(asyncio.to_thread(driver.stdout.readline), 20)
        children.append(psutil.Process(int(line)))

        class DriverExit:
            async def __aexit__(self, *args):
                if late_descendant == "sdk":
                    # This child is born after the manager's last pre-exit snapshot.
                    # Its known parent survives the SDK driver long enough to inspect.
                    assert driver.stdin is not None
                    driver.stdin.write("go\n")
                    driver.stdin.flush()
                    line = await asyncio.wait_for(asyncio.to_thread(driver.stdout.readline), 20)
                    children.append(psutil.Process(int(line)))
                driver.terminate()
                await asyncio.to_thread(driver.wait, 5)

        session = BrowserSession("test", DriverExit(), driver.pid)
        if late_descendant == "grace":
            original_wait = session._owned_processes._wait

            def wait_for_children(processes):
                if not waiting.is_set():
                    waiting.set()
                    assert spawned.wait(20)
                return original_wait(processes)

            monkeypatch.setattr(session._owned_processes, "_wait", wait_for_children)
            close = asyncio.create_task(session.terminate())
            try:
                assert await asyncio.to_thread(waiting.wait, 10)
                (profile.parent / "spawn-late").touch()
                line = await asyncio.wait_for(asyncio.to_thread(driver.stdout.readline), 20)
                children.append(psutil.Process(int(line)))
            finally:
                spawned.set()
            await close
        else:
            await session.terminate()
        # The Python child holds the actual OS lock but is not a browser
        # executable. Ignore unrelated host Firefox instances for this
        # lock assertion; the process scanner is tested independently.
        with monkeypatch.context() as isolated:
            isolated.setattr(quiescence, "assert_no_browser_process", lambda _: None)
            with browser_profile_lock(profile):
                pass
        assert session._terminated
    finally:
        spawned.set()
        if close is not None:
            await asyncio.gather(close, return_exceptions=True)
        for child in reversed(children):
            try:
                child.kill()
                await asyncio.to_thread(child.wait, 5)
            except psutil.NoSuchProcess:
                pass
        if driver.poll() is None:
            driver.kill()
            await asyncio.to_thread(driver.wait, 5)
        if driver.stdout is not None:
            driver.stdout.close()
        if driver.stdin is not None:
            driver.stdin.close()


def test_teardown_never_adopts_unrelated_or_manager_pid(monkeypatch):
    calls = []

    class Unrelated:
        def __init__(self, pid):
            self.pid = pid

        def parents(self):
            return []

        def terminate(self):
            calls.append("terminate")

        def kill(self):
            calls.append("kill")

    monkeypatch.setattr(bs.psutil, "Process", Unrelated)
    for pid in (4242, os.getpid()):
        tree = bs._OwnedProcessTree(pid)
        with pytest.raises(bs.BrowserTerminationError):
            tree.finish()
    assert calls == []


def test_refresh_never_walks_a_recycled_pinned_descendant(monkeypatch):
    class RecycledChild:
        def is_running(self):
            return False

        def children(self, **kwargs):
            pytest.fail("A recycled process must never authorize descendant adoption")

    child = RecycledChild()
    root = SimpleNamespace(
        pid=4242,
        parents=lambda: [SimpleNamespace(pid=os.getpid())],
        is_running=lambda: True,
        children=lambda **kwargs: [child],
    )
    lookups = []

    def lookup(pid):
        lookups.append(pid)
        return root

    monkeypatch.setattr(bs.psutil, "Process", lookup)
    tree = bs._OwnedProcessTree(4242)
    tree.refresh()
    assert lookups == [4242] and tree.children == {child}


@pytest.mark.asyncio
async def test_unconfirmed_exit_retains_lease_and_explicit_close_can_retry(monkeypatch):
    from unittest.mock import AsyncMock

    storage = SimpleNamespace(release_lease=AsyncMock())
    manager = BrowserSessionManager(storage=storage, holder="local")
    session = BrowserSession("p", None)
    stopped = AsyncMock()
    session.on_stopped = stopped
    manager.active_sessions["p"] = session

    def failed():
        raise bs.BrowserTerminationError("Exit could not be confirmed")

    monkeypatch.setattr(session._owned_processes, "finish", failed)
    with pytest.raises(bs.BrowserTerminationError):
        await manager.close_and_release("p")
    assert manager.is_live("p") and not session._terminated
    storage.release_lease.assert_not_awaited()
    stopped.assert_not_awaited()
    monkeypatch.setattr(session._owned_processes, "finish", lambda: None)
    assert await manager.close_and_release("p")
    assert not manager.is_live("p")
    storage.release_lease.assert_awaited_once_with("p", "local")
    stopped.assert_awaited_once_with("p")


@pytest.mark.asyncio
async def test_close_all_attempts_remaining_profiles_after_unconfirmed_exit(monkeypatch):
    manager = BrowserSessionManager()
    first, second = BrowserSession("first", None), BrowserSession("second", None)
    manager.active_sessions.update(first=first, second=second)

    def failed():
        raise bs.BrowserTerminationError("Exit could not be confirmed")

    monkeypatch.setattr(first._owned_processes, "finish", failed)
    with pytest.raises(bs.BrowserTerminationError):
        await manager.close_all()
    assert manager.is_live("first") and not manager.is_live("second")


@pytest.mark.asyncio
async def test_failed_start_with_unconfirmed_child_keeps_live_fence(installed, monkeypatch):
    installed(FakeCamoufox(fail=RuntimeError("SDK start failed")))
    manager = BrowserSessionManager()
    original = bs._OwnedProcessTree.finish

    def unconfirmed(self):
        raise bs.BrowserTerminationError("Exit could not be confirmed")

    monkeypatch.setattr(bs._OwnedProcessTree, "finish", unconfirmed)
    with pytest.raises(bs.BrowserTerminationError):
        await manager.launch("p", {})
    assert manager.is_live("p") and manager.is_running("p")
    assert "p" not in manager._starting
    monkeypatch.setattr(bs._OwnedProcessTree, "finish", original)
    assert await manager.close_and_release("p")
    assert not manager.is_live("p")


@pytest.mark.asyncio
async def test_cancelled_waiter_drains_owned_process_worker_before_releasing_lease(monkeypatch):
    import threading
    from unittest.mock import AsyncMock

    entered, finish = threading.Event(), threading.Event()
    storage = SimpleNamespace(release_lease=AsyncMock())
    manager = BrowserSessionManager(storage=storage, holder="owner")
    session = BrowserSession("p", None)
    manager.active_sessions["p"] = session

    def slow_worker():
        entered.set()
        assert finish.wait(10)

    monkeypatch.setattr(session._owned_processes, "finish", slow_worker)
    close = asyncio.create_task(manager.close_and_release("p"))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        close.cancel()
        await asyncio.sleep(0)
        assert not close.done() and manager.is_live("p")
        storage.release_lease.assert_not_awaited()
    finally:
        finish.set()
    with pytest.raises(asyncio.CancelledError):
        await close
    assert not manager.is_live("p")
    storage.release_lease.assert_awaited_once_with("p", "owner")


@pytest.mark.asyncio
async def test_driver_identity_is_pinned_before_sdk_exit_and_never_relooked_up(monkeypatch):
    lookups = []

    class Original:
        pid = 4242

        def parents(self):
            return [SimpleNamespace(pid=os.getpid())]

        def children(self, recursive=False):
            return []

        def is_running(self):
            return False

        def terminate(self):
            raise psutil.NoSuchProcess(self.pid)

    original = Original()

    def lookup(pid):
        lookups.append(pid)
        if len(lookups) != 1:
            pytest.fail("A recycled numeric PID must never be looked up during teardown")
        return original

    monkeypatch.setattr(bs.psutil, "Process", lookup)
    session = BrowserSession("p", FakeCamoufox(), 4242)
    await session.terminate()
    assert lookups == [4242] and session._terminated


@pytest.mark.asyncio
async def test_current_playwright_sdk_driver_identity_is_resolved_without_a_browser():
    from playwright.async_api import async_playwright

    first_context, second_context = async_playwright(), async_playwright()
    async with first_context as first, second_context as second:
        first_pid, second_pid = _resolve_process_id(first), _resolve_process_id(second)
        assert first_pid is not None and second_pid is not None
        assert first_pid != second_pid
        assert _resolve_process_id(first_context) == first_pid
        assert _resolve_process_id(SimpleNamespace(browser=first)) == first_pid
        assert any(parent.pid == os.getpid() for parent in psutil.Process(first_pid).parents())


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_failed_sdk_close_without_driver_identity_retains_fence_until_retry(
    installed, failure
):
    from unittest.mock import AsyncMock

    camoufox = installed(FakeCamoufox())
    camoufox.exit_error = failure("private SDK diagnostic")
    storage = SimpleNamespace(release_lease=AsyncMock())
    manager = BrowserSessionManager(storage=storage, holder="local")
    stopped = AsyncMock()
    manager.on_stopped = stopped
    session = await manager.launch("p", {})
    assert session.process_id is None
    with pytest.raises(bs.BrowserTerminationError):
        await manager.close_and_release("p")
    assert manager.is_live("p") and not session._terminated
    storage.release_lease.assert_not_awaited()
    stopped.assert_not_awaited()
    camoufox.exit_error = None
    assert await manager.close_and_release("p")
    assert not manager.is_live("p")
    storage.release_lease.assert_awaited_once_with("p", "local")
    stopped.assert_awaited_once_with("p")


class FakePage:
    """A tab: where it is, and every address it was sent to."""

    def __init__(self, url: str = "about:blank", fail: Exception | None = None):
        self.url = url
        self.fail = fail
        self.visits: list[tuple[str, dict]] = []
        self.closed = False

    def is_closed(self) -> bool:
        return self.closed

    async def goto(self, url: str, **options):
        self.visits.append((url, options))
        if self.fail is not None:
            raise self.fail
        self.url = url


class FakeContext:
    def __init__(self, *pages: FakePage, late: FakePage | None = None):
        self.pages = list(pages)
        self.late = late  # the tab that attaches just after the launch returns
        self.opened: list[FakePage] = []
        self.waited = 0

    async def wait_for_event(self, event: str, timeout: float):
        self.waited += 1
        if self.late is None:
            raise TimeoutError("no tab")
        return self.late

    async def new_page(self) -> FakePage:
        page = FakePage()
        self.opened.append(page)
        self.pages.append(page)
        return page


START = "https://claude.ai"


def started(context) -> tuple[BrowserSessionManager, BrowserSession]:
    manager = BrowserSessionManager()
    session = BrowserSession("p", camoufox=None)
    session.context = context
    manager.active_sessions["p"] = session
    return manager, session


@pytest.mark.asyncio
@pytest.mark.parametrize("blank", ["about:blank", "about:newtab", "about:home"])
async def test_start_page_opens_in_the_blank_tab_the_window_starts_with(blank):
    tab = FakePage(blank)
    context = FakeContext(tab)
    manager, session = started(context)

    manager.open_start_page("p", START)
    await session.start_page_task

    assert [url for url, _ in tab.visits] == [START]
    assert tab.visits[0][1]["wait_until"] == "commit"
    assert context.opened == [] and context.waited == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "open_tab", ["https://claude.ai/chat/123", "https://www.claude.ai/login", "http://claude.ai/"]
)
async def test_start_page_is_not_opened_again_when_a_tab_is_already_on_the_site(open_tab):
    restored, blank = FakePage(open_tab), FakePage()
    context = FakeContext(restored, blank)
    manager, session = started(context)

    manager.open_start_page("p", START)
    await session.start_page_task

    assert restored.visits == [] and blank.visits == [] and context.opened == []


@pytest.mark.asyncio
async def test_start_page_gets_its_own_tab_when_every_tab_shows_something():
    """A restored tab is somebody's work; it is never navigated away."""
    restored = FakePage("https://example.com/inbox")
    lookalike = FakePage("https://notclaude.ai/")
    context = FakeContext(restored, lookalike)
    manager, session = started(context)

    manager.open_start_page("p", START)
    await session.start_page_task

    assert restored.visits == [] and lookalike.visits == []
    assert [[url for url, _ in page.visits] for page in context.opened] == [[START]]


@pytest.mark.asyncio
async def test_start_page_waits_for_the_first_tab_and_opens_one_if_none_arrives():
    late = FakePage()
    context = FakeContext(late=late)
    manager, session = started(context)
    manager.open_start_page("p", START)
    await session.start_page_task
    assert [url for url, _ in late.visits] == [START] and context.opened == []

    context = FakeContext()
    manager, session = started(context)
    manager.open_start_page("p", START)
    await session.start_page_task
    assert context.waited == 1
    assert [[url for url, _ in page.visits] for page in context.opened] == [[START]]


@pytest.mark.asyncio
async def test_a_start_page_that_does_not_load_leaves_the_browser_running():
    """An unreachable site is the browser's to show; the launch already succeeded."""
    tab = FakePage(fail=RuntimeError("NS_ERROR_PROXY_CONNECTION_REFUSED private detail"))
    manager, session = started(FakeContext(tab))

    manager.open_start_page("p", START)
    await asyncio.wait([session.start_page_task])

    assert session.start_page_task.exception() is not None  # retrieved, never re-raised
    assert manager.is_running("p")


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "claude.ai", ""])
async def test_only_web_addresses_are_opened_as_a_start_page(url):
    tab = FakePage()
    manager, session = started(FakeContext(tab))

    manager.open_start_page("p", url)

    assert session.start_page_task is None and tab.visits == []


@pytest.mark.asyncio
async def test_start_page_for_a_profile_that_is_not_running_does_nothing():
    BrowserSessionManager().open_start_page("gone", START)


@pytest.mark.asyncio
async def test_closing_the_browser_stops_a_start_page_still_on_its_way():
    arrived = asyncio.Event()

    class SlowPage(FakePage):
        async def goto(self, url: str, **options):
            arrived.set()
            await asyncio.Event().wait()

    manager, session = started(FakeContext(SlowPage()))
    manager.open_start_page("p", START)
    await arrived.wait()

    await manager.close("p")

    await asyncio.wait([session.start_page_task])
    assert session.start_page_task.cancelled()


ADDRESS = "miyu.ogura@sso.example"


class SignInForm(FakePage):
    """The start page's sign-in form, reduced to what the driver is asked of it.

    `notices` says which way of entering an address makes the site look at it:
    "fill" sets the value in one step, "type" sends keys. The SSO button shows
    once the site has looked at an address on `sso_domain`.

    It starts as the blank tab of a new window and is at `url` once it has been
    sent to the start page.
    """

    def __init__(
        self,
        url: str = START + "/login",
        *,
        form: bool = True,
        held: str = "",
        notices: tuple[str, ...] = ("fill", "type"),
        sso_domain: str = "sso.example",
        after_entry=None,
        fail: Exception | None = None,
        label: str = "Continue with SSO",
        offer_on_poll: int = 1,
        enable_on_poll: int = 1,
        flashes: bool = False,
    ):
        super().__init__()
        self.landed = url
        self.form, self.value, self.notices, self.sso_domain = form, held, notices, sso_domain
        self.after_entry = after_entry
        self.broken = fail
        self.offered = False
        self.label = label
        # Which look at the button first finds it shown, and first finds it enabled.
        self.offer_on_poll, self.enable_on_poll, self.flashes = (
            offer_on_poll,
            enable_on_poll,
            flashes,
        )
        self.looks = 0
        self.entries: list[tuple[str, str]] = []
        self.pressed: list[dict] = []
        self.labels: list = []

    async def goto(self, url: str, **options):
        self.visits.append((url, options))
        self.url = self.landed

    def _entered(self, how: str, value: str) -> None:
        if self.broken is not None:
            raise self.broken
        self.entries.append((how, value))
        self.value = value
        if how in self.notices:
            self.offered = value.endswith("@" + self.sso_domain)
        if self.after_entry is not None:
            self.after_entry(self)

    def locator(self, selector: str):
        page = self

        class Field:
            first = property(lambda self: self)

            async def is_visible(self):
                return page.form

            async def input_value(self):
                return page.value

            async def fill(self, value):
                page._entered("fill", value)

            async def press_sequentially(self, value):
                page._entered("type", value)

        class Buttons:
            first = property(lambda self: self)

            def filter(self, has_text, has_not_text, visible):
                assert visible is True  # a hidden lookalike is never the button
                assert has_not_text.search("Continue with email")
                assert not has_not_text.search("Continue with SSO")
                page.labels.append(has_text)
                return self

            async def is_visible(self):
                if not page.offered:
                    return False
                page.looks += 1
                if page.flashes:
                    return page.looks == 1
                return page.looks >= page.offer_on_poll

            async def is_enabled(self, **options):
                return page.looks >= page.enable_on_poll

            async def inner_text(self):
                return page.label

            async def click(self, **options):
                assert page.looks >= max(page.offer_on_poll, page.enable_on_poll)
                page.pressed.append(options)

        assert selector in (bs.EMAIL_FIELD, bs.SSO_BUTTON)
        return Field() if selector == bs.EMAIL_FIELD else Buttons()


@pytest.fixture(autouse=True)
def quick_looks(monkeypatch):
    monkeypatch.setattr(bs, "SSO_SETTLE", 0.01)
    monkeypatch.setattr(bs, "_POLL", 0.01)


@pytest.fixture
def short_waits(monkeypatch):
    for name in ("EMAIL_FIELD_WAIT", "SSO_WAIT_AFTER_FILL", "SSO_WAIT_AFTER_TYPING"):
        monkeypatch.setattr(bs, name, 0.05)


async def sign_in(form: SignInForm, email: str | None = ADDRESS) -> BrowserSession:
    manager, session = started(FakeContext(form))
    manager.open_start_page("p", START, email=email)
    await session.start_page_task
    return session


@pytest.mark.asyncio
async def test_start_page_gets_the_profiles_address_and_its_sso_button_is_pressed_once():
    form = SignInForm()

    await sign_in(form)

    assert [url for url, _ in form.visits] == [START]
    assert form.entries == [("fill", ADDRESS)] and len(form.pressed) == 1
    # Looked at twice before it was pressed: shown, and still shown a moment later.
    assert form.looks >= 2
    # The button is found by the acronym alone, never by the one that sends mail.
    (label,) = form.labels
    assert label.search("Continue with SSO") and label.search("Continuer avec SSO")
    assert not label.search("Continue with email") and not label.search("Continue with Google")
    assert not label.search("Lessons") and not label.search("sso")


@pytest.mark.asyncio
async def test_a_form_that_only_reads_keys_is_given_the_address_again_as_keys(short_waits):
    form = SignInForm(notices=("type",))

    await sign_in(form)

    assert form.entries == [("fill", ADDRESS), ("fill", ""), ("type", ADDRESS)]
    assert form.value == ADDRESS and len(form.pressed) == 1


@pytest.mark.asyncio
async def test_an_address_without_single_sign_on_is_entered_and_nothing_is_pressed(short_waits):
    form = SignInForm(sso_domain="elsewhere.example")

    await sign_in(form)

    assert form.value == ADDRESS and form.pressed == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "form",
    [
        SignInForm(held="someone@else.example"),  # the field is somebody's already
        SignInForm(form=False),  # signed in already: there is no form
        SignInForm("https://accounts.example/login"),  # the start page sent the tab elsewhere
    ],
)
async def test_a_page_that_is_not_an_empty_sign_in_form_is_left_as_it_is(short_waits, form):
    held = form.value

    await sign_in(form)

    assert form.entries == [] and form.pressed == [] and form.value == held


@pytest.mark.asyncio
async def test_an_own_address_already_in_the_field_is_pressed(short_waits):
    form = SignInForm(held=ADDRESS)

    await sign_in(form)

    # The form may need keys before it offers SSO; what matters is the address
    # that ends up in the field and that the SSO button is pressed once.
    assert form.value == ADDRESS and len(form.pressed) == 1


@pytest.mark.asyncio
async def test_start_page_without_an_address_only_opens():
    class NoForm(FakePage):
        def locator(self, selector):
            raise AssertionError("the page must not be touched")

    tab = NoForm()
    manager, session = started(FakeContext(tab))

    for email in (None, ""):
        manager.open_start_page("p", START, email=email)
        await session.start_page_task
        tab.url = "about:blank"

    assert [url for url, _ in tab.visits] == [START, START]


@pytest.mark.asyncio
@pytest.mark.parametrize("notices", [("fill", "type"), ()])
async def test_sso_is_not_pressed_once_the_address_in_the_field_is_no_longer_the_profiles(
    short_waits, notices
):
    def someone_edits(page):
        page.value = "someone@sso.example"
        page.offered = True

    form = SignInForm(notices=notices, after_entry=someone_edits)

    await sign_in(form)

    assert form.entries == [("fill", ADDRESS)] and form.pressed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("notices", [("fill", "type"), ()])
async def test_sso_is_not_pressed_on_another_site(short_waits, notices):
    def leaves(page):
        page.url = "https://accounts.example/sign-in"
        page.offered = True

    form = SignInForm(notices=notices, after_entry=leaves)

    await sign_in(form)

    assert form.entries == [("fill", ADDRESS)] and form.pressed == []


@pytest.mark.asyncio
async def test_a_sign_in_form_that_fails_leaves_the_browser_running_and_the_address_unlogged():
    from loguru import logger

    form = SignInForm(fail=RuntimeError(f'locator.fill("{ADDRESS}") failed'))
    messages: list[str] = []
    handler = logger.add(lambda message: messages.append(str(message)), level="DEBUG")
    try:
        session = await sign_in(form)
    finally:
        logger.remove(handler)

    assert session.start_page_task.exception() is None
    said = "".join(messages)
    assert "Email not entered on the start page for profile p: RuntimeError" in said
    assert ADDRESS not in said and "sso.example" not in said


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "gave_up"),
    [
        (bs._stuck("no Authentik sign-in form appeared"), True),
        ("identity entered; password entered and submitted", False),
    ],
)
async def test_the_session_says_whether_its_start_page_sign_in_gave_up(
    monkeypatch, outcome, gave_up
):
    entered = asyncio.Event()
    leave = asyncio.Event()

    async def sign_in_on(page, url, email, profile_id, sso_password, human_level):
        entered.set()
        await leave.wait()
        return outcome

    monkeypatch.setattr(bs, "sign_in_on", sign_in_on)
    manager, session = started(FakeContext(FakePage()))
    assert manager.sign_in_gave_up("p") is False  # no start page yet

    manager.open_start_page("p", START, email=ADDRESS, sso_password="shared-secret")
    await entered.wait()
    assert manager.sign_in_gave_up("p") is False  # still at it
    leave.set()
    await session.start_page_task

    assert manager.sign_in_gave_up("p") is gave_up
    assert manager.sign_in_gave_up("another") is False


@pytest.mark.asyncio
async def test_a_start_page_with_no_sign_in_to_do_has_not_given_up():
    manager, session = started(FakeContext(FakePage()))

    manager.open_start_page("p", START)
    await session.start_page_task

    assert manager.sign_in_gave_up("p") is False


@pytest.mark.asyncio
async def test_closing_the_browser_stops_the_wait_for_a_sign_in_form(monkeypatch):
    monkeypatch.setattr(bs, "EMAIL_FIELD_WAIT", 3600)
    looked = asyncio.Event()

    class Loading(SignInForm):
        def locator(self, selector):
            looked.set()
            return super().locator(selector)

    form = Loading(form=False)
    manager, session = started(FakeContext(form))
    manager.open_start_page("p", START, email=ADDRESS)
    await looked.wait()

    await manager.close("p")

    await asyncio.wait([session.start_page_task])
    assert session.start_page_task.cancelled() and form.entries == []


@pytest.mark.asyncio
async def test_sso_button_that_takes_its_time_is_waited_for_without_typing_again():
    """Through a slow proxy the site answers late; the address is not entered twice."""
    form = SignInForm(offer_on_poll=12)

    await sign_in(form)

    assert form.entries == [("fill", ADDRESS)] and len(form.pressed) == 1


@pytest.mark.asyncio
async def test_sso_button_shown_greyed_out_is_pressed_only_once_it_is_enabled():
    form = SignInForm(enable_on_poll=8)

    await sign_in(form)

    # The fake refuses a press before the eighth look.
    assert form.entries == [("fill", ADDRESS)] and len(form.pressed) == 1 and form.looks >= 9


@pytest.mark.asyncio
async def test_sso_button_that_only_flashes_up_is_not_pressed(short_waits):
    form = SignInForm(flashes=True)

    await sign_in(form)

    assert form.pressed == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "label", ["Continue with email", "Continue with email or SSO", "Continue", ""]
)
async def test_a_control_that_does_not_read_as_the_sso_button_is_not_pressed(short_waits, label):
    form = SignInForm(label=label)

    await sign_in(form)

    assert form.value == ADDRESS and form.pressed == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "form,said",
    [
        (SignInForm(), 'address entered; pressed "Continue with SSO"'),
        (SignInForm(label="Weiter mit SSO"), 'address entered; pressed "Weiter mit SSO"'),
        (
            SignInForm(notices=("type",)),
            'address entered, then typed again as keys; pressed "Continue with SSO"',
        ),
        (SignInForm(sso_domain="elsewhere.example"), "no SSO button was offered, nothing pressed"),
        (SignInForm(held="someone@else.example"), "the email field already held something"),
        (SignInForm(form=False), "no sign-in form appeared"),
    ],
)
async def test_what_was_done_on_the_sign_in_form_is_logged_without_the_address(
    short_waits, form, said
):
    from loguru import logger

    messages: list[str] = []
    handler = logger.add(lambda message: messages.append(str(message)), level="INFO")
    try:
        await sign_in(form)
    finally:
        logger.remove(handler)

    logged = "".join(messages)
    assert "Start page sign-in for profile p after " in logged and said in logged
    assert ADDRESS not in logged and "someone@" not in logged


def test_the_sso_button_is_a_control_with_nothing_pressable_inside_it():
    """A wrapper around the form contains the same letters; its middle is some other button."""
    assert ":not(:has(" in bs.SSO_BUTTON and "button" in bs.SSO_BUTTON.split(":not(")[1]


# --- a link opened in a running browser --------------------------------------

LINK = "https://claude.example/oauth/authorize?state=secret"


class LinkPage:
    """A tab. `asks` is what comes of asking it for an empty tab beside it:
    "tab", "nothing" (the browser opens none), "hang" (the page never answers),
    "error", or an address: somebody opens a tab on that site just then.
    """

    def __init__(self, url: str = "about:blank", asks: str = "tab", fail: bool = False):
        self.url = url
        self.asks = asks
        self.fail = fail
        self.asked = 0
        self.fronted = 0
        self.went_to: list[str] = []
        self.context: LinkContext | None = None

    def is_closed(self) -> bool:
        return False

    async def evaluate(self, script: str) -> None:
        self.asked += 1
        assert "window.open('about:blank', '_blank'" in script and "noopener" in script
        assert self.context is not None
        if self.asks == "error":
            raise RuntimeError("Execution context was destroyed")
        if self.asks == "hang":
            await asyncio.Event().wait()
        if self.asks == "tab":
            self.context.arrive(LinkPage(), self.context.tabs)
        elif self.asks != "nothing":
            self.context.arrive(LinkPage(self.asks), self.context.strangers)

    async def bring_to_front(self) -> None:
        self.fronted += 1
        if self.fail:
            raise RuntimeError("Target page, context or browser has been closed")

    async def goto(self, url: str) -> None:
        if self.fail:
            raise RuntimeError("net::ERR_PROXY_CONNECTION_FAILED")
        self.went_to.append(url)
        self.url = url


class Arriving:
    """What `expect_page` gives: entered before the page is asked, awaited on leaving."""

    def __init__(self, context: "LinkContext", predicate, timeout: float):
        self.context, self.predicate, self.timeout = context, predicate, timeout

    async def __aenter__(self) -> "Arriving":
        self.value = asyncio.get_running_loop().create_future()
        self.context.waiting = self
        return self

    async def __aexit__(self, failed, *_: object) -> None:
        self.context.waiting = None
        if failed is not None:
            self.value.cancel()
            return
        try:
            await asyncio.wait_for(self.value, self.timeout / 1000)
        except asyncio.TimeoutError:
            raise TimeoutError('Timeout exceeded while waiting for event "page"') from None


class LinkContext:
    """A browser: its pages, the tabs it opened when asked, and the windows `new_page` made."""

    def __init__(self, *pages: LinkPage, closed: bool = False, fail: bool = False):
        self.pages = list(pages)
        for page in pages:
            page.context = self
        self.closed, self.fail = closed, fail
        self.tabs: list[LinkPage] = []
        self.strangers: list[LinkPage] = []
        self.windows: list[LinkPage] = []
        self.waiting: Arriving | None = None

    def expect_page(self, predicate=None, timeout: float = 30000) -> Arriving:
        return Arriving(self, predicate, timeout)

    def arrive(self, page: LinkPage, kind: list[LinkPage]) -> None:
        page.context, page.fail = self, self.fail
        self.pages.append(page)
        kind.append(page)
        waiting = self.waiting
        if waiting is not None and (waiting.predicate is None or waiting.predicate(page)):
            waiting.value.set_result(page)

    async def new_page(self) -> LinkPage:
        if self.closed:
            raise RuntimeError("Target page, context or browser has been closed")
        page = LinkPage(fail=self.fail)
        page.context = self
        self.pages.append(page)
        self.windows.append(page)
        return page


@pytest.fixture(autouse=True)
def quick_tabs(monkeypatch):
    """A page that does not answer is given up on at once."""
    monkeypatch.setattr(bs, "NEW_TAB_TIMEOUT", 0.05)


def running_with(context: LinkContext) -> BrowserSessionManager:
    mgr = BrowserSessionManager()
    session = BrowserSession("p1", camoufox=None, process_id=None)
    session.context = context
    mgr.active_sessions["p1"] = session
    return mgr


async def drain_link_pages(manager: BrowserSessionManager) -> None:
    while manager._page_tasks:
        await asyncio.gather(*list(manager._page_tasks))


async def test_a_link_is_opened_in_a_new_tab_beside_the_page_that_is_there():
    there = LinkPage("https://claude.example/new")
    context = LinkContext(there)
    mgr = running_with(context)

    assert await mgr.open_page("p1", LINK) == "tab"
    await drain_link_pages(mgr)

    assert context.windows == [], "no other window of the browser is opened"
    (tab,) = context.tabs
    assert (tab.went_to, tab.fronted) == ([LINK], 1)
    assert (there.asked, there.went_to, there.fronted) == (1, [], 0), (
        "the page there is left as it is"
    )


@pytest.mark.parametrize(
    "url", ["http://claude.example/authorize", "file:///etc/passwd", "javascript:alert(1)", ""]
)
async def test_only_an_https_address_is_opened(url):
    there = LinkPage("https://claude.example/new")
    context = LinkContext(there)

    assert await running_with(context).open_page("p1", url) is None
    assert (there.asked, context.tabs, context.windows) == (0, [], [])


async def test_nothing_is_opened_where_no_browser_runs_or_it_went_away():
    assert await BrowserSessionManager().open_page("p1", LINK) is None
    assert await running_with(LinkContext(closed=True)).open_page("p1", LINK) is None


async def test_without_a_page_to_ask_the_link_gets_a_window_of_the_same_browser():
    context = LinkContext()
    mgr = running_with(context)

    assert await mgr.open_page("p1", LINK) == "window"
    await drain_link_pages(mgr)

    (window,) = context.windows
    assert window.went_to == [LINK]


@pytest.mark.parametrize("asks", ["nothing", "hang", "error"])
async def test_a_page_that_brings_no_tab_up_leaves_it_to_a_window(asks):
    there = LinkPage("https://claude.example/new", asks=asks)
    context = LinkContext(there)
    mgr = running_with(context)

    assert await mgr.open_page("p1", LINK) == "window"
    await drain_link_pages(mgr)

    assert (there.asked, there.went_to) == (1, [])
    assert [page.went_to for page in context.windows] == [[LINK]]


async def test_the_browsers_own_settings_pages_are_not_asked():
    settings = LinkPage("about:preferences")
    alone = LinkContext(settings)
    assert await running_with(alone).open_page("p1", LINK) == "window"
    assert settings.asked == 0

    site, newer = LinkPage("https://claude.example/new"), LinkPage("about:config")
    both = LinkContext(site, newer)
    assert await running_with(both).open_page("p1", LINK) == "tab"
    assert (site.asked, newer.asked) == (1, 0)


async def test_the_newest_pages_are_asked_first_and_no_more_than_two():
    oldest = LinkPage("https://a.example/", asks="nothing")
    middle = LinkPage("https://b.example/", asks="error")
    newest = LinkPage("about:blank", asks="nothing")
    context = LinkContext(oldest, middle, newest)

    assert await running_with(context).open_page("p1", LINK) == "window"
    assert (newest.asked, middle.asked, oldest.asked) == (1, 1, 0)

    answering = LinkPage("https://a.example/")
    failing = LinkPage("https://b.example/", asks="error")
    second = LinkContext(answering, failing)
    assert await running_with(second).open_page("p1", LINK) == "tab"
    assert (failing.asked, answering.asked, second.windows) == (1, 1, [])


async def test_a_tab_somebody_opens_on_a_site_just_then_is_not_taken():
    there = LinkPage("https://claude.example/new", asks="https://elsewhere.example/")
    context = LinkContext(there)
    mgr = running_with(context)

    assert await mgr.open_page("p1", LINK) == "window"
    await drain_link_pages(mgr)

    (theirs,) = context.strangers
    assert (theirs.went_to, theirs.fronted) == ([], 0)
    assert [page.went_to for page in context.windows] == [[LINK]]


async def test_a_page_that_does_not_load_is_the_browsers_to_report(caplog):
    context = LinkContext(LinkPage("https://claude.example/new"), fail=True)
    mgr = running_with(context)

    assert await mgr.open_page("p1", LINK) == "tab"
    await drain_link_pages(mgr)

    (tab,) = context.tabs
    assert tab.fronted == 1, "the tab is there; the page failing is shown in it"
    assert "secret" not in caplog.text and "claude.example" not in caplog.text


async def test_a_window_is_said_in_the_log_without_the_address(caplog):
    import logging

    from loguru import logger as log

    sink = log.add(lambda message: logging.getLogger("captured").info(message), level="INFO")
    try:
        with caplog.at_level(logging.INFO, logger="captured"):
            assert await running_with(LinkContext()).open_page("p1", LINK) == "window"
    finally:
        log.remove(sink)

    assert "a new window was opened" in caplog.text
    assert "secret" not in caplog.text and "claude.example" not in caplog.text
