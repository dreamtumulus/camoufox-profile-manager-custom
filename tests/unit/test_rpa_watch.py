"""Onboarding, step two: the addresses of a row's browser, and the links opened for it (no real browser)."""

import asyncio

import pytest

from camoufox_pm.api.principal import Principal
from camoufox_pm.core import browser_session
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
    """A tab: going somewhere changes its address and tells whoever listens.

    It also stands in for the page with the code on it: `shows` is the text
    the page shows, and `press()` is someone pressing its Copy code button.
    """

    def __init__(self, url="about:blank"):
        super().__init__()
        self.url = url
        self.shows = ""
        self.closed = False
        self.listening = False
        self.presses = 0
        self._pressed = asyncio.Event()
        self.authorize_clicks = 0
        self.copy_clicks = 0
        self.authorize_visible = True
        self.copy_visible = True
        #: Who the browser is signed in as, as claude.ai's account endpoint would say.
        self.account: str | None = "user18@example.com"

    def get_by_role(self, role, name=None, exact=False):
        assert role == "button"
        if name == "Log out":
            assert exact
            return _LogOut(self)
        if name == "Authorize":
            assert exact
            return _Click(self, "authorize")
        # Copy code is looked for by its accessible name, which may be worded either way.
        assert name.search("Copy code") and name.search("复制代码")
        return _Click(self, "copy")

    def locator(self, selector):
        assert "Copy code" in selector
        return _Click(self, "copy")

    def is_closed(self):
        return self.closed

    def go(self, url):
        self.url = url
        # Another page: whatever was listening on the one before is gone with it.
        self.listening, self.presses = False, 0
        self.fire("framenavigated", Frame(url))

    def press(self):
        """Someone presses Copy code. It is noticed only if something listens by then."""
        if self.listening:
            self.presses += 1
            self._pressed.set()

    async def evaluate(self, script):
        if self.closed:
            raise RuntimeError("Target page, context or browser has been closed")
        if script == watch.LISTEN:
            self.listening = True
        elif script == watch.TAKEN:
            self.presses = 0
            self._pressed.clear()
        elif script == watch.READ:
            return self.shows
        elif script == browser_session._ACCOUNT:
            return {"status": 200, "email": self.account} if self.account else {"status": 401}
        return None

    async def wait_for_function(self, script, **_options):
        assert script == watch.COPIED
        while self.presses == 0:
            if self.closed:
                raise RuntimeError("Target page, context or browser has been closed")
            await self._pressed.wait()

    async def close(self):
        self.closed = True
        self._pressed.set()
        self.fire("close")


class _Click:
    """The one control an automatic click looks for, as the page would offer it."""

    def __init__(self, tab, kind):
        self.tab, self.kind = tab, kind

    @property
    def first(self):
        return self

    async def is_visible(self):
        return getattr(self.tab, f"{self.kind}_visible")

    async def is_enabled(self):
        return True

    async def click(self, timeout=0):
        setattr(self.tab, f"{self.kind}_clicks", getattr(self.tab, f"{self.kind}_clicks") + 1)
        if self.kind == "copy":
            self.tab.press()


class _LogOut:
    """Claude's "Log out of Claude?" confirmation: pressing it signs the tab out."""

    def __init__(self, tab):
        self.tab = tab

    async def is_visible(self):
        return self.tab.url == browser_session.CLAUDE_LOGOUT

    async def is_enabled(self, timeout=None):
        return True

    async def click(self, timeout=0):
        self.tab.log_outs = getattr(self.tab, "log_outs", 0) + 1
        self.tab.account = None
        self.tab.go(LOGIN)


class Context(Listened):
    def __init__(self, *tabs):
        super().__init__()
        self.pages = list(tabs) or [Tab()]

    def open(self, url="about:blank"):
        tab = Tab(url)
        self.pages.append(tab)
        self.fire("page", tab)
        return tab

    def close(self):
        """The whole browser closing: every tab goes, and whoever listens is told."""
        for tab in self.pages:
            tab.closed = True
        self.fire("close")


class Sessions:
    """The profiles' browsers: which run, and the links opened in them."""

    def __init__(self):
        self.active_sessions: dict = {}
        self.opened: list[tuple[str, str]] = []
        self.tabs: list = []
        self.gone = False
        self.closed: list[str] = []

    def run(self, profile_id, context):
        self.active_sessions[profile_id] = type("Session", (), {"context": context})()

    async def open_tab(self, profile_id, url):
        if self.gone:
            return None
        self.opened.append((profile_id, url))
        # A new tab of the profile's browser, on the link.
        tab = self.active_sessions[profile_id].context.open(url)
        self.tabs.append(tab)
        return "tab", tab

    async def close_and_release(self, profile_id):
        """The browser is closed when a flow is done; the profile is released with it."""
        self.closed.append(profile_id)
        session = self.active_sessions.pop(profile_id, None)
        if session is not None:
            session.context.close()
        return session is not None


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


async def test_an_account_that_lands_on_new_after_sign_in_also_gets_its_link(
    onboarding, manager, remote
):
    # An account that has been used skips onboarding; signed in, it can authorize all the same.
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    tab.go("https://claude.ai/new")
    await done(watching)

    (number,) = remote.orders
    assert manager.browser_sessions.opened == [("p18", remote.links[number])]
    assert states(watching) == {"iwz": "opened"}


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
        # Straight to the home page, never on the sign-in page.
        ["https://claude.ai/new"],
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
    assert order["state"] == "failed"
    assert order["reason"] == "FLOW_STEP_FAILED: 生成授权链接失败"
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


async def test_pressing_again_while_a_system_is_being_asked_for_leaves_it_out(
    onboarding, manager, remote, monkeypatch
):
    remote.add_system("oneday", "1DayAPI")
    real = watch.platform.apply_order
    asking, go_on = asyncio.Event(), asyncio.Event()

    async def slow(*args, **kwargs):
        asking.set()
        await go_on.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(watch.platform, "apply_order", slow)
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab, targets=(GATEWAY, ONEDAY))
    tab.go(ONBOARDING)
    await asking.wait()

    # Pressed again with iwz left out while its order is being asked for.
    onboarding.watch("p18", "user18@example.com", [ONEDAY], OPERATOR)
    go_on.set()
    await done(watching)

    oneday_order = list(remote.orders)[1]
    # No tab is given iwz; oneday, which stayed, is gone through.
    assert [url for _profile, url in manager.browser_sessions.opened] == [
        remote.links[oneday_order]
    ]
    assert states(watching) == {"oneday": "opened"}


