"""The start page in a real browser: which tab it lands in, and what it leaves alone.

uv run pytest -m browser tests/browser/test_start_page.py
"""

import asyncio

import pytest

from camoufox_pm.core import browser_session
from camoufox_pm.core.browser_session import BrowserSessionManager
from camoufox_pm.core.models import BrowserSettings, Profile
from tests.browser.support import offline_launch


def launch_options(directory) -> dict:
    profile = Profile(name="start page", browser_settings=BrowserSettings(os="windows"))
    options = offline_launch(profile.to_camoufox_launch_options())
    options["headless"] = True
    options["user_data_dir"] = str(directory)
    return options


@pytest.mark.browser
@pytest.mark.asyncio
async def test_start_page_replaces_the_blank_tab_of_a_fresh_window(tmp_path, local_sites):
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        before = [page.url for page in session.context.pages]
        manager.open_start_page("p", local_sites.first)
        await asyncio.wait_for(session.start_page_task, 60)
        # One tab, on the start page: the blank tab was used, not joined by another.
        assert [page.url for page in session.context.pages] == [local_sites.first], before
    finally:
        await manager.close("p")


@pytest.mark.browser
@pytest.mark.asyncio
async def test_start_page_leaves_a_tab_in_use_alone_and_is_not_opened_twice(tmp_path, local_sites):
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        for page in session.context.pages:
            await page.goto(local_sites.second)  # every tab now shows somebody's page
        manager.open_start_page("p", local_sites.first)
        await asyncio.wait_for(session.start_page_task, 60)
        assert sorted(page.url for page in session.context.pages) == sorted(
            [local_sites.first, local_sites.second]
        )

        # Asked again while a tab is on the site: nothing new.
        manager.open_start_page("p", local_sites.first)
        await asyncio.wait_for(session.start_page_task, 60)
        assert len(session.context.pages) == 2
    finally:
        await manager.close("p")


ADDRESS = "miyu.ogura@sso.example"


async def form_state(page) -> tuple[str, str]:
    """What the field holds, and which buttons were pressed, as the page recorded them."""
    return (
        await page.locator("#address").input_value(),
        (await page.locator("#pressed").text_content()).strip(),
    )


@pytest.mark.browser
@pytest.mark.asyncio
async def test_start_page_gets_the_address_and_only_its_sso_button_is_pressed(
    tmp_path, local_sites
):
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        manager.open_start_page("p", local_sites.first + "login", email=ADDRESS)
        await asyncio.wait_for(session.start_page_task, 120)
        (page,) = session.context.pages
        # Entered, and SSO pressed once. "Continue with email" would have sent mail.
        assert await form_state(page) == (ADDRESS, "sso")
    finally:
        await manager.close("p")


@pytest.mark.browser
@pytest.mark.asyncio
async def test_sign_in_form_variants_in_a_real_page(tmp_path, local_sites, monkeypatch):
    monkeypatch.setattr(browser_session, "EMAIL_FIELD_WAIT", 3.0)
    monkeypatch.setattr(browser_session, "SSO_WAIT_AFTER_FILL", 3.0)
    monkeypatch.setattr(browser_session, "SSO_WAIT_AFTER_TYPING", 3.0)
    start = local_sites.first + "login"
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        # A profile without an address: the page opens and nothing on it is touched.
        manager.open_start_page("p", start)
        await asyncio.wait_for(session.start_page_task, 120)
        (page,) = session.context.pages
        assert await form_state(page) == ("", "")

        plain = "miyu.ogura@plain.example"
        other = "someone@sso.example"
        cases = [
            # A form that only reads keys gets the address again as keys.
            (f"{start}?offer=keyup", ADDRESS, (ADDRESS, "sso")),
            # The site takes its time to offer SSO: waited for, then pressed.
            (f"{start}?delay=1500", ADDRESS, (ADDRESS, "sso")),
            # Shown greyed out first: pressed once it is enabled, not before.
            (f"{start}?disabled=1500", ADDRESS, (ADDRESS, "sso")),
            # The page grows under the pointer on its way to the button.
            (f"{start}?shift=400", ADDRESS, (ADDRESS, "sso")),
            # The form sits inside an element that is itself a button and holds the
            # same letters: the SSO button is pressed, not that element's middle.
            (f"{start}?wrap=1", ADDRESS, (ADDRESS, "sso")),
            # No single sign-on for this domain: entered, nothing pressed.
            (start, plain, (plain, "")),
            # A field that already holds something is left alone.
            (f"{start}?held={other}", ADDRESS, (other, "")),
            # Edited after it was entered: SSO is offered, but not for our address.
            (f"{start}?offer=never&edited={other}", ADDRESS, (other, "")),
            # The same form on another site than the start page's.
            (local_sites.second + "login", ADDRESS, ("", "")),
        ]
        for address, email, expected in cases:
            await page.goto(address)
            await browser_session._sign_in_with_sso(page, start, email)
            assert await form_state(page) == expected, address

        # A page with no form at all: the wait ends quietly.
        await page.goto(local_sites.first)
        await browser_session._sign_in_with_sso(page, start, ADDRESS)
        assert page.url == local_sites.first
    finally:
        await manager.close("p")


