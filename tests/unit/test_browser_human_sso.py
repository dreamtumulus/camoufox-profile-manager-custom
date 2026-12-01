"""The sign-in path asks the human-input helpers when automation is on."""

import pytest

from camoufox_pm.core import browser_session as bs


class FakeMouse:
    async def move(self, x, y, steps=None):
        pass

    async def down(self):
        pass

    async def up(self):
        pass


class FakeKeyboard:
    async def type(self, text, delay=None):
        pass

    async def press(self, key):
        pass

    async def insert_text(self, text):
        pass


class FakeLocator:
    def __init__(self, page, kind):
        self.page = page
        self.kind = kind
        self.value = ""

    def filter(self, **kwargs):
        return self

    @property
    def first(self):
        return self

    async def is_visible(self):
        return True

    async def is_enabled(self, timeout=None):
        return True

    async def input_value(self):
        return self.value

    async def fill(self, text):
        self.value = text
        self.page.log.append(("fill", self.kind))

    async def press_sequentially(self, text):
        self.value = text
        self.page.log.append(("typed", self.kind))

    async def inner_text(self):
        return "Continue with SSO"

    async def click(self, timeout=None):
        self.page.log.append(("click", self.kind))

    async def bounding_box(self):
        return {"x": 10, "y": 10, "width": 120, "height": 30}

    async def scroll_into_view_if_needed(self, timeout=None):
        pass

    def locator(self, selector):
        return FakeLocator(self.page, "form-submit")

    async def press(self, key):
        self.page.log.append(("press", key))


class FakePage:
    def __init__(self, url):
        self.url = url
        self.log = []
        self.mouse = FakeMouse()
        self.keyboard = FakeKeyboard()

    def locator(self, selector):
        if selector == bs.EMAIL_FIELD:
            return FakeLocator(self, "email")
        if selector == bs.SSO_BUTTON:
            return FakeLocator(self, "button")
        if selector == bs.AUTHENTIK_IDENTITY:
            return FakeLocator(self, "identity")
        if selector == bs.AUTHENTIK_PASSWORD_ID:
            return FakeLocator(self, "password")
        return FakeLocator(self, "other")

    async def evaluate(self, script):
        return True


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(bs, "SSO_SETTLE", 0.0)
    monkeypatch.setattr(bs, "_POLL", 0.0)
    monkeypatch.setattr(bs, "AUTHENTIK_STEP_WAIT", 1.0)


@pytest.fixture
def human_calls(monkeypatch):
    calls = []

    async def fake_type(page, locator, text, **kwargs):
        calls.append(("type", locator.kind, text))
        locator.value = text
        return "human"

    async def fake_click(page, locator, **kwargs):
        calls.append(("click", locator.kind))
        return "human"

    monkeypatch.setattr(bs, "human_type", fake_type)
    monkeypatch.setattr(bs, "human_click", fake_click)
    return calls


async def test_sso_enters_the_address_and_presses_with_human_input(fast, human_calls, monkeypatch):
    seen = []

    async def fake_authentik(page, email, password):
        seen.append((email, password))
        return "identity entered"

    monkeypatch.setattr(bs, "_authentik_login", fake_authentik)
    page = FakePage("https://claude.ai/login")
    pressed = bs.human_click

    async def press_and_go(page, locator, **kwargs):
        # Pressing SSO takes the page to the identity provider.
        result = await pressed(page, locator, **kwargs)
        page.url = "https://auth.example.com/if/flow/default-authentication-flow/"
        return result

    monkeypatch.setattr(bs, "human_click", press_and_go)

    outcome = await bs._sign_in_with_sso(
        page, "https://claude.ai/login", "me@example.com", sso_password="secret"
    )

    assert "pressed" in outcome
    assert human_calls == [
        ("type", "email", "me@example.com"),
        ("click", "button"),
    ]
    assert ("fill", "email") not in page.log
    assert seen == [("me@example.com", "secret")]


