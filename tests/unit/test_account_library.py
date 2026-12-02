"""The account library's rules, which need neither a database nor a network.

Which emails are refused, which proxies a submission uses and where their
rotation starts, who gets which, where a new proxy stands in its group, which
real device preset comes next, and how often a failing proxy is asked again.
"""

import pytest

from camoufox_pm.core import proxy_check
from camoufox_pm.core.account_library import (
    EmailLine,
    LibraryError,
    ProxyLine,
    address,
    assign_proxies,
    group_name,
    masked,
    masked_line,
    next_preset,
    non_empty_lines,
    plan_check,
    proxy_key,
    proxy_orders,
    read_emails,
    read_options,
)
from camoufox_pm.core.models import BrowserSettings, ProxyConfig
from camoufox_pm.core.proxy_check import Finding, ProxyCheckResult, ProxyLocation


def proxy(host, user="u", password="p", kind="http", port=8000):
    return ProxyConfig(type=kind, server=f"{host}:{port}", username=user, password=password)


A, B, C, D = (proxy(f"192.0.2.{n}") for n in (1, 2, 3, 4))


def line(config):
    return f"{config.type.value}://{config.username}:{config.password}@{config.server}"


# --- emails -----------------------------------------------------------------------


def test_an_email_is_refused_when_malformed_already_in_the_group_or_a_repeat():
    lines = non_empty_lines(
        "emma@example.test\n\n  MIA@example.test\nyui@example.test\nEmma@example.test\nolivia@example\n"
    )
    # mia is in this group already; yui is only in another group, which is nobody's business here.
    emails = read_emails(lines, {"mia@example.test"})

    assert [(email.n, email.problem) for email in emails] == [
        (1, None),
        (2, {"kind": "in_group"}),
        (3, None),
        (4, {"kind": "repeated", "line": 1}),
        (5, {"kind": "invalid"}),
    ]
    assert emails[1].email == "MIA@example.test"


def test_emails_take_the_passing_proxies_in_order_and_begin_again():
    emails = read_emails(
        ["e1@x.test", "e2@x.test", "e3@x.test", "mia@x.test", "e5@x.test", "e1@x.test", "bad"]
        + ["e8@x.test"],
        {"mia@x.test"},
    )
    proxies = [(1, True), (2, False), (3, True), (4, False)]

    # A failed proxy has no turn, and an email that cannot be added takes none.
    assert assign_proxies(emails, proxies, 0) == {1: 1, 2: 3, 3: 1, 5: 3, 8: 1}
    # Starting at the third: 3, then round to 1.
    assert assign_proxies(emails, proxies, 2) == {1: 3, 2: 1, 3: 3, 5: 1, 8: 3}
    assert assign_proxies(emails, [(n, False) for n, _ in proxies], 0) == {}


# --- which proxies ----------------------------------------------------------------


def test_pasted_proxies_are_the_only_ones_used_from_the_first():
    plan = plan_check(
        [(1, A), (2, B)],
        proxy_key(A),
        [line(C), "ftp://192.0.2.9:21", line(C), "192.0.2.77:8000", line(B)],
    )

    assert plan.pasted and plan.start_at == 0
    assert [item.problem for item in plan.proxies] == [
        None,
        {"kind": "format"},
        {"kind": "repeated", "line": 1},
        None,
        None,
    ]
    # A line that cannot be used is not checked at all.
    assert [item.state for item in plan.proxies] == [
        "checking",
        "bad",
        "bad",
        "checking",
        "checking",
    ]
    # host:port alone is an http proxy.
    assert address(plan.proxies[3].config) == "http://192.0.2.77:8000"
    # One the group has already is that proxy: it keeps its place.
    assert [item.order for item in plan.proxies] == [None, None, None, None, 2]