AUTHENTIK_PASSWORD = "shared-secret"
#: Authentik is known by its flow path, whatever its host: the tests' pages are served there.
AUTHENTIK_URL = "https://auth.example.test/if/flow/default-authentication-flow/"


async def on_authentik(page, html):
    """Show `html` as the page at Authentik's flow address."""

    async def serve(route):
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)

    await page.route(AUTHENTIK_URL, serve)
    await page.goto(AUTHENTIK_URL)


AUTHENTIK_PAGE = """<!doctype html><meta charset=utf-8><title>authentik</title>
<form id=flow>
<input id=identity name=uidField autocomplete=off>
<input id=ak-stage-password-input name=password type=password hidden>
<button type=submit>Log in</button>
</form>
<output id=state></output>
<script>
const form = document.getElementById('flow')
const identity = document.getElementById('identity')
const password = document.getElementById('ak-stage-password-input')
const state = document.getElementById('state')
form.addEventListener('submit', event => {
  event.preventDefault()
  if (!identity.hidden) {
    identity.hidden = true
    password.hidden = false
    state.textContent += 'identity '
  } else {
    state.textContent += 'password '
  }
})
</script>"""


@pytest.mark.browser
@pytest.mark.asyncio
async def test_authentik_identity_and_password_are_entered_and_submitted(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_session, "AUTHENTIK_STEP_WAIT", 2.0)
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        (page,) = session.context.pages
        await on_authentik(page, AUTHENTIK_PAGE)

        outcome = await browser_session._authentik_login(page, ADDRESS, AUTHENTIK_PASSWORD)

        assert outcome == "identity entered; password entered and submitted"
        assert await page.locator("#identity").input_value() == ADDRESS
        assert await page.locator("#ak-stage-password-input").input_value() == AUTHENTIK_PASSWORD
        assert (await page.locator("#state").text_content()).strip() == "identity password"
    finally:
        await manager.close("p")


