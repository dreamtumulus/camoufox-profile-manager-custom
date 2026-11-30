"""Onboarding, step two: the addresses of a row's browser, and the links opened for it (no real browser)."""

import asyncio

import pytest

from camoufox_pm.api.principal import Principal
from camoufox_pm.core.database import StorageManager
from camoufox_pm.core.rpa_onboarding import watch
from camoufox_pm.core.rpa_onboarding.store import RpaStore
from tests.support import rpa
from tests.support.rpa import KEY, URL

LOGIN = "https://claude.ai/login"
ONBOARDING = "https://claude.ai/onboarding"
GATEWAY = watch.Target("iwz", "ClaudeGateway", "v1", {"system": "iwz", "kind": "account"}, {})
ONEDAY = watch.Target("oneday", "1DayAPI", "v1", {"system": "oneday", "kind": "account"}, {})
OPERATOR = Principal("session", "member", "operator")


class Listened:
    def __init__(self):
        self.handlers: dict[str, list] = {}

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    def fire(self, event, *arguments):
        for handler in list(self.handlers.get(event, [])):
            handler(*arguments)


class Frame:
    def __init__(self, url, parent=None):
        self.url, self.parent_frame = url, parent


class Tab(Listened):
    """A tab: going somewhere changes its address and tells whoever listens."""

    def __init__(self, url="about:blank"):
        super().__init__()
        self.url = url

    def go(self, url):
        self.url = url
        self.fire("framenavigated", Frame(url))

    def close(self):
        self.fire("close")


class Context(Listened):
    def __init__(self, *tabs):
        super().__init__()
        self.pages = list(tabs) or [Tab()]

    def open(self, url="about:blank"):
        tab = Tab(url)
        self.pages.append(tab)
        self.fire("page", tab)
        return tab


class Sessions:
    """The profiles' browsers: which run, and the links opened in them."""

    def __init__(self):
        self.active_sessions: dict = {}
        self.opened: list[tuple[str, str]] = []
        self.gone = False

    def run(self, profile_id, context):
        self.active_sessions[profile_id] = type("Session", (), {"context": context})()

    async def open_page(self, profile_id, url):
        if self.gone:
            return None
        self.opened.append((profile_id, url))
        return "tab"


@pytest.fixture
def remote(monkeypatch):
    monkeypatch.setattr(watch, "RETRY_EVERY", 0.01)
    return rpa.install(monkeypatch)


@pytest.fixture
async def manager(tmp_path):
    storage = StorageManager(str(tmp_path / "watch.db"))
    await storage.initialize()
    RpaStore(storage).save(URL, KEY, "Desk one")
    yield type("Manager", (), {"storage": storage, "browser_sessions": Sessions()})()
    await storage.close()


@pytest.fixture
def onboarding(manager, remote):
    return watch.Onboarding(manager)


def start(onboarding, tab=None, targets=(GATEWAY,), profile="p18"):
    """Onboard was pressed on a row whose browser shows `tab`."""
    context = Context(tab or Tab())
    onboarding.manager.browser_sessions.run(profile, context)
    watching = onboarding.watch(profile, "user18@example.com", list(targets), OPERATOR)
    return watching, context


async def done(watching):
    if watching.round is not None:
        await watching.round


def states(watching):
    return {code: progress.state for code, progress in watching.progress.items()}


# --- which address is which ----------------------------------------------------