async def test_manual_sign_in_keeps_fill_and_click(fast, human_calls):
    page = FakePage("https://claude.ai/login")

    outcome = await bs._sign_in_with_sso(page, "https://claude.ai/login", "me@example.com")

    assert "pressed" in outcome
    assert ("fill", "email") in page.log
    assert ("click", "button") in page.log
    assert human_calls == []


async def test_authentik_fills_and_clicks_without_human_input(fast, human_calls, monkeypatch):
    page = FakePage("https://auth.example.com/if/flow/default-authentication-flow/")

    answers = iter(
        [
            ("identity", FakeLocator(page, "identity")),
            ("password", FakeLocator(page, "password")),
            ("onboarding", None),
        ]
    )

    async def fake_wait(page, seconds):
        return next(answers)

    monkeypatch.setattr(bs, "_authentik_wait", fake_wait)

    outcome = await bs._authentik_login(page, "me@example.com", "secret")

    assert outcome == "identity entered; password entered and submitted"
    assert human_calls == []
    assert ("fill", "identity") in page.log
    assert ("fill", "password") in page.log
    assert ("click", "form-submit") in page.log


async def test_authentik_keeps_fill_after_the_identity_step(fast, human_calls, monkeypatch):
    page = FakePage("https://auth.example.com/if/flow/default-authentication-flow/")

    answers = iter(
        [
            ("identity", FakeLocator(page, "identity")),
            ("password", FakeLocator(page, "password")),
            ("onboarding", None),
        ]
    )

    async def fake_wait(page, seconds):
        return next(answers)

    monkeypatch.setattr(bs, "_authentik_wait", fake_wait)

    await bs._authentik_login(page, "me@example.com", "secret")

    assert ("fill", "identity") in page.log
    assert ("fill", "password") in page.log
    assert human_calls == []


class LaterField:
    def __init__(self):
        self.calls = 0

    async def is_visible(self):
        self.calls += 1
        return self.calls > 2


async def test_the_sign_in_wait_ends_when_the_form_appears():
    page = FakePage("https://claude.ai/login")
    field = LaterField()

    assert await bs._wait_for_sign_in(page, field, 1.0) is True


class PrefilledPage(FakePage):
    def __init__(self, email):
        super().__init__("https://claude.ai/login")
        self.email_field = FakeLocator(self, "email")
        self.email_field.value = email

    def locator(self, selector):
        if selector == bs.EMAIL_FIELD:
            return self.email_field
        return super().locator(selector)


async def test_an_autofilled_own_address_is_used_without_typing(fast, human_calls, monkeypatch):
    async def fake_authentik(page, email, password):
        return "signed in"

    monkeypatch.setattr(bs, "_authentik_login", fake_authentik)
    page = PrefilledPage("me@example.com")

    outcome = await bs._sign_in_with_sso(
        page, "https://claude.ai/login", "me@example.com", sso_password="secret"
    )

    assert "pressed" in outcome
    assert [call for call in human_calls if call[0] == "type"] == []
    assert ("click", "button") in human_calls


async def test_authentik_is_not_looked_for_while_the_page_is_still_on_claude(
    fast, human_calls, monkeypatch
):
    # Claude's own address field matches Authentik's identity field: until the
    # page has gone to the identity provider, nothing is filled or pressed there.
    seen = []

    async def fake_authentik(page, email, password):
        seen.append(page.url)
        return "identity entered"

    monkeypatch.setattr(bs, "_authentik_login", fake_authentik)
    page = FakePage("https://claude.ai/login")

    outcome = await bs._sign_in_with_sso(
        page, "https://claude.ai/login", "me@example.com", sso_password="secret"
    )

    assert seen == []
    assert outcome.endswith("the page did not reach Authentik")
    assert ("fill", "identity") not in page.log


async def test_authentik_starts_once_the_page_has_left_claude(fast, human_calls, monkeypatch):
    import asyncio

    seen = []

    async def fake_authentik(page, email, password):
        seen.append(page.url)
        return "identity entered"

    monkeypatch.setattr(bs, "_authentik_login", fake_authentik)
    page = FakePage("https://claude.ai/login")

    async def go_later():
        await asyncio.sleep(0.05)
        page.url = "https://auth.example.com/if/flow/default-authentication-flow/"

    moving = asyncio.create_task(go_later())
    outcome = await bs._sign_in_with_sso(
        page, "https://claude.ai/login", "me@example.com", sso_password="secret"
    )
    await moving

    assert seen == ["https://auth.example.com/if/flow/default-authentication-flow/"]
    assert outcome.endswith("identity entered")