def test_left_empty_the_groups_proxies_are_used_going_on_after_the_one_given_last():
    own = [(1, A), (2, B), (3, C), (4, D)]

    plan = plan_check(own, proxy_key(C), [])
    assert not plan.pasted
    assert [item.config for item in plan.proxies] == [A, B, C, D]
    assert [(item.n, item.order) for item in plan.proxies] == [(1, 1), (2, 2), (3, 3), (4, 4)]
    assert plan.start_at == 3
    # The last was the group's last: the next begins at its first.
    assert plan_check(own, proxy_key(D), []).start_at == 0
    # The one given last is no longer the group's: from the first.
    assert plan_check(own[:2], proxy_key(D), []).start_at == 0
    # A new group has none.
    assert plan_check([], None, []).proxies == []


def test_the_same_address_with_other_credentials_is_another_proxy():
    other = proxy("192.0.2.1", user="someone-else")

    plan = plan_check([(1, A)], proxy_key(A), [line(other), line(A)])

    assert [item.problem for item in plan.proxies] == [None, None]
    assert [item.order for item in plan.proxies] == [None, 1]


def test_a_new_proxy_that_passed_follows_the_groups_last_and_a_known_one_keeps_its_place():
    proxies = [
        ProxyLine(1, "", C, state="ok"),
        ProxyLine(2, "", B, order=2, state="ok"),
        ProxyLine(3, "", D, state="bad"),
        ProxyLine(4, "", A, state="ok"),
    ]

    # The group's proxies stand at 1 and 2. A failed proxy gets no place.
    assert proxy_orders(proxies, 2) == {1: 3, 2: 2, 4: 4}


# --- real device presets ----------------------------------------------------------


def test_presets_are_taken_from_the_top_and_begin_again_when_all_are_used():
    catalogue = ["macos:0", "macos:1", "macos:2"]
    uses: dict[str, int] = {}
    taken = []
    for _ in range(7):
        preset = next_preset(catalogue, uses)
        taken.append(preset)
        uses[preset] = uses.get(preset, 0) + 1

    assert taken == ["macos:0", "macos:1", "macos:2", "macos:0", "macos:1", "macos:2", "macos:0"]
    # One whose accounts were deleted is free again, and is the next taken.
    assert next_preset(catalogue, {"macos:0": 1, "macos:2": 1}) == "macos:1"
    # Another system's presets do not count.
    assert next_preset(catalogue, {"windows:0": 9}) == "macos:0"
    assert next_preset([], {}) is None


# --- what is typed ----------------------------------------------------------------


def test_options_are_checked_and_kept_in_one_form():
    options = read_options("macos", "preset", " ja-JP ,ja,, en ", "  ", "none")
    assert (options.os, options.source, options.languages) == ("macos", "preset", "ja-JP, ja, en")
    assert options.timezone is None and options.webrtc == "none"
    assert (
        read_options("linux", "fpgen", "en", "Europe/Berlin", "replace").timezone == "Europe/Berlin"
    )

    for bad in (
        ("solaris", "fpgen", "en", "", "replace"),
        ("windows", "random", "en", "", "replace"),
        ("windows", "fpgen", "", "", "replace"),
        ("windows", "fpgen", "en US", "", "replace"),
        ("windows", "fpgen", "en", "Mars/Olympus", "replace"),
        ("windows", "fpgen", "en", "", "sometimes"),
    ):
        with pytest.raises(LibraryError) as refused:
            read_options(*bad)
        assert refused.value.code == "account_options_invalid", bad


def test_a_group_name_is_trimmed_and_bounded():
    assert group_name("  美国01 ") == "美国01"
    for bad in ("", "   ", "x" * 65, "a\x00b"):
        with pytest.raises(LibraryError) as refused:
            group_name(bad)
        assert refused.value.code == "account_group_invalid"