# --- step three: the link's tab, from authorizing to the code handed over ----------

CALLBACK = "https://platform.claude.com/oauth/code/callback"


async def link_opened(onboarding, targets=(GATEWAY,)):
    """Step two is done: the link is open in a tab of the row's browser. Returns that tab too."""
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab, targets=targets)
    tab.go(ONBOARDING)
    await done(watching)
    return watching, onboarding.manager.browser_sessions.tabs[-1]


async def authorized(remote, link_tab, number=None):
    """The person authorizes: the tab comes to the page that shows the code."""
    number = number or list(remote.orders)[-1]
    link_tab.shows = (
        f"Authentication code\nPaste this into Claude Code:\n{remote.code_for(number)}\nCopy code"
    )
    link_tab.go(CALLBACK + "?code=x&state=y")
    await asyncio.sleep(0.01)


async def handed_over(onboarding):
    """Let a code that is being handed over get to its end.

    The handover now closes the tab and settles the row after the platform's
    answer; that can take longer than the old hundred-millisecond budget.
    """
    for _ in range(1500):
        await asyncio.sleep(0.02)
        if not onboarding._submits:
            return
    raise AssertionError("the code was never handed over")


@pytest.mark.parametrize(
    ("url", "authorize", "callback"),
    [
        ("https://claude.ai/oauth/authorize?code=true&state=9da1", True, False),
        ("https://claude.ai/oauth/authorize", True, False),
        ("https://claude.com/cai/oauth/authorize?code=true&state=9da1", True, False),
        ("https://platform.claude.com/oauth/code/callback", False, True),
        ("https://console.anthropic.com/oauth/code/callback", False, True),
        ("https://platform.claude.com/oauth/code/callback?code=x&state=y", False, True),
        # Not these.
        ("https://claude.ai/oauth/authorized", False, False),
        ("https://platform.claude.com/oauth/code", False, False),
        ("https://platform.claude.com.example.net/oauth/code/callback", False, False),
        ("https://claude.ai/oauth/code/callback", False, False),
        ("http://platform.claude.com/oauth/code/callback", False, False),
        ("https://example.com/?next=https://platform.claude.com/oauth/code/callback", False, False),
    ],
)
def test_where_a_link_is_authorized_and_where_its_code_is_shown(url, authorize, callback):
    assert watch.at_any(url, watch.AUTHORIZE) is authorize
    assert watch.at_any(url, watch.CALLBACK) is callback


@pytest.mark.parametrize(
    ("link", "state"),
    [
        (
            "https://claude.ai/oauth/authorize?code=true&client_id=x&state=9da1e2&scope=a+b",
            "9da1e2",
        ),
        ("https://claude.ai/oauth/authorize?state=9da1e2", "9da1e2"),
        ("https://claude.ai/oauth/authorize?code=true", None),
        ("https://claude.ai/oauth/authorize?state=", None),
        ("not a link", None),
    ],
)
def test_the_state_of_a_link_is_what_its_code_will_end_with(link, state):
    assert watch.state_of(link) == state


@pytest.mark.parametrize(
    ("text", "code"),
    [
        (
            "Authentication code\nPaste this into Claude Code:\n3sAb_Cd-E#9da1e2\nCopy code",
            "3sAb_Cd-E#9da1e2",
        ),
        # The page may show the same code twice; it is one code.
        ("3sAbCdE#9da1e2 and again 3sAbCdE#9da1e2", "3sAbCdE#9da1e2"),
        ("  3sAbCdE#9da1e2  ", "3sAbCdE#9da1e2"),
        # No code; another link's code; two different codes; a code with more after it.
        ("Authentication code\nCopy code", None),
        ("3sAbCdE#ffff00", None),
        ("3sAbCdE#9da1e2 9zZz#9da1e2", None),
        ("3sAbCdE#9da1e2extra", None),
        ("#9da1e2", None),
        ("", None),
    ],
)
def test_the_code_is_read_from_what_the_page_shows_by_the_links_state(text, code):
    assert watch.code_in(text, "9da1e2") == code


def test_without_a_state_no_code_is_taken():
    assert watch.code_in("3sAbCdE#9da1e2", None) is None
    assert watch.code_in("3sAbCdE#9da1e2", "") is None


@pytest.mark.parametrize(
    ("url", "text", "state", "code"),
    [
        # A link that names its state: read by it as before, whatever the address says.
        (CALLBACK + "?code=x&state=y", "3sAbCdE#9da1e2", "9da1e2", "3sAbCdE#9da1e2"),
        (CALLBACK + "?code=x&state=y", "3sAbCdE#ffff00", "9da1e2", None),
        # A short link names none: the state is the one the code page's own address carries.
        (CALLBACK + "?code=x&state=9da1e2aa", "3sAbCdEf#9da1e2aa", None, "3sAbCdEf#9da1e2aa"),
        (CALLBACK + "?code=x&state=9da1e2aa", "3sAbCdEf#ffff0000", None, None),
        # The address names none either: the one well-formed code the page shows.
        (CALLBACK, "Authentication code\n3sAbCdEf#9da1e2aa\nCopy code", None, "3sAbCdEf#9da1e2aa"),
        (CALLBACK, "3sAbCdEf#9da1e2aa and again 3sAbCdEf#9da1e2aa", None, "3sAbCdEf#9da1e2aa"),
        (CALLBACK, "3sAbCdEf#9da1e2aa 9zZz9zZz#ffff0000", None, None),
        (CALLBACK, "short#9da1e2aa", None, None),
        (CALLBACK, "Authentication code\nCopy code", None, None),
        # Anywhere but on the code page, nothing is taken for a link without a state.
        ("https://claude.ai/oauth/authorize?z-0123", "3sAbCdEf#9da1e2aa", None, None),
        ("https://example.com/oauth/code/callback?state=9da1e2aa", "3sAbCdEf#9da1e2aa", None, None),
    ],
)
def test_the_code_of_a_short_link_is_told_by_the_code_pages_own_address(url, text, state, code):
    assert watch.code_on(url, text, state) == code