async def test_authentik_is_known_by_its_flow_path_on_any_host(fast):
    # The host changes; the path does not.
    for url in (
        "https://auth.xuyan.cyou/if/flow/default-authentication-flow/",
        "https://auth.haidong.live/if/flow/default-authentication-flow/?next=%2F",
        "https://sso.another-one.example/if/flow/default-authentication-flow",
    ):
        assert bs._at_authentik(FakePage(url)), url
    for url in (
        "https://claude.ai/login",
        "https://auth.haidong.live/if/flow/default-enrollment-flow/",
        "https://auth.haidong.live/",
    ):
        assert not bs._at_authentik(FakePage(url)), url


async def test_coming_straight_back_to_onboarding_counts_as_reached(fast):
    assert await bs._reached_authentik(FakePage("https://claude.ai/onboarding"), 0.1)
    assert not await bs._reached_authentik(FakePage("https://claude.ai/login"), 0.05)
    # Leaving claude.ai is not enough: only Authentik's flow path counts.
    assert not await bs._reached_authentik(FakePage("https://elsewhere.example/sso"), 0.05)


async def test_a_page_that_has_left_authentik_is_not_filled(fast, human_calls):
    page = FakePage("https://claude.ai/login")

    kind, field = await bs._authentik_wait(page, 0.1)
    filled = await bs._fill_authentik_password(page, "secret")

    assert (kind, field) == ("left", None)
    assert filled is False
    assert page.log == []


async def test_authentik_login_stops_when_the_page_leaves_authentik(fast, human_calls):
    page = FakePage("https://claude.ai/login")

    outcome = await bs._authentik_login(page, "me@example.com", "secret")

    assert outcome == "the page left Authentik"
    assert page.log == []


class SignedInPage(FakePage):
    """A start page that opened signed in, as `account`; signing out shows the sign-in page."""

    def __init__(self, account):
        super().__init__("https://claude.ai/new")
        self.account = account
        self.went: list[str] = []

    async def evaluate(self, script):
        if script == bs._ACCOUNT:
            return {"status": 200, "email": self.account} if self.account else {"status": 401}
        return True

    async def goto(self, url, **kwargs):
        self.went.append(url)
        if url == bs.CLAUDE_LOGOUT:
            # Claude asks first; only its Log out button signs out.
            self.url = bs.CLAUDE_LOGOUT

    def get_by_role(self, role, name=None, exact=False):
        assert (role, name, exact) == ("button", "Log out", True)
        return ConfirmLogOut(self)

    async def wait_for_url(self, predicate, **kwargs):
        assert predicate(self.url)


class ConfirmLogOut:
    def __init__(self, page):
        self.page = page

    async def is_visible(self):
        return self.page.url == bs.CLAUDE_LOGOUT

    async def is_enabled(self, timeout=None):
        return True

    async def click(self, timeout=None):
        self.page.log.append(("click", "log out"))
        self.page.account = None
        self.page.url = "https://claude.ai/login"


async def test_a_start_page_signed_in_as_this_account_is_left_signed_in(fast, human_calls):
    page = SignedInPage("Me@Example.com")

    outcome = await bs.sign_in_on(page, "https://claude.ai", "me@example.com", "p1")

    assert outcome == "already signed in as this account"
    assert page.went == [] and page.log == []


async def test_a_start_page_signed_in_as_another_account_is_signed_out_first(fast, human_calls):
    page = SignedInPage("previous@example.com")

    outcome = await bs.sign_in_on(page, "https://claude.ai", "me@example.com", "p1")

    assert page.went == [bs.CLAUDE_LOGOUT]
    assert ("click", "log out") in page.log
    # Then signed in with this row's address on the sign-in page it came to.
    assert "pressed" in outcome
    assert ("fill", "email") in page.log