@pytest.mark.parametrize(
    ("url", "where"),
    [
        ("https://claude.ai/login", "login"),
        ("https://claude.ai/login?returnTo=%2Fonboarding", "login"),
        ("https://claude.ai/login/sso-callback", "login"),
        ("https://www.claude.ai/login", "login"),
        ("https://claude.ai/onboarding", "onboarding"),
        ("https://claude.ai/onboarding/", "onboarding"),
        ("https://claude.ai/onboarding/welcome?step=1#top", "onboarding"),
        # Not these: another path, another site, a look-alike, plain http.
        ("https://claude.ai/new", None),
        ("https://claude.ai/", None),
        ("https://claude.ai/loginx", None),
        ("https://claude.ai/onboarding-tour", None),
        ("https://claude.ai.example.com/onboarding", None),
        ("https://example.com/claude.ai/onboarding", None),
        ("https://accounts.google.com/o/oauth2/auth?redirect=https://claude.ai/onboarding", None),
        ("http://claude.ai/onboarding", None),
        ("about:blank", None),
        ("", None),
        ("https://[", None),
    ],
)
def test_an_address_is_the_sign_in_page_the_onboarding_page_or_neither(url, where):
    assert watch.place(url) == where


# --- when a round starts ---------------------------------------------------------


async def test_from_sign_in_to_onboarding_opens_the_link_in_the_same_browser(
    onboarding, manager, remote
):
    tab = Tab("https://claude.ai/")
    watching, _context = start(onboarding, tab)
    assert states(watching) == {"iwz": "waiting"}

    tab.go(LOGIN)
    assert not watching.running() and remote.orders == {}
    tab.go(ONBOARDING)
    await done(watching)

    (number,) = remote.orders
    assert manager.browser_sessions.opened == [("p18", remote.links[number])]
    assert states(watching) == {"iwz": "opened"}
    assert watching.progress["iwz"].order_no == number
    # Two calls, for the order and for the link, and no reading in between.
    assert [method for method, _url, _key in remote.asked] == ["POST", "POST"]


async def test_the_sign_in_provider_in_between_does_not_break_the_passage(onboarding, remote):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go("https://accounts.google.com/signin")
    tab.go("https://claude.ai/login/sso-callback?code=x")
    tab.go(ONBOARDING + "?step=1")
    await done(watching)

    assert states(watching) == {"iwz": "opened"}


@pytest.mark.parametrize(
    "addresses",
    [
        # Straight to onboarding, never on the sign-in page.
        [ONBOARDING],
        ["https://claude.ai/", ONBOARDING],
        # Signed in, but an account that has been used: no onboarding.
        [LOGIN, "https://claude.ai/new"],
        # Only the sign-in page.
        [LOGIN],
    ],
)
async def test_nothing_else_starts_a_round(onboarding, manager, remote, addresses):
    tab = Tab()
    watching, _context = start(onboarding, tab)

    for address in addresses:
        tab.go(address)
    await asyncio.sleep(0.02)

    assert not watching.running()
    assert remote.asked == [] and manager.browser_sessions.opened == []
    assert states(watching) == {"iwz": "waiting"}


async def test_a_browser_already_on_onboarding_when_pressed_starts_nothing(onboarding, remote):
    watching, _context = start(onboarding, Tab(ONBOARDING))
    await asyncio.sleep(0.02)

    assert not watching.running() and remote.asked == []


async def test_a_tab_already_on_the_sign_in_page_when_pressed_has_been_on_it(onboarding, remote):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await done(watching)

    assert states(watching) == {"iwz": "opened"}


async def test_the_two_addresses_have_to_be_in_the_same_tab(onboarding, remote):
    first = Tab(LOGIN)
    watching, context = start(onboarding, first)

    other = context.open()
    other.go(ONBOARDING)
    await asyncio.sleep(0.02)
    assert not watching.running() and remote.asked == []

    # A tab opened later is watched as the first is.
    other.go(LOGIN)
    other.go(ONBOARDING)
    await done(watching)
    assert states(watching) == {"iwz": "opened"}


async def test_a_frame_inside_the_page_is_not_the_address_bar(onboarding, remote):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.fire("framenavigated", Frame(ONBOARDING, parent=Frame(LOGIN)))
    await asyncio.sleep(0.02)

    assert not watching.running() and remote.asked == []


