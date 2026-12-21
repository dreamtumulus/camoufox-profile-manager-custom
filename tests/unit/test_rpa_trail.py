"""The onboarding trail: one JSON line per thing that happens after Onboard is pressed."""

import json
import logging.handlers

import pytest

from camoufox_pm.core.rpa_onboarding import trail
from tests.support.rpa import KEY
from tests.unit.test_rpa_watch import (  # noqa: F401 - fixtures used by name
    authorized,
    handed_over,
    link_opened,
    manager,
    onboarding,
    remote,
)


@pytest.fixture
def written(tmp_path):
    """The trail, opened in a folder of its own; read back line by line."""
    path = trail.open_in(tmp_path)

    def lines() -> list[dict]:
        for handler in logging.getLogger("camoufox_pm.rpa_onboarding.trail").handlers:
            handler.flush()
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    lines.path = path  # type: ignore[attr-defined]
    yield lines
    trail.close()
    trail._runs.clear()


def test_a_line_says_which_press_which_account_and_what_happened(written):
    run_id = trail.begin("p18", "UK 18", "user18@example.com", "onboard")
    trail.next_round("p18")

    trail.log("p18", "apply_order", "got_order", system="iwz", order_no="IWZ-1", ms=12)

    (line,) = written()
    assert line["run_id"] == run_id and line["trigger"] == "onboard" and line["round"] == 1
    assert (line["profile"], line["name"], line["email"]) == ("p18", "UK 18", "user18@example.com")
    assert (line["step"], line["event"], line["system"], line["order_no"], line["ms"]) == (
        "apply_order",
        "got_order",
        "iwz",
        "IWZ-1",
        12,
    )
    assert line["level"] == "INFO"
    # Local time to the millisecond, with its offset: 2026-12-01T21:30:05.123+08:00.
    assert len(line["time"]) == 29 and line["time"][10] == "T" and line["time"][23] in "+-"


def test_a_new_press_is_a_new_run(written):
    first = trail.begin("p18", "UK 18", "a@example.com", "onboard")
    second = trail.begin("p18", "UK 18", "a@example.com", "retry")
    trail.log("p18", "press", "pressed")

    (line,) = written()
    assert first != second and line["run_id"] == second and line["trigger"] == "retry"


def test_an_address_is_written_without_its_query_and_secrets_are_never_written(written):
    trail.begin("p18", "UK 18", "a@example.com", "onboard")

    trail.log(
        "p18",
        "navigate",
        "went_to",
        url="https://platform.claude.com/oauth/code/callback?code=SECRET&state=s#frag",
        link="https://claude.ai/oauth/authorize?state=SECRET",
        code="SECRET#state",
        key=KEY,
        password="SECRET",
    )

    text = written.path.read_text(encoding="utf-8")
    assert "SECRET" not in text and KEY not in text
    (line,) = written()
    assert line["url"] == "https://platform.claude.com/oauth/code/callback"
    assert not {"link", "code", "key", "password"} & set(line)


def test_without_a_profile_only_code_acting_for_one_writes(written):
    trail.begin("p18", "UK 18", "a@example.com", "onboard")

    trail.log(None, "sign_in", "email_entered")
    with trail.acting("p18"):
        trail.log(None, "sign_in", "sso_pressed")

    assert [(line["profile"], line["event"]) for line in written()] == [("p18", "sso_pressed")]


def test_an_error_is_written_by_its_type_and_where_it_went_never_its_message(written):
    trail.begin("p18", "UK 18", "a@example.com", "onboard")

    def deep():
        raise RuntimeError("https://claude.ai/oauth/authorize?state=SECRET")

    try:
        deep()
    except RuntimeError as exc:
        trail.error("p18", "submit_code", "failed_unexpectedly", exc)

    text = written.path.read_text(encoding="utf-8")
    assert "SECRET" not in text
    (line,) = written()
    assert line["level"] == "WARNING" and line["error"] == "RuntimeError"
    assert line["trace"][-1].startswith("test_rpa_trail.py:") and line["trace"][-1].endswith(
        " deep"
    )


def test_a_new_file_each_midnight_and_only_the_day_before_is_kept(written):
    handler = trail._handler
    assert isinstance(handler, logging.handlers.TimedRotatingFileHandler)
    assert handler.when == "MIDNIGHT" and handler.backupCount == 1
    assert written.path.name == "rpa-onboarding.log"


def test_nothing_is_written_before_the_trail_is_opened(tmp_path):
    trail.begin("p18", "UK 18", "a@example.com", "onboard")
    trail.log("p18", "press", "pressed")
    trail._runs.clear()

    assert list(tmp_path.iterdir()) == []


