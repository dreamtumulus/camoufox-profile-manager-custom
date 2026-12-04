"""Each onboarding's log, handed to the RPA platform once it is over."""

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from loguru import logger

from camoufox_pm.core import onboarding_queue as oq
from camoufox_pm.core.database import StorageManager
from camoufox_pm.core.rpa_onboarding import log_upload, platform, trail, watch
from camoufox_pm.core.rpa_onboarding.store import RpaStore
from tests.support import rpa
from tests.support.rpa import KEY, URL
from tests.unit.test_rpa_watch import GATEWAY, OPERATOR, Context, Sessions, Tab

RUN = "0123456789abcdef"
EMAIL = "user18@example.com"


@pytest.fixture
def remote(monkeypatch):
    return rpa.install(monkeypatch)


@pytest.fixture
async def manager(tmp_path, monkeypatch):
    # The queue runs its rows only with automation on.
    monkeypatch.setattr(oq, "automation_enabled", lambda _storage: True)
    storage = StorageManager(str(tmp_path / "upload.db"))
    await storage.initialize()
    RpaStore(storage).save(URL, KEY, "Desk one")
    yield type("Manager", (), {"storage": storage, "browser_sessions": Sessions()})()
    await storage.close()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """The data folder, with the trail written into it."""
    # As any start but the desktop app's: a test that is the desktop app says so.
    monkeypatch.setattr(log_upload, "single_instance", False)
    path = tmp_path / "data"
    trail.open_in(path)
    yield path
    log_upload.reset()
    trail.close()
    trail._runs.clear()


@pytest.fixture
def quiet(manager, remote, folder, monkeypatch):
    """Runs are taken and kept; nothing is sent until a test sends it."""
    monkeypatch.setattr(log_upload, "_manager", manager)
    monkeypatch.setattr(log_upload, "_wake", asyncio.Event())
    monkeypatch.setattr(trail, "on_replaced", log_upload._replaced)
    return manager


@pytest.fixture
async def running(manager, remote, folder, monkeypatch):
    """As the app runs it, with next to no wait between a run's end and its packing."""
    monkeypatch.setattr(log_upload, "SETTLE_SECONDS", 0.01)
    await log_upload.start(manager, folder)
    yield manager
    await log_upload.stop()


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def forward(self, **amount):
        self.now += timedelta(**amount)


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(log_upload, "_now", clock)
    return clock


def rows(manager):
    found = manager.storage.db._connection.execute(
        "SELECT * FROM rpa_onboarding_log_upload ORDER BY created_at, log_id"
    )
    return [dict(row) for row in found]


def uploads(remote):
    """How many times the platform was handed a log, whatever it answered."""
    return len([method for method, _url, _key in remote.asked if method == "PUT"])


def put_row(manager, log_id, state, body=None):
    with manager.storage.db._connection as connection:
        connection.execute(
            "INSERT INTO rpa_onboarding_log_upload (log_id, state, body, created_at) "
            "VALUES (?, ?, ?, ?)",
            (log_id, state, body, "2026-12-03T00:00:00+00:00"),
        )