async def test_a_short_links_code_is_handed_over_by_the_state_of_its_code_page(
    onboarding, manager, remote
):
    remote.short_links = True
    watching, link_tab = await link_opened(onboarding)
    (number,) = remote.orders
    # Claude Code's short link: it is opened as it is, and names no state.
    assert link_tab.url == remote.links[number]
    assert watch.state_of(remote.links[number]) is None

    link_tab.shows = f"Authentication code\n{remote.code_for(number)}\nCopy code"
    link_tab.go(f"{CALLBACK}?code=x&state={rpa.state_of(number)}")
    await asyncio.sleep(0.01)
    assert states(watching) == {"iwz": "awaiting_copy"}

    link_tab.press()
    await handed_over(onboarding)

    assert remote.code_requests == [
        {"params": {"code_state": remote.code_for(number)}, "mode": "sync", "order_no": number}
    ]
    assert states(watching) == {"iwz": "onboarded"}
    assert link_tab.closed is True


async def test_a_short_links_tab_hands_nothing_over_for_another_state(onboarding, manager, remote):
    remote.short_links = True
    watching, link_tab = await link_opened(onboarding)
    (number,) = remote.orders
    # The page shows a code that does not end with the state its own address carries.
    link_tab.shows = remote.code_for(number)
    link_tab.go(f"{CALLBACK}?code=x&state=another-links-state")
    await asyncio.sleep(0.01)

    link_tab.press()
    await handed_over(onboarding)

    assert remote.code_requests == []
    assert watching.progress["iwz"].reason == "rpa_code_not_found"
    assert link_tab.closed is False


async def test_copy_code_hands_the_code_over_and_the_tab_is_closed(onboarding, manager, remote):
    watching, link_tab = await link_opened(onboarding)
    (number,) = remote.orders
    assert link_tab.url == remote.links[number]

    await authorized(remote, link_tab)
    assert states(watching) == {"iwz": "awaiting_copy"}
    # Nothing is handed over until the button is pressed.
    assert remote.code_requests == []

    link_tab.press()
    await handed_over(onboarding)

    # The same order as the link's, the code beside it, and no task made of it.
    assert remote.code_requests == [
        {"params": {"code_state": remote.code_for(number)}, "mode": "sync", "order_no": number}
    ]
    assert states(watching) == {"iwz": "onboarded"}
    # The whole browser is closed with the result, the onboarding tab included.
    assert link_tab.closed is True
    assert all(tab.closed for tab in watching.context.pages)
    assert manager.browser_sessions.closed == ["p18"]


async def test_a_created_account_is_onboarded_and_recorded(onboarding, manager, remote):
    watching, link_tab = await link_opened(onboarding)
    watching.name = "UK 18"
    (number,) = remote.orders
    await authorized(remote, link_tab)

    link_tab.press()
    await handed_over(onboarding)

    store = RpaStore(manager.storage)
    assert store.onboarded() == {("p18", "user18@example.com"): {"iwz"}}
    (records, total, _left) = store.records(None)
    assert total == 1
    assert {
        key: records[0][key]
        for key in (
            "profile_name",
            "email",
            "system",
            "system_name",
            "order_no",
            "result",
            "reason",
        )
    } == {
        "profile_name": "UK 18",
        "email": "user18@example.com",
        "system": "iwz",
        "system_name": "ClaudeGateway",
        "order_no": number,
        "result": "done",
        "reason": None,
    }
    assert manager.browser_sessions.closed == ["p18"]
    (order,) = store.orders("p18")
    assert order["state"] == "succeeded"
    audit = [
        (e["actor_username"], e["action"], e["object_id"], e["result"])
        for e in await manager.storage.list_audit()
    ]
    assert audit[0] == ("member", "submit_rpa_auth_code", "p18", "success")


async def test_neither_the_code_nor_the_link_is_kept(onboarding, manager, remote):
    watching, link_tab = await link_opened(onboarding)
    (number,) = remote.orders
    await authorized(remote, link_tab)

    link_tab.press()
    await handed_over(onboarding)

    dump = "\n".join(manager.storage.db._connection.iterdump())
    code = remote.code_for(number)
    assert number in dump
    assert code not in dump and code.split("#")[0] not in dump
    assert remote.links[number] not in dump and rpa.state_of(number) not in dump
    assert all(code not in str(progress) for progress in watching.progress.values())


@pytest.mark.parametrize(
    ("creates", "state", "reason", "message", "order", "record"),
    [
        ("failed", "failed", "rpa_create_failed", "该账号已存在", "create_failed", "failed"),
        ("unknown", "unknown", None, "创建超时，结果未知", "unknown", "unknown"),
    ],
)
async def test_an_account_that_was_not_created_is_recorded_and_its_tab_closed_too(
    onboarding, manager, remote, creates, state, reason, message, order, record
):
    remote.creates = creates
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)

    link_tab.press()
    await handed_over(onboarding)

    said = watching.progress["iwz"]
    assert (said.state, said.reason, said.message) == (state, reason, message)
    assert link_tab.closed is True
    store = RpaStore(manager.storage)
    # Not onboarded: it can be gone through again.
    assert store.onboarded() == {}
    assert [(row["result"], row["reason"]) for row in store.records(None)[0]] == [(record, message)]
    assert store.orders("p18")[0]["state"] == order
    assert manager.browser_sessions.closed == ["p18"]
    assert (await manager.storage.list_audit())[0]["result"] == "failure"


async def test_a_result_that_is_unknown_does_not_keep_it_from_being_gone_through_again(
    onboarding, manager, remote
):
    remote.creates = "unknown"
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)
    link_tab.press()
    await handed_over(onboarding)

    # An unknown result closes the browser too; pressing Onboard again starts afresh.
    assert manager.browser_sessions.closed == ["p18"]
    assert "p18" not in onboarding.watches

    context = Context(Tab(LOGIN))
    manager.browser_sessions.run("p18", context)
    again = onboarding.watch("p18", "user18@example.com", [GATEWAY], OPERATOR)
    context.pages[0].go(ONBOARDING)
    await done(again)

    assert len(remote.orders) == 2
    assert states(again) == {"iwz": "opened"}