async def test_an_onboarding_leaves_its_whole_way_on_the_trail_and_no_credential(
    written,
    onboarding,  # noqa: F811 - the imported fixture, by name
    manager,  # noqa: F811
    remote,  # noqa: F811
):
    trail.begin("p18", "UK 18", "user18@example.com", "onboard")
    watching, link_tab = await link_opened(onboarding)
    (number,) = remote.orders
    await authorized(remote, link_tab)
    link_tab.press()
    await handed_over(onboarding)
    assert watching.progress["iwz"].state == "onboarded"

    lines = written()
    seen = [(line["step"], line["event"]) for line in lines]
    for expected in [
        ("passage", "on_sign_in"),
        ("passage", "login_to_onboarding"),
        ("round", "begun"),
        ("platform", "answered"),
        ("apply_order", "got_order"),
        ("get_auth_link", "link"),
        ("open_link", "opened"),
        ("link_tab", "code_page_reached"),
        ("copy_listener", "press_counted"),
        ("submit_code", "code_read"),
        ("submit_code", "platform_answered"),
        ("settle", "result"),
        ("close", "browser_closed"),
    ]:
        assert expected in seen, expected
    # One press: every line is of the same run, for the same account.
    assert {line["run_id"] for line in lines} == {lines[0]["run_id"]}
    assert {line["email"] for line in lines} == {"user18@example.com"}
    settled = next(line for line in lines if line["step"] == "settle")
    assert (settled["result"], settled["order_no"]) == ("succeeded", number)
    # Neither the link, nor the code, nor the key, nor any address's query.
    text = written.path.read_text(encoding="utf-8")
    assert remote.links[number] not in text
    assert remote.code_for(number) not in text
    assert KEY not in text
    assert all("?" not in line.get("url", "") for line in lines)


# --- a run keeps its own lines, to be uploaded once it is over -----------------------


def test_a_run_s_id_is_one_the_platform_takes(written):
    run_id = trail.begin("p18", "UK 18", "user18@example.com", "onboard")

    # Sixteen characters at least, of letters and digits: it names the uploaded log.
    assert len(run_id) == 16 and set(run_id) <= set("0123456789abcdef")


def test_a_run_keeps_its_lines_as_the_file_has_them(written):
    trail.begin("p18", "UK 18", "user18@example.com", "onboard")
    trail.log("p18", "press", "pressed", automation=True)
    trail.log("p18", "apply_order", "got_order", system="iwz", order_no="IWZ-1", code="4/0Ab")
    trail.log("p19", "press", "pressed")

    run = trail.run_of("p18")
    kept, dropped = run.take()

    # Word for word what was written, so nothing that is kept from the file is in them.
    in_file = written.path.read_text(encoding="utf-8").splitlines()
    assert kept == in_file[:2] and dropped == 0
    assert "4/0Ab" not in "".join(kept)
    # A line for an account that no press began belongs to no run.
    assert trail.run_of("p19") is None


def test_a_run_that_was_taken_keeps_nothing_more(written):
    trail.begin("p18", "UK 18", "user18@example.com", "onboard")
    trail.log("p18", "press", "pressed")
    run = trail.run_of("p18")
    assert trail.open_runs() == [run]

    run.take()
    trail.log("p18", "close", "browser_closed")

    assert run.take() == ([], 0) and trail.open_runs() == []
    # It is still written to the file.
    assert len(written()) == 2


def test_a_very_long_run_keeps_its_first_lines_and_its_last(written):
    trail.begin("p18", "UK 18", "user18@example.com", "onboard")
    for n in range(trail.HEAD_LINES + trail.TAIL_LINES + 3):
        trail.log("p18", "watch", "tick", n=n)

    kept, dropped = trail.run_of("p18").take()

    numbers = [json.loads(line)["n"] for line in kept]
    assert dropped == 3 and len(kept) == trail.HEAD_LINES + trail.TAIL_LINES
    assert numbers[: trail.HEAD_LINES] == list(range(trail.HEAD_LINES))
    assert numbers[trail.HEAD_LINES] == trail.HEAD_LINES + 3 and numbers[-1] == 4502


def test_nothing_is_kept_while_the_trail_is_not_written():
    try:
        trail.begin("p18", "UK 18", "user18@example.com", "onboard")
        trail.log("p18", "press", "pressed")

        assert trail.run_of("p18").take() == ([], 0)
    finally:
        trail._runs.clear()


def test_a_new_press_tells_of_the_run_it_replaces(written, monkeypatch):
    replaced = []
    monkeypatch.setattr(trail, "on_replaced", replaced.append)
    first = trail.begin("p18", "UK 18", "user18@example.com", "onboard")
    before = trail.run_of("p18")

    second = trail.begin("p18", "UK 18", "user18@example.com", "retry")

    assert replaced == [before] and before.run_id == first != second
    # A run whose lines were taken already is not told of again.
    trail.run_of("p18").take()
    trail.begin("p18", "UK 18", "user18@example.com", "retry")
    assert replaced == [before]


def test_a_press_goes_on_when_what_is_told_of_the_run_before_fails(written, monkeypatch):
    def broken(_run):
        raise RuntimeError("no")

    monkeypatch.setattr(trail, "on_replaced", broken)
    trail.begin("p18", "UK 18", "user18@example.com", "onboard")

    second = trail.begin("p18", "UK 18", "user18@example.com", "onboard")

    assert trail.run_of("p18").run_id == second


@pytest.mark.parametrize("name", ["auth_link", "cookie", "authorization"])
def test_what_the_platform_would_take_out_of_a_line_is_never_written(written, name):
    trail.begin("p18", "UK 18", "user18@example.com", "onboard")

    trail.log("p18", "apply_order", "got_link", **{name: "secret-value", "system": "iwz"})

    (line,) = written()
    assert name not in line and line["system"] == "iwz"