async def test_every_passage_starts_another_round_with_a_new_order(onboarding, manager, remote):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)
    tab.go(ONBOARDING)
    await done(watching)

    # Moving about on the onboarding page is not another passage.
    tab.go(ONBOARDING + "/welcome")
    await asyncio.sleep(0.02)
    assert len(remote.orders) == 1

    tab.go(LOGIN)
    tab.go(ONBOARDING)
    await done(watching)

    assert len(remote.orders) == 2
    assert [link for _profile, link in manager.browser_sessions.opened] == list(
        remote.links.values()
    )
    assert watching.progress["iwz"].order_no == list(remote.orders)[1]


async def test_a_passage_during_a_round_does_not_start_a_second(onboarding, remote):
    remote.queued["iwz"] = 3
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)
    tab.go(ONBOARDING)
    await asyncio.sleep(0.005)
    assert watching.running()

    tab.go(LOGIN)
    tab.go(ONBOARDING)
    await done(watching)

    assert len(remote.orders) == 1


# --- a round ---------------------------------------------------------------------


async def test_systems_are_gone_through_one_after_the_other_in_order(onboarding, manager, remote):
    remote.add_system("oneday", "1DayAPI")
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab, targets=(GATEWAY, ONEDAY))

    tab.go(ONBOARDING)
    await done(watching)

    assert [order["system"] for order in remote.orders.values()] == ["iwz", "oneday"]
    paths = [url.split("/api/")[1] for _method, url, _key in remote.asked]
    # The first system's link is had before the second system's order is taken.
    assert paths == [
        "orders",
        "systems/iwz/versions/v1/flows/get_auth_link/execute",
        "orders",
        "systems/oneday/versions/v1/flows/get_auth_link/execute",
    ]
    assert len(manager.browser_sessions.opened) == 2
    assert states(watching) == {"iwz": "opened", "oneday": "opened"}


async def test_a_system_that_fails_does_not_stop_the_ones_after_it(onboarding, manager, remote):
    remote.add_system("oneday", "1DayAPI")
    remote.sessions["iwz"] = ("stopped", "v1")
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab, targets=(GATEWAY, ONEDAY))

    tab.go(ONBOARDING)
    await done(watching)

    assert states(watching) == {"iwz": "failed", "oneday": "opened"}
    failed = watching.progress["iwz"]
    assert failed.reason == "rpa_platform_refused"
    assert failed.message == "SESSION_NOT_READY: 会话未启动"
    assert [profile for profile, _link in manager.browser_sessions.opened] == ["p18"]


async def test_an_order_behind_another_is_asked_for_again_until_its_turn(onboarding, remote):
    remote.queued["iwz"] = 2
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await asyncio.sleep(0.005)
    assert states(watching) == {"iwz": "queued"}
    await done(watching)

    assert states(watching) == {"iwz": "opened"}
    # The same number each time.
    assert {body["order_no"] for body in remote.link_requests} == set(remote.orders)
    assert len(remote.link_requests) == 3


async def test_queueing_ends_after_ten_minutes(onboarding, manager, remote, monkeypatch):
    assert (watch.RETRY_EVERY, watch.QUEUE_FOR) == (0.01, 600.0)
    monkeypatch.setattr(watch, "QUEUE_FOR", 0.03)
    remote.queued["iwz"] = 1000
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await done(watching)

    assert states(watching) == {"iwz": "failed"}
    assert watching.progress["iwz"].reason == "rpa_queue_timeout"
    assert manager.browser_sessions.opened == []


def test_while_queued_it_is_asked_again_every_five_seconds():
    import importlib

    assert importlib.reload(watch).RETRY_EVERY == 5.0