async def test_a_refusal_short_of_a_result_leaves_the_tab_to_be_pressed_again(
    onboarding, manager, remote
):
    watching, link_tab = await link_opened(onboarding)
    (number,) = remote.orders
    await authorized(remote, link_tab)
    # The page shows a code that is this link's by its ending, and that the platform refuses.
    link_tab.shows = f"wrongcode#{rpa.state_of(number)}"

    link_tab.press()
    await handed_over(onboarding)

    said = watching.progress["iwz"]
    assert (said.state, said.reason) == ("failed", "rpa_platform_refused")
    assert said.message == "BUSINESS_REJECTED: 授权码与当前授权链接不匹配"
    assert link_tab.closed is False
    store = RpaStore(manager.storage)
    assert store.records(None)[1] == 0 and store.onboarded() == {}
    assert store.orders("p18")[0]["state"] == "opened"

    # Pressed again with the right code on the page, it goes through.
    link_tab.shows = remote.code_for(number)
    link_tab.press()
    await handed_over(onboarding)
    assert states(watching) == {"iwz": "onboarded"}
    assert link_tab.closed is True and len(remote.code_requests) == 2


@pytest.mark.parametrize(
    "shows",
    ["Authentication code\nCopy code", "3sAbCdE#another-links-state", ""],
)
async def test_a_page_without_this_links_code_hands_nothing_over(
    onboarding, manager, remote, shows
):
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)
    link_tab.shows = shows

    link_tab.press()
    await handed_over(onboarding)

    assert remote.code_requests == []
    assert watching.progress["iwz"].reason == "rpa_code_not_found"
    assert link_tab.closed is False


async def test_pressing_more_than_once_hands_the_code_over_once(
    onboarding, manager, remote, monkeypatch
):
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)
    slow = watch.platform.submit_auth_code

    async def held(*arguments):
        await asyncio.sleep(0.05)
        return await slow(*arguments)

    monkeypatch.setattr(watch.platform, "submit_auth_code", held)

    link_tab.press()
    await asyncio.sleep(0.02)
    assert states(watching) == {"iwz": "submitting"}
    link_tab.press()
    link_tab.press()
    await handed_over(onboarding)
    # After the result, the tab is closed and no press can count.
    link_tab.press()
    await asyncio.sleep(0.03)

    assert len(remote.code_requests) == 1
    assert RpaStore(manager.storage).records(None)[1] == 1


async def test_the_automatic_copy_code_press_hands_the_code_over_once(
    onboarding, manager, remote, monkeypatch
):
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    monkeypatch.setattr(watch, "AUTHORIZE_SETTLE", 0.0)
    stub_human_click(monkeypatch)
    watching, link_tab = await link_opened(onboarding)
    (number,) = remote.orders
    await authorized(remote, link_tab)
    # This link's code by its ending, which the platform refuses: no result, the tab stays.
    link_tab.shows = f"wrongcode#{rpa.state_of(number)}"

    for _ in range(300):
        await asyncio.sleep(0.02)
        if watching.progress["iwz"].state == "failed":
            break
    # The press is counted by the page's listener as well; it is not handed over again.
    await asyncio.sleep(0.2)

    assert link_tab.copy_clicks == 1
    assert len(remote.code_requests) == 1
    assert watching.progress["iwz"].reason == "rpa_platform_refused"
    assert link_tab.closed is False


async def test_the_tab_has_to_have_been_on_the_authorize_page(
    onboarding, manager, remote, monkeypatch
):
    # A link that opens somewhere else, so that the tab was never on the authorize page.
    async def elsewhere(*_arguments):
        return "link", "https://example.com/start?state=9da1"

    monkeypatch.setattr(watch.platform, "get_auth_link", elsewhere)
    watching, link_tab = await link_opened(onboarding)

    link_tab.shows = "3sAbCdE#9da1"
    link_tab.go(CALLBACK)
    await asyncio.sleep(0.02)
    link_tab.press()
    await asyncio.sleep(0.03)

    assert states(watching) == {"iwz": "opened"}
    assert link_tab.listening is False and remote.code_requests == []

    # Once it has been there, the same arrival counts.
    link_tab.go("https://claude.ai/oauth/authorize?state=9da1")
    link_tab.go(CALLBACK)
    await asyncio.sleep(0.02)
    assert states(watching) == {"iwz": "awaiting_copy"}


async def test_only_the_tab_the_link_was_opened_in_is_watched_for_the_code(
    onboarding, manager, remote
):
    watching, link_tab = await link_opened(onboarding)
    (number,) = remote.orders

    # The person opens the link by hand in another tab, and gets a code there.
    other = watching.context.open(remote.links[number])
    other.shows = remote.code_for(number)
    other.go(CALLBACK)
    await asyncio.sleep(0.02)
    other.press()
    await asyncio.sleep(0.03)

    assert other.listening is False and remote.code_requests == []
    assert states(watching) == {"iwz": "opened"}


async def test_other_addresses_between_authorizing_and_the_code_do_not_break_it(
    onboarding, manager, remote
):
    watching, link_tab = await link_opened(onboarding)

    link_tab.go("https://claude.ai/login?returnTo=%2Foauth%2Fauthorize")
    link_tab.go("https://claude.ai/oauth/authorize?state=x")
    await authorized(remote, link_tab)
    link_tab.press()
    await handed_over(onboarding)

    assert states(watching) == {"iwz": "onboarded"}


async def test_the_code_page_loaded_again_is_listened_to_again(onboarding, manager, remote):
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)
    assert link_tab.listening is True

    # Loaded again: what listened on the page before is gone with it.
    await authorized(remote, link_tab)
    assert link_tab.listening is True
    link_tab.press()
    await handed_over(onboarding)

    assert states(watching) == {"iwz": "onboarded"} and len(remote.code_requests) == 1