def test_a_password_is_never_shown():
    secret = proxy("192.0.2.8", user="u1", password="pw-secret", kind="socks5", port=1080)

    assert address(secret) == "socks5://192.0.2.8:1080"
    assert masked(secret) == "socks5://u1:••••@192.0.2.8:1080"
    assert masked(proxy("192.0.2.8", user=None, password=None)) == "http://192.0.2.8:8000"
    assert masked(proxy("192.0.2.8", user="only-user", password=None)) == (
        "http://only-user@192.0.2.8:8000"
    )
    # A line that could not be read is masked as well.
    assert masked_line("ftp://u1:pw-secret@192.0.2.8:21") == "ftp://u1:••••@192.0.2.8:21"
    assert masked_line("192.0.2.1:8000:user:pw-secret") == "192.0.2.1:8000:user:••••"
    assert masked_line("192.0.2.1") == "192.0.2.1"


def test_an_email_line_starts_waiting_with_no_proxy():
    assert EmailLine(1, "e@x.test").state == "waiting"
    assert EmailLine(1, "e@x.test").proxy is None


# --- asking a failing proxy again -------------------------------------------------


@pytest.fixture
def rounds(monkeypatch):
    """Answer check() from a list, and note the waits between the rounds."""
    seen = {"asked": 0, "waits": [], "answers": []}

    async def check(proxy, settings, timeout=proxy_check.DEFAULT_TIMEOUT):
        seen["asked"] += 1
        return seen["answers"].pop(0)

    async def sleep(seconds):
        seen["waits"].append(seconds)

    monkeypatch.setattr(proxy_check, "check", check)
    monkeypatch.setattr(proxy_check.asyncio, "sleep", sleep)
    return seen


DOWN = ProxyCheckResult(reachable=False, error="The proxy did not answer in time.")
UP = ProxyCheckResult(reachable=True, latency_ms=42, location=ProxyLocation(ip="203.0.113.7"))


async def test_a_proxy_that_passes_is_asked_once(rounds):
    rounds["answers"] = [UP]
    began = []

    result = await proxy_check.check_with_retries(A, BrowserSettings(), on_round=began.append)

    assert result is UP and rounds["asked"] == 1 and rounds["waits"] == [] and began == [1]


async def test_a_failing_proxy_is_asked_three_rounds_five_seconds_apart(rounds):
    last = ProxyCheckResult(reachable=False, error="The proxy refused the connection.")
    rounds["answers"] = [DOWN, DOWN, last]
    began = []

    result = await proxy_check.check_with_retries(A, BrowserSettings(), on_round=began.append)

    # Only the last failure is reported, and nothing waits after it.
    assert result is last and began == [1, 2, 3] and rounds["waits"] == [5.0, 5.0]
    assert (proxy_check.CHECK_ROUNDS, proxy_check.CHECK_GAP) == (3, 5.0)


async def test_any_round_that_passes_is_the_answer(rounds):
    rounds["answers"] = [DOWN, UP, DOWN]

    result = await proxy_check.check_with_retries(A, BrowserSettings())

    assert result is UP and rounds["asked"] == 2 and rounds["waits"] == [5.0]


async def test_a_proxy_that_cannot_be_used_as_written_is_not_asked_again(rounds):
    unusable = ProxyCheckResult(
        reachable=False,
        error="SOCKS4 credentials are not supported.",
        findings=[Finding("error", "proxy", "SOCKS4 credentials are not supported.")],
    )
    rounds["answers"] = [unusable, UP]

    result = await proxy_check.check_with_retries(A, BrowserSettings())

    assert result is unusable and rounds["asked"] == 1 and rounds["waits"] == []


async def test_a_plain_check_still_asks_once(monkeypatch):
    asked = []

    async def resolve(proxy, timeout=proxy_check.DEFAULT_TIMEOUT):
        asked.append(proxy.server)
        raise ConnectionError("The proxy refused the connection.")

    monkeypatch.setattr(proxy_check, "resolve_exit_ip", resolve)

    result = await proxy_check.check(A, BrowserSettings())

    assert not result.reachable and asked == [A.server]