@pytest.mark.parametrize(
    ("break_it", "reason"),
    [
        (lambda remote, manager: setattr(remote, "down", True), "rpa_unavailable"),
        (lambda remote, manager: remote.disabled.add(KEY), "rpa_key_refused"),
        (
            lambda remote, manager: setattr(
                remote, "refuse_order", (409, "SYSTEM_DISABLED", "系统已停用")
            ),
            "rpa_platform_refused",
        ),
        (
            lambda remote, manager: setattr(
                remote, "refuse_link", (502, "FLOW_STEP_FAILED", "生成授权链接失败")
            ),
            "rpa_platform_refused",
        ),
        (
            lambda remote, manager: setattr(manager.browser_sessions, "gone", True),
            "rpa_browser_gone",
        ),
    ],
)
async def test_what_stands_in_the_way_is_said_by_its_code(
    onboarding, manager, remote, break_it, reason
):
    break_it(remote, manager)
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await done(watching)

    assert states(watching) == {"iwz": "failed"}
    assert watching.progress["iwz"].reason == reason
    assert manager.browser_sessions.opened == []


async def test_a_key_refused_on_the_way_is_noted_on_the_connection(onboarding, manager, remote):
    remote.disabled.add(KEY)
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await done(watching)

    assert RpaStore(manager.storage).saved().refused_at is not None


async def test_a_link_that_is_not_https_is_not_opened(onboarding, manager, remote, monkeypatch):
    async def odd(*_arguments):
        return "link", "javascript:alert(1)"

    monkeypatch.setattr(watch.platform, "get_auth_link", odd)
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await done(watching)

    assert watching.progress["iwz"].reason == "rpa_link_invalid"
    assert manager.browser_sessions.opened == []


async def test_a_system_the_account_is_on_already_is_passed_over(onboarding, manager, remote):
    RpaStore(manager.storage).record_onboarded("p18", "user18@example.com", "iwz")
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await done(watching)

    assert remote.asked == [] and states(watching) == {"iwz": "waiting"}


async def test_without_a_saved_connection_nothing_is_asked(onboarding, manager, remote):
    with manager.storage.db._connection as connection:
        connection.execute("DELETE FROM rpa_onboarding_connection")
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await done(watching)

    assert watching.progress["iwz"].reason == "rpa_connection_missing"
    assert remote.asked == []


# --- what is kept, and what is not -----------------------------------------------


async def test_the_order_is_kept_and_the_link_is_not(onboarding, manager, remote, caplog):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await done(watching)

    (number,) = remote.orders
    link = remote.links[number]
    (order,) = RpaStore(manager.storage).orders("p18")
    assert (order["system"], order["order_no"], order["state"], order["email"]) == (
        "iwz",
        number,
        "opened",
        "user18@example.com",
    )
    # The link is a one-time credential: in no table of the database.
    dump = "\n".join(manager.storage.db._connection.iterdump())
    assert number in dump and link not in dump and "oauth/authorize" not in dump
    events = await manager.storage.list_audit()
    assert [(e["actor_username"], e["action"], e["object_id"]) for e in events] == [
        ("member", "open_rpa_auth_link", "p18")
    ]


async def test_a_failed_order_is_kept_with_why(onboarding, manager, remote):
    remote.refuse_link = (502, "FLOW_STEP_FAILED", "生成授权链接失败")
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go(ONBOARDING)
    await done(watching)

    (order,) = RpaStore(manager.storage).orders("p18")
    assert (order["state"], order["reason"]) == ("failed", "rpa_platform_refused")
    assert order["order_no"] in remote.orders
    assert await manager.storage.list_audit() == []


# --- pressing Onboard again ------------------------------------------------------


async def test_what_failed_is_gone_through_again_while_on_the_onboarding_page(
    onboarding, manager, remote
):
    remote.add_system("oneday", "1DayAPI")
    remote.sessions["iwz"] = ("stopped", "v1")
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab, targets=(GATEWAY, ONEDAY))
    tab.go(ONBOARDING)
    await done(watching)
    remote.sessions["iwz"] = ("ready", "v1")

    assert onboarding.retry(watching) is True
    await done(watching)

    assert states(watching) == {"iwz": "opened", "oneday": "opened"}
    # Only the one that failed was gone through again, with a new order.
    assert [order["system"] for order in remote.orders.values()] == ["iwz", "oneday", "iwz"]
    assert len(manager.browser_sessions.opened) == 2