@pytest.mark.browser
@pytest.mark.asyncio
async def test_authentik_password_page_alone_is_filled_without_an_identity_step(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(browser_session, "AUTHENTIK_STEP_WAIT", 2.0)
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        (page,) = session.context.pages
        await on_authentik(
            page,
            """<!doctype html><form id=flow>
<input id=ak-stage-password-input name=password type=password>
<button type=submit>Log in</button></form><output id=state></output>
<script>
document.getElementById('flow').addEventListener('submit', event => {
  event.preventDefault(); document.getElementById('state').textContent = 'password'
})
</script>""",
        )

        outcome = await browser_session._authentik_login(page, ADDRESS, AUTHENTIK_PASSWORD)

        assert outcome == "password entered and submitted"
        assert await page.locator("input[name=password]").input_value() == AUTHENTIK_PASSWORD
        assert (await page.locator("#state").text_content()).strip() == "password"
    finally:
        await manager.close("p")


@pytest.mark.browser
@pytest.mark.asyncio
async def test_authentik_password_uses_the_shown_stage_not_a_hidden_earlier_one(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(browser_session, "AUTHENTIK_STEP_WAIT", 2.0)
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        (page,) = session.context.pages
        await on_authentik(
            page,
            """<!doctype html><form id=flow>
<input id=old-password name=password type=password hidden>
<input id=ak-stage-password-input name=password type=password>
<button type=submit>Continue</button></form><output id=state></output>
<script>
document.getElementById('flow').addEventListener('submit', event => {
  event.preventDefault(); document.getElementById('state').textContent = 'submitted'
})
</script>""",
        )

        outcome = await browser_session._authentik_login(page, ADDRESS, AUTHENTIK_PASSWORD)

        assert outcome == "password entered and submitted"
        assert await page.locator("#old-password").input_value() == ""
        assert await page.locator("#ak-stage-password-input").input_value() == AUTHENTIK_PASSWORD
        assert (await page.locator("#state").text_content()).strip() == "submitted"
    finally:
        await manager.close("p")


async def on_authentik_in_turn(page, *pages):
    """Show the pages in turn at Authentik's flow address, one per load; the last one stays."""
    served = []

    async def serve(route):
        html = pages[min(len(served), len(pages) - 1)]
        served.append(html)
        await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)

    await page.route(AUTHENTIK_URL, serve)
    await page.goto(AUTHENTIK_URL)
    return served


#: Authentik as it was seen on 2026-12-02: the page came, with no field on it, and stayed so.
AUTHENTIK_EMPTY = "<!doctype html><title>auth.example.test</title><p>&nbsp;</p>"


@pytest.mark.browser
@pytest.mark.asyncio
async def test_authentik_with_no_form_is_loaded_again_twice_and_then_given_up(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(browser_session, "AUTHENTIK_STEP_WAIT", 0.2)
    monkeypatch.setattr(browser_session, "AUTHENTIK_FORM_WAIT", 0.5)
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        (page,) = session.context.pages
        served = await on_authentik_in_turn(page, AUTHENTIK_EMPTY)

        outcome = await browser_session._authentik_login(page, ADDRESS, AUTHENTIK_PASSWORD)

        assert outcome == "no Authentik sign-in form appeared"
        assert browser_session.gave_up(outcome)
        # Loaded at first, and again twice.
        assert len(served) == 3
        assert await page.locator("input").count() == 0
    finally:
        await manager.close("p")


@pytest.mark.browser
@pytest.mark.asyncio
async def test_authentik_that_comes_up_empty_shows_its_form_when_loaded_again(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(browser_session, "AUTHENTIK_STEP_WAIT", 2.0)
    monkeypatch.setattr(browser_session, "AUTHENTIK_FORM_WAIT", 1.0)
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        (page,) = session.context.pages
        served = await on_authentik_in_turn(page, AUTHENTIK_EMPTY, AUTHENTIK_PAGE)

        outcome = await browser_session._authentik_login(page, ADDRESS, AUTHENTIK_PASSWORD)

        assert outcome == "identity entered; password entered and submitted"
        assert not browser_session.gave_up(outcome)
        assert len(served) == 2
        assert (await page.locator("#state").text_content()).strip() == "identity password"
    finally:
        await manager.close("p")


# Authentik's own helper form for password managers: straight under <html>, with
# plain username, password and code inputs. It comes first here, so that a
# selector that does not leave it out would take its inputs for the stage's.
AUTHENTIK_WITH_HELPER = (
    AUTHENTIK_PAGE
    + """
<script>
const helper = document.createElement('form')
for (const [type, name] of [['text', 'username'], ['password', 'password'], ['text', 'code']]) {
  const input = document.createElement('input')
  input.type = type; input.name = name; input.className = 'helper'
  helper.appendChild(input)
}
document.documentElement.insertBefore(helper, document.head)
</script>"""
)


@pytest.mark.browser
@pytest.mark.asyncio
async def test_authentik_s_password_manager_helper_inputs_are_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_session, "AUTHENTIK_STEP_WAIT", 2.0)
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        (page,) = session.context.pages
        await on_authentik(page, AUTHENTIK_WITH_HELPER)
        assert await page.locator("input.helper").count() == 3

        outcome = await browser_session._authentik_login(page, ADDRESS, AUTHENTIK_PASSWORD)

        assert outcome == "identity entered; password entered and submitted"
        assert await page.locator("#identity").input_value() == ADDRESS
        assert await page.locator("#ak-stage-password-input").input_value() == AUTHENTIK_PASSWORD
        assert (await page.locator("#state").text_content()).strip() == "identity password"
        for name in ("username", "password", "code"):
            assert await page.locator(f"input.helper[name={name}]").input_value() == "", name
    finally:
        await manager.close("p")


# Authentik as it answers over a real network: after the identity is submitted
# the identity form stays shown, its button disabled, until the next stage comes.
AUTHENTIK_SLOW_PAGE = """<!doctype html><meta charset=utf-8><title>authentik</title>
<form id=flow>
<input id=identity name=uidField autocomplete=off>
<input id=ak-stage-password-input name=password type=password hidden>
<button id=go type=submit>Log in</button>
</form>
<output id=state></output>
<script>
const form = document.getElementById('flow')
const identity = document.getElementById('identity')
const password = document.getElementById('ak-stage-password-input')
const go = document.getElementById('go')
const state = document.getElementById('state')
form.addEventListener('submit', event => {
  event.preventDefault()
  if (!identity.hidden) {
    state.textContent += 'identity '
    go.disabled = true
    setTimeout(() => {
      identity.hidden = true
      password.hidden = false
      go.disabled = false
    }, 2500)
  } else {
    state.textContent += 'password '
  }
})
</script>"""


@pytest.mark.browser
@pytest.mark.asyncio
async def test_authentik_s_identity_is_entered_once_while_the_next_stage_loads(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(browser_session, "AUTHENTIK_STEP_WAIT", 5.0)
    manager = BrowserSessionManager()
    session = await manager.launch("p", launch_options(tmp_path / "profile"))
    try:
        (page,) = session.context.pages
        await on_authentik(page, AUTHENTIK_SLOW_PAGE)

        outcome = await browser_session._authentik_login(page, ADDRESS, AUTHENTIK_PASSWORD)

        assert outcome == "identity entered; password entered and submitted"
        # Submitted once, not again while the password stage was on its way.
        assert (await page.locator("#state").text_content()).strip() == "identity password"
        assert await page.locator("#ak-stage-password-input").input_value() == AUTHENTIK_PASSWORD
    finally:
        await manager.close("p")