async def test_a_later_link_takes_the_earlier_ones_place(onboarding, manager, remote):
    watching, first_link = await link_opened(onboarding)
    first_number = list(remote.orders)[0]
    row_tab = watching.context.pages[0]

    row_tab.go(LOGIN)
    row_tab.go(ONBOARDING)
    await done(watching)
    second_link = manager.browser_sessions.tabs[-1]
    second_number = list(remote.orders)[1]

    # The first link's code would be refused by the platform: its tab is no longer watched.
    await authorized(remote, first_link, first_number)
    first_link.press()
    await asyncio.sleep(0.03)
    assert remote.code_requests == [] and first_link.closed is False

    await authorized(remote, second_link, second_number)
    second_link.press()
    await handed_over(onboarding)
    assert [body["order_no"] for body in remote.code_requests] == [second_number]
    assert states(watching) == {"iwz": "onboarded"}


async def test_a_system_left_out_by_a_later_press_still_hands_over_its_open_links_code(
    onboarding, manager, remote
):
    remote.add_system("oneday", "1DayAPI")
    watching, _last = await link_opened(onboarding, targets=(GATEWAY, ONEDAY))
    gateway_tab, _oneday_tab = manager.browser_sessions.tabs
    gateway_order = list(remote.orders)[0]

    # Pressed again with iwz left out. Its link is already open: that link's
    # code is still this order's, so it is watched on and its result recorded.
    onboarding.watch("p18", "user18@example.com", [ONEDAY], OPERATOR)

    await authorized(remote, gateway_tab, gateway_order)
    gateway_tab.press()
    await handed_over(onboarding)

    assert [body["order_no"] for body in remote.code_requests] == [gateway_order]
    assert RpaStore(manager.storage).onboarded() == {("p18", "user18@example.com"): {"iwz"}}
    assert states(watching)["iwz"] == "onboarded"


async def test_each_systems_code_goes_with_its_own_order(onboarding, manager, remote):
    remote.add_system("oneday", "1DayAPI")
    watching, _last = await link_opened(onboarding, targets=(GATEWAY, ONEDAY))
    gateway_tab, oneday_tab = manager.browser_sessions.tabs
    gateway_order, oneday_order = remote.orders

    # Authorized in the other order than they were opened in.
    await authorized(remote, oneday_tab, oneday_order)
    oneday_tab.press()
    await handed_over(onboarding)
    assert states(watching) == {"iwz": "opened", "oneday": "onboarded"}

    await authorized(remote, gateway_tab, gateway_order)
    gateway_tab.press()
    await handed_over(onboarding)

    assert [(body["order_no"], body["params"]["code_state"]) for body in remote.code_requests] == [
        (oneday_order, remote.code_for(oneday_order)),
        (gateway_order, remote.code_for(gateway_order)),
    ]
    assert RpaStore(manager.storage).onboarded() == {
        ("p18", "user18@example.com"): {"iwz", "oneday"}
    }


@pytest.mark.parametrize(
    ("order_status", "state", "closed"),
    [
        # Handed to the system and no result: the account may exist.
        ("maybe_committed", "unknown", True),
        # Still being handled: nothing was created, press again.
        ("processing", "failed", False),
    ],
)
async def test_a_page_error_on_the_platform_is_judged_by_where_the_order_stands(
    onboarding, manager, remote, order_status, state, closed
):
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)
    remote.refuse_code = (502, "FLOW_STEP_FAILED", "页面操作出错")
    remote.committed = order_status == "maybe_committed"

    link_tab.press()
    await handed_over(onboarding)

    assert states(watching) == {"iwz": state}
    assert link_tab.closed is closed
    assert RpaStore(manager.storage).records(None)[1] == (1 if closed else 0)
    if not closed:
        assert watching.progress["iwz"].message == "FLOW_STEP_FAILED: 页面操作出错"


async def test_a_code_refused_outright_is_not_looked_up(onboarding, manager, remote):
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)
    remote.refuse_code = (409, "BUSINESS_REJECTED", "该单号的提交正在处理中")
    asked = len(remote.asked)

    link_tab.press()
    await handed_over(onboarding)

    assert [method for method, _url, _key in remote.asked[asked:]] == ["POST"]
    assert link_tab.closed is False


@pytest.mark.parametrize(
    ("break_it", "reason"),
    [
        (lambda remote: setattr(remote, "down", True), "rpa_unavailable"),
        (lambda remote: remote.disabled.add(KEY), "rpa_key_refused"),
    ],
)
async def test_a_platform_that_cannot_take_the_code_leaves_the_tab_open(
    onboarding, manager, remote, break_it, reason
):
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)
    break_it(remote)

    link_tab.press()
    await handed_over(onboarding)

    assert (watching.progress["iwz"].state, watching.progress["iwz"].reason) == ("failed", reason)
    assert link_tab.closed is False
    assert RpaStore(manager.storage).records(None)[1] == 0


async def test_a_code_tab_closed_by_hand_is_no_longer_waited_on(onboarding, manager, remote):
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)

    await link_tab.close()
    await asyncio.sleep(0.03)

    assert watching.links["iwz"].waiter.done()
    assert remote.code_requests == []


async def test_an_account_onboarded_is_passed_over_from_then_on(onboarding, manager, remote):
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)
    link_tab.press()
    await handed_over(onboarding)
    row_tab = watching.context.pages[0]

    row_tab.go(LOGIN)
    row_tab.go(ONBOARDING)
    await done(watching)

    assert len(remote.orders) == 1 and states(watching) == {"iwz": "onboarded"}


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


async def test_a_closed_browser_ends_the_waiting_for_a_code(onboarding, manager, remote):
    watching, link_tab = await link_opened(onboarding)
    await authorized(remote, link_tab)
    waiter = watching.links["iwz"].waiter

    watching.context.fire("close")
    await asyncio.sleep(0.02)

    assert waiter.done() and watching.links == {}
    link_tab.press()
    await asyncio.sleep(0.03)
    assert remote.code_requests == []


async def test_a_closed_tab_is_forgotten(onboarding, remote):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)

    await tab.close()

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