async def until(condition, seconds=2.0):
    for _ in range(int(seconds / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen in time")


def line(step, event, run_id=RUN, **fields):
    """A line as the trail's file has it."""
    return {
        "time": "2026-12-04T09:00:00.000+08:00",
        "level": "INFO",
        "run_id": run_id,
        "trigger": "onboard",
        "round": 0,
        "profile": "p18",
        "name": "UK 18",
        "email": EMAIL,
        "step": step,
        "event": event,
        **fields,
    }


def pressed(profile="p18", trigger="onboard", email=EMAIL):
    run_id = trail.begin(profile, "UK 18", email, trigger)
    trail.log(profile, "press", "pressed")
    return run_id


def kept(run_id=RUN):
    """A packed run waiting to be sent."""
    log_id, body = log_upload.pack([line("press", "pressed", run_id=run_id)])
    assert log_upload._keep(log_id, body)
    return log_id


def write(folder, name, lines):
    folder.mkdir(parents=True, exist_ok=True)
    text = "".join(
        (one if isinstance(one, str) else json.dumps(one, ensure_ascii=False)) + "\n"
        for one in lines
    )
    (folder / name).write_text(text, encoding="utf-8")


# --- the body ----------------------------------------------------------------------


def test_a_run_without_lines_or_from_an_older_version_is_not_packed():
    assert log_upload.pack([]) is None
    # Eight characters: the platform takes no id that short.
    assert log_upload.pack([line("press", "pressed", run_id="6a4cfae8")]) is None


def test_the_body_says_whose_run_it_was_and_carries_every_line():
    lines = [
        line("press", "pressed", trigger="retry"),
        line("watch", "stopped", trigger="retry", time="2026-12-04T09:02:30.500+08:00"),
    ]

    log_id, body = log_upload.pack(lines)

    assert log_id == RUN
    assert body["kind"] == "rpa_onboarding"
    assert body["client"]["name"] == "camoufox-profile-manager"
    assert body["client"]["version"] and body["client"]["os"] in ("macOS", "Windows", "Linux")
    assert (body["account"], body["trigger"]) == (EMAIL, "retry")
    assert body["started_at"] == "2026-12-04T09:00:00.000+08:00"
    assert body["finished_at"] == "2026-12-04T09:02:30.500+08:00"
    assert body["lines"] == lines


def test_a_run_without_an_address_names_no_account():
    _log_id, body = log_upload.pack([line("press", "pressed", email="")])

    assert "account" not in body


def test_each_system_is_listed_with_its_order_and_its_result():
    lines = [
        line(
            "press",
            "systems_chosen",
            systems=[
                {"code": "iwz", "name": "ClaudeGateway"},
                {"code": "oneday"},
                {"code": "luban"},
                {"code": "later"},
            ],
        ),
        line("apply_order", "got_order", system="iwz", order_no="IWZ-1"),
        # A result that came is in `settle`/`result`; one that never came, in `record`/`written`.
        line("settle", "result", system="iwz", order_no="IWZ-1", record="done"),
        line("apply_order", "got_order", system="oneday", order_no="ODAY-1"),
        line("record", "written", system="oneday", result="failed", reason="rpa_link_refused"),
        line("apply_order", "got_order", system="luban", order_no="LUBAN-1"),
    ]

    _log_id, body = log_upload.pack(lines)

    assert body["systems"] == [
        {"system": "iwz", "order_no": "IWZ-1", "result": "done", "reason": None},
        {
            "system": "oneday",
            "order_no": "ODAY-1",
            "result": "failed",
            "reason": "rpa_link_refused",
        },
        # An order was taken and nothing came of it; and one that was never begun.
        {"system": "luban", "order_no": "LUBAN-1", "result": None, "reason": None},
        {"system": "later", "order_no": None, "result": None, "reason": None},
    ]
    assert (body["result"], body["reason"]) == ("failed", "oneday")


def test_a_system_that_succeeds_at_a_second_try_is_listed_as_it_ended():
    lines = [
        line("apply_order", "got_order", system="iwz", order_no="IWZ-1"),
        line(
            "settle",
            "result",
            system="iwz",
            order_no="IWZ-1",
            record="failed",
            platform_reason="该账号已存在",
        ),
        line("apply_order", "got_order", system="iwz", order_no="IWZ-2"),
        line("settle", "result", system="iwz", order_no="IWZ-2", record="done"),
    ]

    _log_id, body = log_upload.pack(lines)

    assert body["systems"] == [
        {"system": "iwz", "order_no": "IWZ-2", "result": "done", "reason": None}
    ]
    assert body["result"] == "done" and "reason" not in body


def settled(system, record):
    return line("settle", "result", system=system, record=record)


@pytest.mark.parametrize(
    "lines, more, result, reason",
    [
        # The queue's own words, whatever the systems came to.
        (
            [
                settled("iwz", "done"),
                line("queue", "row_finished", result="timeout", reason="rpa_row_timeout"),
            ],
            {},
            "timeout",
            "rpa_row_timeout",
        ),
        ([settled("iwz", "done"), settled("oneday", "failed")], {}, "failed", "oneday"),
        ([settled("iwz", "unknown"), settled("oneday", "done")], {}, "unknown", "iwz"),
        (
            [settled("iwz", "unknown"), settled("oneday", "failed")],
            {},
            "failed",
            "oneday",
        ),
        ([settled("iwz", "done"), settled("oneday", "done")], {}, "done", None),
        # A system without a result: the run was not seen through.
        (
            [settled("iwz", "done"), line("apply_order", "got_order", system="oneday")],
            {},
            "stopped",
            None,
        ),
        (
            [line("press", "pressed"), line("press", "refused", reason="rpa_sso_password_missing")],
            {"ended_by": "press_ended"},
            "stopped",
            "rpa_sso_password_missing",
        ),
        (
            [line("press", "pressed"), line("launch", "failed", reason="rpa_browser_failed")],
            {"ended_by": "press_ended"},
            "stopped",
            "rpa_browser_failed",
        ),
        ([line("press", "skipped", reason="rpa_no_systems")], {}, "stopped", "rpa_no_systems"),
        ([line("press", "pressed")], {"recovered": True}, "stopped", "interrupted"),
        ([line("press", "pressed")], {"ended_by": "app_closed"}, "stopped", "app_closed"),
        ([line("press", "pressed")], {"ended_by": "pressed_again"}, "stopped", "pressed_again"),
        ([line("press", "pressed")], {"ended_by": "watch_stopped"}, "stopped", None),
    ],
)
def test_the_result_of_a_run_and_why(lines, more, result, reason):
    _log_id, body = log_upload.pack(lines, **more)

    assert (body["result"], body.get("reason")) == (result, reason)


def test_what_is_too_long_for_the_platform_is_cut():
    lines = [
        line("record", "written", system="s" * 90, result="failed", reason="x" * 900),
        line("queue", "row_finished", result="failed", reason="y" * 900),
    ]

    _log_id, body = log_upload.pack(lines)

    assert body["reason"] == "y" * 500
    (system,) = body["systems"]
    assert system["system"] == "s" * 64 and system["reason"] == "x" * 500


def size_of(body):
    """How many bytes the body is as it is sent."""
    return len(log_upload._dump(body).encode("utf-8"))


def test_a_body_too_large_loses_the_lines_between_its_first_and_its_last():
    lines = [line("watch", "tick", n=n, text="长" * 300) for n in range(1500)]
    assert size_of({"lines": lines}) > 1_000_000

    _log_id, body = log_upload.pack(lines)

    packed = body["lines"]
    assert size_of(body) <= log_upload.MAX_BYTES
    assert packed[:500] == lines[:500] and packed[-1] == lines[-1]
    note = packed[500]
    assert (note["step"], note["event"], note["level"]) == ("upload", "lines_dropped", "WARNING")
    assert note["dropped"] == 1500 - (len(packed) - 1) > 0
    assert note["run_id"] == RUN and note["time"] == lines[499]["time"]
    # What follows the note is the end of the run, with nothing left out of it.
    assert packed[501:] == lines[-(len(packed) - 501) :]


def test_lines_too_large_for_even_the_first_of_them_are_let_go_from_the_end():
    lines = [line("watch", "tick", n=n, text="x" * 200_000) for n in range(10)]

    _log_id, body = log_upload.pack(lines)

    assert size_of(body) <= log_upload.MAX_BYTES
    assert body["lines"][:-1] == lines[: len(body["lines"]) - 1]
    assert body["lines"][-1]["event"] == "lines_dropped"
    assert body["lines"][-1]["dropped"] == 10 - (len(body["lines"]) - 1)


def test_a_run_of_more_lines_than_the_platform_takes_keeps_its_first_and_its_last():
    lines = [
        {"time": "2026-12-04T09:00:00.000+08:00", "run_id": RUN, "step": "w", "event": "t", "n": n}
        for n in range(5000)
    ]

    _log_id, body = log_upload.pack(lines, dropped=7)

    packed = body["lines"]
    assert len(packed) == 4501
    assert packed[:500] == lines[:500] and packed[501:] == lines[-4000:]
    # What was let go while it ran, and what is let go now.
    assert packed[500]["dropped"] == 507


def test_a_run_read_back_from_the_file_says_so_in_its_last_line():
    lines = [line("press", "pressed"), line("launch", "launched")]

    _log_id, body = log_upload.pack(lines, recovered=True)

    assert body["lines"][:2] == lines
    last = body["lines"][2]
    assert (last["step"], last["event"], last["run_id"]) == ("upload", "recovered", RUN)
    # The run ended with its own last line, not with the note.
    assert body["finished_at"] == lines[1]["time"]


# --- when a run is over ---------------------------------------------------------------


async def test_a_press_is_uploaded_once_its_browser_is_closed(running, remote):
    onboarding = watch.Onboarding(running)
    run_id = pressed()
    context = Context(Tab())
    running.browser_sessions.run("p18", context)
    onboarding.watch("p18", EMAIL, [GATEWAY], OPERATOR)

    context.close()
    # Written after the watching stopped, as the browser's closing is.
    trail.log("p18", "close", "browser_closed")
    await until(lambda: run_id in remote.client_logs)

    body = remote.client_logs[run_id]
    events = [(one["step"], one["event"]) for one in body["lines"]]
    assert events[:2] == [("press", "pressed"), ("watch", "started")]
    assert events[-2:] == [("watch", "stopped"), ("close", "browser_closed")]
    assert (body["account"], body["trigger"], body["result"]) == (EMAIL, "onboard", "stopped")
    assert {one["run_id"] for one in body["lines"]} == {run_id}
    assert len(remote.client_log_requests) == 1
    (row,) = rows(running)
    assert (row["log_id"], row["state"], row["body"]) == (run_id, "uploaded", None)


async def test_a_queue_row_is_not_over_when_its_browser_is_no_longer_watched(quiet):
    onboarding = watch.Onboarding(quiet)
    run_id = pressed(trigger="auto")
    context = Context(Tab())
    quiet.browser_sessions.run("p18", context)
    onboarding.watch("p18", EMAIL, [GATEWAY], OPERATOR)

    context.close()

    # Its result is the queue's to say, a moment later.
    assert log_upload._settling == {}
    log_upload.finish("p18", "row_finished")
    assert list(log_upload._settling) == [run_id]


async def test_a_press_that_goes_on_in_a_new_browser_is_not_over(quiet):
    onboarding = watch.Onboarding(quiet)
    pressed()
    quiet.browser_sessions.run("p18", Context(Tab()))
    onboarding.watch("p18", EMAIL, [GATEWAY], OPERATOR)

    second = pressed()
    quiet.browser_sessions.run("p18", Context(Tab()))
    onboarding.watch("p18", EMAIL, [GATEWAY], OPERATOR)

    assert log_upload._settling == {}
    assert trail.run_of("p18").run_id == second and not trail.run_of("p18").taken


async def test_telling_of_the_same_run_twice_keeps_it_once(quiet):
    run_id = pressed()

    log_upload.finish("p18", "watch_stopped")
    log_upload.finish("p18", "watch_stopped")
    assert list(log_upload._settling) == [run_id] and rows(quiet) == []

    log_upload.finish("p18", now=True)
    log_upload.finish("p18", now=True)
    assert log_upload._settling == {}
    assert [row["log_id"] for row in rows(quiet)] == [run_id]


async def test_pressing_again_keeps_the_run_before_at_once(quiet):
    first = pressed()

    second = pressed()

    (row,) = rows(quiet)
    body = json.loads(row["body"])
    assert (row["log_id"], row["state"]) == (first, "pending") and first != second
    assert (body["result"], body["reason"]) == ("stopped", "pressed_again")
    # The new run is its own, and still open.
    assert not trail.run_of("p18").taken


async def test_a_run_pressed_again_while_it_waits_is_kept_as_it_ended(quiet):
    first = pressed()
    log_upload.finish("p18", "watch_stopped")

    pressed()

    (row,) = rows(quiet)
    assert row["log_id"] == first and "reason" not in json.loads(row["body"])
    assert log_upload._settling == {}


async def test_nothing_is_taken_before_the_uploads_are_started(manager, remote, folder):
    pressed()

    log_upload.finish("p18", "watch_stopped")
    pressed()

    assert log_upload._settling == {} and rows(manager) == []


async def test_finish_never_raises(quiet, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(log_upload, "_end", broken)
    pressed()

    assert log_upload.finish("p18", "watch_stopped") is None


def auto_runner(results):
    async def runner(_manager, profile_id, email):
        trail.begin(profile_id, "", email, "auto")
        trail.log(profile_id, "queue", "row_started")
        await asyncio.sleep(0.02)
        return results.get(profile_id, ("done", None))

    return runner


async def test_a_queue_row_is_uploaded_with_the_queue_s_own_result(running, remote):
    queue = oq.OnboardingQueue(running, auto_runner({"p2": ("timeout", "rpa_row_timeout")}))

    await queue.start([("p1", "a@x.test"), ("p2", "b@x.test")])
    await queue._task
    await until(lambda: len(remote.client_logs) == 2)

    by_account = {body["account"]: body for body in remote.client_logs.values()}
    first, second = by_account["a@x.test"], by_account["b@x.test"]
    assert (first["trigger"], first["result"], first.get("reason")) == ("auto", "done", None)
    assert (second["result"], second["reason"]) == ("timeout", "rpa_row_timeout")
    assert [(one["step"], one["event"]) for one in second["lines"]] == [
        ("queue", "row_started"),
        ("queue", "row_finished"),
    ]


# --- what waits, and sending it -------------------------------------------------------


async def test_a_log_is_sent_with_the_key_in_its_header_and_then_emptied(quiet, remote, clock):
    kept()

    assert await log_upload._send_one() is True
    assert await log_upload._send_one() is False

    ((log_id, request),) = remote.client_log_requests
    assert log_id == RUN and request.method == "PUT"
    assert str(request.url) == f"{URL}/api/client-logs/{RUN}"
    assert request.headers["x-api-key"] == KEY
    assert request.headers["content-length"] == str(len(request.content))
    assert request.headers["content-type"] == "application/json"
    assert KEY.encode() not in request.content
    assert remote.client_logs[RUN]["lines"][0]["event"] == "pressed"
    (row,) = rows(quiet)
    assert (row["state"], row["body"], row["attempts"]) == ("uploaded", None, 0)
    assert row["finished_at"] == clock.now.isoformat()


async def test_a_log_the_platform_already_has_counts_as_uploaded(quiet, remote, clock):
    kept()
    # An earlier try got through, and its answer was lost on the way back.
    remote.client_logs[RUN] = {"lines": []}

    await log_upload._send_one()

    (row,) = rows(quiet)
    assert (row["state"], row["body"]) == ("uploaded", None)


async def test_the_same_run_is_kept_once(quiet):
    kept()

    log_id, body = log_upload.pack([line("press", "pressed"), line("launch", "launched")])

    assert log_upload._keep(log_id, body) is False
    (row,) = rows(quiet)
    assert len(json.loads(row["body"])["lines"]) == 1


async def test_a_platform_that_cannot_be_reached_is_tried_again_ever_later(quiet, remote, clock):
    kept()
    remote.down = True
    waits = []

    for _ in range(5):
        assert await log_upload._send_one() is True
        (row,) = rows(quiet)
        due = datetime.fromisoformat(row["next_try_at"])
        waits.append(int((due - clock.now).total_seconds()))
        # Not before its time.
        clock.forward(seconds=waits[-1] - 1)
        assert await log_upload._send_one() is False
        clock.forward(seconds=1)

    assert waits == [60, 300, 900, 3600, 3600]
    (row,) = rows(quiet)
    assert (row["state"], row["attempts"], row["last_error"]) == ("pending", 5, "0")
    assert row["body"] is not None

    remote.down = False
    await log_upload._send_one()
    assert rows(quiet)[0]["state"] == "uploaded"


@pytest.mark.parametrize(
    "refusal, said",
    [
        ((503, "CLIENT_LOG_STORE_UNAVAILABLE", "x"), "503 CLIENT_LOG_STORE_UNAVAILABLE"),
        ((500, "INTERNAL", "x"), "500 INTERNAL"),
        ((429, "RATE_LIMITED", "x"), "429 RATE_LIMITED"),
        # Another conflict than the log being there already.
        ((409, "SOMETHING_ELSE", "x"), "409 SOMETHING_ELSE"),
    ],
)
async def test_an_answer_that_is_neither_yes_nor_no_is_tried_again(
    quiet, remote, clock, refusal, said
):
    kept()
    remote.refuse_client_log = refusal

    await log_upload._send_one()

    (row,) = rows(quiet)
    assert (row["state"], row["attempts"], row["last_error"]) == ("pending", 1, said)
    assert row["body"] is not None


@pytest.mark.parametrize(
    "refusal, said",
    [
        ((422, "FLOW_INPUT_INVALID", "x"), "422 FLOW_INPUT_INVALID"),
        ((413, "REQUEST_TOO_LARGE", "x"), "413 REQUEST_TOO_LARGE"),
    ],
)
async def test_a_log_the_platform_will_never_take_is_given_up(quiet, remote, clock, refusal, said):
    kept()
    remote.refuse_client_log = refusal

    await log_upload._send_one()
    assert await log_upload._send_one() is False

    (row,) = rows(quiet)
    assert (row["state"], row["body"], row["last_error"]) == ("abandoned", None, said)
    assert len(remote.client_log_requests) == 1


async def test_a_platform_without_the_route_is_left_alone_for_an_hour(quiet, remote, clock):
    kept("aaaaaaaaaaaaaaaa")
    clock.forward(seconds=1)
    kept("bbbbbbbbbbbbbbbb")
    remote.takes_client_logs = False

    assert await log_upload._send_one() is True
    assert await log_upload._send_one() is False
    clock.forward(minutes=59)
    assert await log_upload._send_one() is False

    # One request, and neither log counts a try for it.
    assert len(remote.client_log_requests) == 1
    assert [(row["state"], row["attempts"]) for row in rows(quiet)] == [("pending", 0)] * 2

    # The platform is upgraded: the logs go up on their own, the older first.
    remote.takes_client_logs = True
    clock.forward(minutes=2)
    while await log_upload._send_one():
        pass
    assert [row["state"] for row in rows(quiet)] == ["uploaded", "uploaded"]
    assert list(remote.client_logs) == ["aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"]


async def test_a_refused_key_holds_everything_until_the_connection_is_accepted_again(
    quiet, remote, clock
):
    kept()
    remote.disabled.add(KEY)
    store = RpaStore(quiet.storage)

    assert await log_upload._send_one() is True
    assert await log_upload._send_one() is False

    assert uploads(remote) == 1
    assert [(row["state"], row["attempts"]) for row in rows(quiet)] == [("pending", 0)]
    # The page's connection is not touched by an upload.
    assert store.saved().refused_at is None

    remote.disabled.clear()
    store.accepted("Desk one")
    assert await log_upload._send_one() is True
    assert rows(quiet)[0]["state"] == "uploaded"


async def test_a_refused_key_is_tried_again_after_an_hour(quiet, remote, clock):
    kept()
    remote.disabled.add(KEY)
    await log_upload._send_one()

    clock.forward(minutes=59)
    assert await log_upload._send_one() is False
    clock.forward(minutes=2)
    assert await log_upload._send_one() is True

    assert uploads(remote) == 2


async def test_nothing_is_sent_while_the_connection_is_refused_or_missing(quiet, remote, clock):
    kept()
    store = RpaStore(quiet.storage)

    store.refused()
    assert await log_upload._send_one() is False

    with quiet.storage.db._connection as connection:
        connection.execute("DELETE FROM rpa_onboarding_connection")
    assert await log_upload._send_one() is False

    assert remote.asked == []
    assert rows(quiet)[0]["state"] == "pending"


async def test_a_log_that_could_not_be_sent_for_a_week_is_given_up(quiet, remote, clock):
    kept()
    remote.down = True
    await log_upload._send_one()

    clock.forward(days=7)
    assert await log_upload._send_one() is False

    (row,) = rows(quiet)
    assert (row["state"], row["body"], row["last_error"]) == ("abandoned", None, "expired")
    assert uploads(remote) == 1


async def test_the_application_log_names_a_log_by_its_id_alone(quiet, remote, clock):
    said: list[str] = []
    sink = logger.add(lambda message: said.append(str(message)), level="DEBUG")
    try:
        kept("aaaaaaaaaaaaaaaa")
        remote.down = True
        await log_upload._send_one()
        remote.down = False
        clock.forward(hours=1)
        await log_upload._send_one()
        kept("bbbbbbbbbbbbbbbb")
        remote.refuse_client_log = (422, "FLOW_INPUT_INVALID", "x")
        await log_upload._send_one()
    finally:
        logger.remove(sink)

    written = "".join(said)
    assert "aaaaaaaaaaaaaaaa" in written and "bbbbbbbbbbbbbbbb" in written
    assert EMAIL not in written and "pressed" not in written and KEY not in written


@pytest.mark.parametrize(
    "answer, expected",
    [
        (httpx.Response(201, json={"log_id": RUN}), (201, None)),
        (rpa.refusal(409, "CLIENT_LOG_EXISTS", "x"), (409, "CLIENT_LOG_EXISTS")),
        (httpx.Response(502, text="<html>Bad Gateway</html>"), (502, None)),
        (httpx.Response(404, json={"detail": "Not Found"}), (404, None)),
    ],
)
async def test_the_platform_s_answer_is_its_status_and_its_code(remote, answer, expected):
    remote.answer = answer

    assert await platform.put_client_log(URL, KEY, RUN, b"{}") == expected


async def test_a_platform_that_cannot_be_reached_is_no_error(remote):
    remote.down = True

    assert await platform.put_client_log(URL, KEY, RUN, b"{}") == (0, None)


# --- starting and closing -------------------------------------------------------------

CUT, DONE, OLD = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb", "6a4cfae8"


def cut_short(folder):
    """The files a forced quit leaves: a run across both, one dealt with, an older one."""
    write(
        folder,
        f"{trail.FILE_NAME}.2026-12-03",
        [line("press", "pressed", run_id=CUT), line("press", "pressed", run_id=OLD)],
    )
    write(
        folder,
        trail.FILE_NAME,
        [
            line("apply_order", "got_order", run_id=CUT, system="iwz", order_no="IWZ-1"),
            # Cut off as it was being written.
            '{"time": "2026-12-04T09:0',
            line("press", "pressed", run_id=DONE),
            {"time": "2026-12-04T09:00:00.000+08:00", "step": "visit", "event": "no_run"},
        ],
    )


async def test_a_run_cut_short_is_sent_from_the_files_when_the_desktop_app_starts(
    manager, remote, folder, monkeypatch
):
    monkeypatch.setattr(log_upload, "single_instance", True)
    cut_short(folder)
    put_row(manager, DONE, "uploaded")

    await log_upload.start(manager, folder)
    await until(lambda: CUT in remote.client_logs)
    await log_upload.stop()

    body = remote.client_logs[CUT]
    # Its lines from both files, in order, then the note.
    assert [(one["step"], one["event"]) for one in body["lines"]] == [
        ("press", "pressed"),
        ("apply_order", "got_order"),
        ("upload", "recovered"),
    ]
    assert (body["result"], body["reason"]) == ("stopped", "interrupted")
    assert body["systems"] == [
        {"system": "iwz", "order_no": "IWZ-1", "result": None, "reason": None}
    ]
    # Neither the run dealt with before nor the one of an older version.
    assert list(remote.client_logs) == [CUT]

    # Another start sends nothing again.
    await log_upload.start(manager, folder)
    await asyncio.sleep(0.05)
    await log_upload.stop()
    assert len(remote.client_log_requests) == 1
    assert {row["log_id"]: row["state"] for row in rows(manager)} == {
        CUT: "uploaded",
        DONE: "uploaded",
    }


async def test_only_the_desktop_app_takes_a_run_from_the_files(manager, remote, folder):
    cut_short(folder)
    put_row(manager, "cccccccccccccccc", "uploaded")

    await log_upload.start(manager, folder)
    await asyncio.sleep(0.05)
    await log_upload.stop()

    # Another process may be in the middle of that run. What is dealt with is tidied all the same.
    assert remote.client_log_requests == [] and rows(manager) == []


async def test_a_row_stays_for_as_long_as_its_run_is_in_the_files(manager, remote, folder):
    write(folder, trail.FILE_NAME, [line("press", "pressed", run_id=DONE)])
    put_row(manager, DONE, "uploaded")
    put_row(manager, "cccccccccccccccc", "uploaded")
    put_row(manager, "dddddddddddddddd", "abandoned")
    put_row(manager, "eeeeeeeeeeeeeeee", "pending", body='{"lines": [{}]}')
    RpaStore(manager.storage).refused()

    await log_upload.start(manager, folder)
    await log_upload.stop()

    # A log still to be sent is never dropped, whatever the files have.
    assert {row["log_id"] for row in rows(manager)} == {DONE, "eeeeeeeeeeeeeeee"}


async def test_files_that_cannot_be_read_do_not_stop_the_start(
    manager, remote, folder, monkeypatch
):
    def unreadable(_folder):
        raise PermissionError("no")

    monkeypatch.setattr(log_upload, "_read_runs", unreadable)
    monkeypatch.setattr(log_upload, "single_instance", True)
    put_row(manager, "cccccccccccccccc", "uploaded")
    kept_before = "dddddddddddddddd"
    put_row(manager, kept_before, "pending", body=json.dumps({"lines": [line("press", "x")]}))

    await log_upload.start(manager, folder)
    await until(lambda: kept_before in remote.client_logs)
    await log_upload.stop()

    # Nothing is tidied on a guess, and what waited is sent.
    assert {row["log_id"] for row in rows(manager)} == {"cccccccccccccccc", kept_before}


async def test_closing_keeps_every_open_run_and_sends_nothing(running, remote, monkeypatch):
    monkeypatch.setattr(log_upload, "SETTLE_SECONDS", 5.0)
    waiting = pressed("p1", email="a@x.test")
    log_upload.finish("p1", "watch_stopped")
    unfinished = pressed("p2", email="b@x.test")

    await log_upload.stop()

    bodies = {row["log_id"]: json.loads(row["body"]) for row in rows(running)}
    assert set(bodies) == {waiting, unfinished}
    assert bodies[waiting].get("reason") is None
    assert (bodies[unfinished]["result"], bodies[unfinished]["reason"]) == ("stopped", "app_closed")
    assert {row["state"] for row in rows(running)} == {"pending"}
    assert remote.asked == []
    assert log_upload._settling == {} and log_upload._task is None


async def test_what_was_kept_on_closing_is_sent_at_the_next_start(running, remote, folder):
    run_id = pressed()
    await log_upload.stop()
    assert remote.asked == []

    await log_upload.start(running, folder)
    await until(lambda: run_id in remote.client_logs)


# --- an onboarding is not slowed down -------------------------------------------------


async def test_an_upload_that_is_never_answered_holds_no_row_back(running, remote, monkeypatch):
    held: list[httpx.Request] = []

    async def never(request):
        if request.method == "PUT":
            held.append(request)
            await asyncio.Event().wait()
        return remote.handle(request)

    monkeypatch.setattr(platform, "transport", httpx.MockTransport(never))
    queue = oq.OnboardingQueue(running, auto_runner({"p2": ("failed", "rpa_link_refused")}))

    await queue.start([("p1", "a@x.test"), ("p2", "b@x.test"), ("p3", "c@x.test")])
    await asyncio.wait_for(queue._task, 2)
    await until(lambda: held)
    await until(lambda: len(rows(running)) == 3)

    status = queue.status()
    assert status["state"] == "done"
    assert [(row["state"], row["reason"]) for row in status["rows"]] == [
        ("done", None),
        ("failed", "rpa_link_refused"),
        ("done", None),
    ]
    # One log at a time: the others wait behind the one that hangs.
    assert len(held) == 1
    assert [row["state"] for row in rows(running)] == ["pending"] * 3


async def test_the_queue_does_not_wait_for_a_run_to_be_packed(running, remote, monkeypatch):
    monkeypatch.setattr(log_upload, "SETTLE_SECONDS", 5.0)
    queue = oq.OnboardingQueue(running, auto_runner({}))
    began = time.monotonic()

    await queue.start([("p1", "a@x.test"), ("p2", "b@x.test")])
    await queue._task

    assert time.monotonic() - began < 1.0
    assert queue.status()["state"] == "done"
    # Both rows are over and wait their five seconds on their own.
    assert len(log_upload._settling) == 2 and remote.asked == []


async def test_a_log_that_cannot_be_kept_changes_nothing_of_the_onboarding(
    running, remote, monkeypatch
):
    def full(*_args, **_kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(log_upload, "_keep", full)
    queue = oq.OnboardingQueue(running, auto_runner({}))

    await queue.start([("p1", "a@x.test")])
    await queue._task
    await until(lambda: trail.run_of("p1").taken)

    assert [row["state"] for row in queue.status()["rows"]] == ["done"]
    assert rows(running) == [] and remote.asked == []