async def test_nothing_is_retried_away_from_the_onboarding_page_or_when_nothing_failed(
    onboarding, remote
):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)
    assert onboarding.retry(watching) is False

    tab.go(ONBOARDING)
    await done(watching)
    # It opened: nothing to go through again.
    assert onboarding.retry(watching) is False

    remote.refuse_link = (502, "FLOW_STEP_FAILED", "x")
    tab.go(LOGIN)
    tab.go(ONBOARDING)
    await done(watching)
    tab.go("https://claude.ai/new")
    assert onboarding.retry(watching) is False
    assert len(remote.orders) == 2


async def test_pressing_again_keeps_what_is_known_and_takes_the_new_choice(onboarding, remote):
    tab = Tab(LOGIN)
    watching, context = start(onboarding, tab)
    tab.go(ONBOARDING)
    await done(watching)

    again = onboarding.watch("p18", "user18@example.com", [GATEWAY, ONEDAY], OPERATOR)

    assert again is watching
    assert states(again) == {"iwz": "opened", "oneday": "waiting"}
    # Watched once: a passage still starts one round, not two.
    remote.add_system("oneday", "1DayAPI")
    tab.go(LOGIN)
    tab.go(ONBOARDING)
    await done(watching)
    assert len(remote.orders) == 3


# --- when the browser goes -------------------------------------------------------


async def test_a_row_without_a_running_browser_is_not_watched(onboarding):
    assert onboarding.watch("p99", "x@example.com", [GATEWAY], OPERATOR) is None
    assert onboarding.progress() == {}


async def test_a_closed_browser_is_no_longer_watched_or_reported(onboarding, manager, remote):
    tab = Tab(LOGIN)
    watching, context = start(onboarding, tab)
    assert set(onboarding.progress()) == {"p18"}

    context.fire("close")

    assert onboarding.progress() == {}
    tab.go(ONBOARDING)
    await asyncio.sleep(0.02)
    assert remote.asked == []


async def test_a_browser_closed_during_a_round_ends_it(onboarding, manager, remote):
    remote.queued["iwz"] = 1000
    tab = Tab(LOGIN)
    watching, context = start(onboarding, tab)
    tab.go(ONBOARDING)
    await asyncio.sleep(0.005)

    context.fire("close")
    await asyncio.sleep(0.03)

    assert watching.round.cancelled() or watching.round.done()
    asked = len(remote.asked)
    await asyncio.sleep(0.03)
    assert len(remote.asked) == asked and manager.browser_sessions.opened == []


async def test_a_browser_started_anew_is_watched_afresh(onboarding, manager, remote):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)
    tab.go(ONBOARDING)
    await done(watching)

    again, _other = start(onboarding, Tab())

    assert again is not watching
    assert states(again) == {"iwz": "waiting"}
    # The session that is gone without a word is dropped when progress is read.
    manager.browser_sessions.active_sessions.clear()
    assert onboarding.progress() == {}


async def test_a_closed_tab_is_forgotten(onboarding, remote):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.close()

    assert watching._tabs == set() and watching._from_login == set()


async def test_there_is_one_for_an_installation_and_it_stops_with_the_application(
    manager, remote, monkeypatch
):
    monkeypatch.setattr(watch, "_onboarding", None)
    await watch.shutdown()
    onboarding = watch.of(manager)
    assert watch.of(manager) is onboarding
    remote.queued["iwz"] = 1000
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)
    tab.go(ONBOARDING)
    await asyncio.sleep(0.005)

    await watch.shutdown()
    await asyncio.sleep(0.02)

    assert onboarding.watches == {} and watching.round.done()