class RetryPage(Tab):
    """The row's page as a retry drives it: where the app sends it, and what it waits on."""

    def __init__(self, url="about:blank", goto_to=watch.NEW_URL, after_login=watch.NEW_URL):
        super().__init__(url)
        self.goto_to, self.after_login = goto_to, after_login
        self.goto_calls: list[str] = []
        self.wait_urls: list[str] = []
        self.selector_waits = 0
        self.login_gate: asyncio.Event | None = None

    async def goto(self, url, **_options):
        self.goto_calls.append(url)
        if url == browser_session.CLAUDE_LOGOUT:
            # Claude asks first; only its Log out button signs out.
            self.go(browser_session.CLAUDE_LOGOUT)
            return
        self.go(self.goto_to)

    async def wait_for_url(self, pattern, **_options):
        self.wait_urls.append(pattern)
        if callable(pattern) and pattern(self.url):
            return
        if self.login_gate is not None:
            await self.login_gate.wait()
        # Signed in: as the row's own address.
        self.account = "user18@example.com"
        self.go(self.after_login)

    async def wait_for_load_state(self, *_args, **_kwargs):
        return None

    async def wait_for_selector(self, *_args, **_kwargs):
        self.selector_waits += 1


async def retrying(onboarding, manager, page) -> watch.Watch:
    context = Context(page)
    manager.browser_sessions.run("p18", context)
    watching = onboarding.watch("p18", "user18@example.com", [GATEWAY], OPERATOR)
    assert watching is not None
    assert onboarding.retry_now(watching) is True
    return watching


def stub_human_click(monkeypatch):
    """The test's own click: the real one drives the mouse, which a fake tab has not."""

    async def click(_page, button, human=None):
        await button.click()

    monkeypatch.setattr(watch, "human_click", click)


AUTHORIZE_URL = "https://claude.ai/oauth/authorize?code=true"
CALLBACK_URL = "https://platform.claude.com/oauth/code/callback"


def link_for(tab, state="83c1a14255f638a671633b39b66679d7"):
    return watch.LinkTab(page=tab, target=GATEWAY, order_id=1, order_no="IWZ-1", state=state)


async def test_auto_authorize_presses_authorize_once_when_automation_is_on(
    onboarding, manager, monkeypatch
):
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    stub_human_click(monkeypatch)
    tab = Tab(AUTHORIZE_URL)
    watching, _ = start(onboarding, tab)
    onboarding._link_opened(watching, link_for(tab))

    await asyncio.gather(*list(watching.auto_tasks))

    assert tab.authorize_clicks == 1


async def test_auto_authorize_does_nothing_when_automation_is_off(onboarding, manager, monkeypatch):
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: False)
    stub_human_click(monkeypatch)
    tab = Tab(AUTHORIZE_URL)
    watching, _ = start(onboarding, tab)
    onboarding._link_opened(watching, link_for(tab))

    await asyncio.gather(*list(watching.auto_tasks))

    assert tab.authorize_clicks == 0


async def test_auto_authorize_does_not_press_a_button_after_the_page_moved(
    onboarding, manager, monkeypatch
):
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    stub_human_click(monkeypatch)
    tab = Tab(AUTHORIZE_URL)
    watching, _ = start(onboarding, tab)
    onboarding._link_opened(watching, link_for(tab))
    tab.url = "https://example.com/somewhere-else"

    await asyncio.gather(*list(watching.auto_tasks))

    assert tab.authorize_clicks == 0


async def test_auto_authorize_tries_again_when_the_tab_comes_back_to_authorize(
    onboarding, manager, monkeypatch
):
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    monkeypatch.setattr(watch, "AUTHORIZE_SETTLE", 0.0)
    stub_human_click(monkeypatch)
    tab = Tab(AUTHORIZE_URL)
    tab.authorize_visible = False
    watching, _ = start(onboarding, tab)
    onboarding._link_opened(watching, link_for(tab))
    await asyncio.sleep(0.05)

    # As on the real platform: Claude sends the link's tab to /onboarding and back.
    tab.go(ONBOARDING)
    await asyncio.sleep(0.4)
    tab.authorize_visible = True
    tab.go(AUTHORIZE_URL)
    for _ in range(100):
        await asyncio.sleep(0.05)
        if tab.authorize_clicks:
            break
    await asyncio.gather(*list(watching.auto_tasks))

    assert tab.authorize_clicks == 1


async def test_auto_copy_waits_for_the_code_then_presses_copy_once(
    onboarding, manager, monkeypatch
):
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    stub_human_click(monkeypatch)
    tab = Tab(CALLBACK_URL)
    tab.shows = "Authentication code\nY8shki9#83c1a14255f638a671633b39b66679d7"
    watching, _ = start(onboarding, tab)
    link = link_for(tab)
    watching.links["iwz"] = link

    await onboarding._auto_copy(watching, link)

    assert tab.copy_clicks == 1


async def test_a_copy_code_wait_that_was_replaced_does_not_press_too(
    onboarding, manager, monkeypatch
):
    # The code page arrives three times; each arrival replaces the wait before it.
    # A replaced wait whose cancellation was lost must not press as well.
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    monkeypatch.setattr(watch, "AUTHORIZE_SETTLE", 0.0)
    stub_human_click(monkeypatch)
    tab = Tab(CALLBACK_URL)
    tab.shows = "Authentication code\nY8shki9#83c1a14255f638a671633b39b66679d7"
    watching, _ = start(onboarding, tab)
    link = link_for(tab)
    watching.links["iwz"] = link

    earlier = asyncio.create_task(onboarding._auto_copy(watching, link))
    later = asyncio.create_task(onboarding._auto_copy(watching, link))
    link.waiter = later
    await asyncio.gather(earlier, later)

    assert tab.copy_clicks == 1


async def test_auto_copy_does_nothing_when_the_code_is_not_shown(onboarding, manager, monkeypatch):
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    monkeypatch.setattr(watch, "AUTO_CLICK_WAIT", 0.1)
    stub_human_click(monkeypatch)
    tab = Tab(CALLBACK_URL)
    tab.shows = "Authentication code"
    watching, _ = start(onboarding, tab)
    link = link_for(tab)
    watching.links["iwz"] = link

    await onboarding._auto_copy(watching, link)

    assert tab.copy_clicks == 0


async def test_auto_copy_does_nothing_after_the_page_moved(onboarding, manager, monkeypatch):
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    stub_human_click(monkeypatch)
    tab = Tab(CALLBACK_URL)
    tab.shows = "Y8shki9#83c1a14255f638a671633b39b66679d7"
    watching, _ = start(onboarding, tab)
    link = link_for(tab)
    watching.links["iwz"] = link
    tab.url = "https://example.com/somewhere-else"

    await onboarding._auto_copy(watching, link)

    assert tab.copy_clicks == 0


async def test_auto_copy_does_nothing_when_automation_is_off(onboarding, manager, monkeypatch):
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: False)
    stub_human_click(monkeypatch)
    tab = Tab(CALLBACK_URL)
    tab.shows = "Y8shki9#83c1a14255f638a671633b39b66679d7"
    watching, _ = start(onboarding, tab)
    link = link_for(tab)
    watching.links["iwz"] = link

    await onboarding._auto_copy(watching, link)

    assert tab.copy_clicks == 0


async def test_a_retry_waits_for_its_own_new_page_then_takes_orders(onboarding, manager, remote):
    page = RetryPage()
    watching = await retrying(onboarding, manager, page)

    # The attempt starts in memory before the page has been opened.
    assert states(watching) == {"iwz": "waiting_page"}
    await watching.retry_task
    await done(watching)

    assert page.goto_calls == [watch.NEW_URL]
    assert page.selector_waits == 1
    assert len(remote.orders) == 1
    assert states(watching) == {"iwz": "opened"}


async def test_a_retry_does_not_take_another_tab_already_on_new(onboarding, manager, remote):
    page = RetryPage(goto_to="https://claude.ai/other")
    context = Context(page, Tab(watch.NEW_URL))
    manager.browser_sessions.run("p18", context)
    watching = onboarding.watch("p18", "user18@example.com", [GATEWAY], OPERATOR)
    assert watching is not None and onboarding.retry_now(watching) is True

    await watching.retry_task

    assert remote.orders == {}
    assert (states(watching), watching.progress["iwz"].reason) == (
        {"iwz": "failed"},
        "rpa_page_not_ready",
    )


async def test_a_retry_waits_for_sign_in_then_takes_orders(onboarding, manager, remote):
    page = RetryPage(goto_to="https://claude.ai/login")
    page.login_gate = asyncio.Event()
    watching = await retrying(onboarding, manager, page)
    await asyncio.sleep(0.01)

    assert states(watching) == {"iwz": "waiting_login"}
    # Waited for: back on /new, or sent on to /onboarding; nothing else.
    (waited_for,) = page.wait_urls
    assert waited_for(watch.NEW_URL) and waited_for(ONBOARDING)
    assert not waited_for(LOGIN) and not waited_for("https://claude.ai/other")
    page.login_gate.set()

    await watching.retry_task
    await done(watching)
    assert states(watching) == {"iwz": "opened"}
    assert len(remote.orders) == 1


async def test_a_retry_that_finds_sign_in_signs_in_when_automation_is_on(
    onboarding, manager, remote, monkeypatch
):
    from camoufox_pm.core import browser_session

    signed = []

    async def sign_in_on(page, url, email, profile_id, sso_password, human_level):
        signed.append((page, url, email, profile_id, sso_password, human_level))
        return "signed in"

    monkeypatch.setattr(browser_session, "sign_in_on", sign_in_on)
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    monkeypatch.setattr(watch, "authentik_password", lambda _storage: "shared-secret")
    monkeypatch.setattr(watch, "human_level", lambda _storage: "realistic")
    page = RetryPage(goto_to="https://claude.ai/login")
    page.login_gate = asyncio.Event()
    watching = await retrying(onboarding, manager, page)
    await asyncio.sleep(0.01)

    # On the sign-in page: signed in there, as a press of Onboard would, while /new is waited for.
    assert states(watching) == {"iwz": "waiting_login"}
    assert signed == [
        (page, "https://claude.ai", "user18@example.com", "p18", "shared-secret", "realistic")
    ]
    page.login_gate.set()
    await watching.retry_task
    await done(watching)
    assert states(watching) == {"iwz": "opened"} and len(remote.orders) == 1


async def test_a_retry_whose_automatic_sign_in_gave_up_fails_without_waiting_ten_minutes(
    onboarding, manager, remote, monkeypatch
):
    from camoufox_pm.core import browser_session

    async def sign_in_on(*args):
        return browser_session._stuck("no Authentik sign-in form appeared")

    monkeypatch.setattr(browser_session, "sign_in_on", sign_in_on)
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    monkeypatch.setattr(watch, "authentik_password", lambda _storage: "shared-secret")
    page = RetryPage(goto_to="https://claude.ai/login")
    # The page never comes back to /new: only the sign-in's word ends the wait.
    page.login_gate = asyncio.Event()
    watching = await retrying(onboarding, manager, page)

    await asyncio.wait_for(watching.retry_task, 5)

    assert remote.orders == {}
    assert (states(watching), watching.progress["iwz"].reason) == (
        {"iwz": "failed"},
        "rpa_sign_in_failed",
    )


async def test_a_retry_whose_sign_in_got_through_is_still_waited_for(
    onboarding, manager, remote, monkeypatch
):
    from camoufox_pm.core import browser_session

    async def sign_in_on(*args):
        return "identity entered; password entered and submitted"

    monkeypatch.setattr(browser_session, "sign_in_on", sign_in_on)
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    monkeypatch.setattr(watch, "authentik_password", lambda _storage: "shared-secret")
    page = RetryPage(goto_to="https://claude.ai/login")
    page.login_gate = asyncio.Event()
    watching = await retrying(onboarding, manager, page)
    await asyncio.sleep(0.05)

    # Submitted, and the page is on its way back: nothing has failed.
    assert states(watching) == {"iwz": "waiting_login"}
    page.login_gate.set()
    await watching.retry_task
    await done(watching)
    assert states(watching) == {"iwz": "opened"} and len(remote.orders) == 1


async def test_a_retry_that_finds_sign_in_leaves_it_to_the_person_when_automation_is_off(
    onboarding, manager, remote, monkeypatch
):
    from camoufox_pm.core import browser_session

    signed = []

    async def sign_in_on(*args):
        signed.append(args)

    monkeypatch.setattr(browser_session, "sign_in_on", sign_in_on)
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: False)
    page = RetryPage(goto_to="https://claude.ai/login")
    page.login_gate = asyncio.Event()
    watching = await retrying(onboarding, manager, page)
    await asyncio.sleep(0.01)

    assert states(watching) == {"iwz": "waiting_login"} and signed == []
    page.login_gate.set()
    await watching.retry_task
    await done(watching)
    assert states(watching) == {"iwz": "opened"}


async def test_a_retry_already_signed_in_does_not_sign_in(onboarding, manager, remote, monkeypatch):
    from camoufox_pm.core import browser_session

    signed = []

    async def sign_in_on(*args):
        signed.append(args)

    monkeypatch.setattr(browser_session, "sign_in_on", sign_in_on)
    monkeypatch.setattr(watch, "automation_enabled", lambda _storage: True)
    watching = await retrying(onboarding, manager, RetryPage())
    await watching.retry_task
    await done(watching)

    assert signed == [] and states(watching) == {"iwz": "opened"}


async def test_a_retry_whose_page_lands_on_onboarding_takes_orders(onboarding, manager, remote):
    # An account Claude has not onboarded yet is sent from /new on to /onboarding.
    page = RetryPage(goto_to=ONBOARDING)
    watching = await retrying(onboarding, manager, page)
    await watching.retry_task
    await done(watching)

    assert page.selector_waits == 0
    assert states(watching) == {"iwz": "opened"} and len(remote.orders) == 1


async def test_a_retry_signed_in_and_sent_on_to_onboarding_takes_one_order(
    onboarding, manager, remote
):
    page = RetryPage(goto_to=LOGIN, after_login=ONBOARDING)
    watching = await retrying(onboarding, manager, page)
    await watching.retry_task
    await done(watching)

    assert states(watching) == {"iwz": "opened"} and len(remote.orders) == 1


async def test_a_retry_signed_in_as_another_account_signs_out_then_in(onboarding, manager, remote):
    # The profile was given a new address; its browser kept the old account's sign-in.
    page = RetryPage()
    page.account = "previous@example.com"
    watching = await retrying(onboarding, manager, page)
    await watching.retry_task
    await done(watching)

    assert page.goto_calls == [watch.NEW_URL, browser_session.CLAUDE_LOGOUT]
    assert page.log_outs == 1
    assert page.account == "user18@example.com"
    assert states(watching) == {"iwz": "opened"} and len(remote.orders) == 1


async def test_a_retry_signed_in_as_this_account_is_kept(onboarding, manager, remote):
    page = RetryPage()
    watching = await retrying(onboarding, manager, page)
    await watching.retry_task
    await done(watching)

    assert browser_session.CLAUDE_LOGOUT not in page.goto_calls
    assert states(watching) == {"iwz": "opened"} and len(remote.orders) == 1


async def test_no_order_is_taken_while_signed_in_as_another_account(onboarding, manager, remote):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)
    tab.account = "previous@example.com"
    tab.go(ONBOARDING)
    await done(watching)

    assert remote.orders == {} and manager.browser_sessions.opened == []
    said = watching.progress["iwz"]
    assert (said.state, said.reason) == ("failed", "rpa_wrong_account")


async def test_an_account_that_cannot_be_told_does_not_stop_the_order(onboarding, manager, remote):
    tab = Tab(LOGIN)
    watching, _context = start(onboarding, tab)
    tab.account = None
    tab.go(ONBOARDING)
    await done(watching)

    assert states(watching) == {"iwz": "opened"} and len(remote.orders) == 1


async def test_a_retry_that_never_signs_in_is_failed_without_an_order(onboarding, manager, remote):
    page = RetryPage(goto_to="https://claude.ai/login")

    async def timeout(*_args, **_kwargs):
        raise asyncio.TimeoutError

    page.wait_for_url = timeout
    watching = await retrying(onboarding, manager, page)
    await watching.retry_task

    assert remote.orders == {}
    assert (states(watching), watching.progress["iwz"].reason) == (
        {"iwz": "failed"},
        "rpa_login_timeout",
    )


async def test_a_retry_whose_tab_is_closed_while_signing_in_says_so(onboarding, manager, remote):
    page = RetryPage(goto_to="https://claude.ai/login")
    context = Context(page, Tab(watch.NEW_URL))
    manager.browser_sessions.run("p18", context)
    watching = onboarding.watch("p18", "user18@example.com", [GATEWAY], OPERATOR)

    async def closed_meanwhile(*_args, **_kwargs):
        page.closed = True
        raise RuntimeError("Target page, context or browser has been closed")

    page.wait_for_url = closed_meanwhile
    assert watching is not None and onboarding.retry_now(watching) is True
    await watching.retry_task

    # Not a sign-in that took too long: the tab went, while another tab is still open.
    assert remote.orders == {}
    assert watching.progress["iwz"].reason == "rpa_tab_closed"


async def test_a_retry_whose_browser_is_closed_while_signing_in_says_so(
    onboarding, manager, remote
):
    page = RetryPage(goto_to="https://claude.ai/login")

    async def closed_meanwhile(*_args, **_kwargs):
        page.closed = True
        raise RuntimeError("Target page, context or browser has been closed")

    page.wait_for_url = closed_meanwhile
    watching = await retrying(onboarding, manager, page)
    await watching.retry_task

    assert remote.orders == {}
    assert watching.progress["iwz"].reason == "rpa_browser_gone"


def test_a_link_tab_passing_sign_in_does_not_start_a_round():
    """The auth link's own tab may go through /login; that is not a new passage."""

    class Context:
        pages: list = []

        def on(self, *args) -> None: ...

    passages: list = []
    watching = watch.Watch("p", "e", Context(), [], None, lambda item: passages.append(item))
    tab = watch.LinkTab(page=object(), target=GATEWAY, order_id=1, order_no="n", state=None)
    watching.links["iwz"] = tab
    watching._note(tab.page, LOGIN)
    watching._note(tab.page, ONBOARDING)
    assert passages == []

    other = object()
    watching._note(other, LOGIN)
    watching._note(other, ONBOARDING)
    assert passages == [watching]
