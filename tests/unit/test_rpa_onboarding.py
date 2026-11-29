"""The connection to the RPA platform: what is asked of it, and what is kept."""

import httpx
import pytest
from cryptography.fernet import Fernet

from camoufox_pm.config import Settings
from camoufox_pm.core import crypto
from camoufox_pm.core.database import StorageManager
from camoufox_pm.core.onboarding import OnboardingError
from camoufox_pm.core.rpa_onboarding import platform
from camoufox_pm.core.rpa_onboarding.store import RpaStore, preview_of
from tests.support import rpa
from tests.support.rpa import INITIAL, KEY, SECOND, URL


@pytest.fixture
async def store(tmp_path):
    storage = StorageManager(str(tmp_path / "rpa.db"))
    await storage.initialize()
    yield RpaStore(storage)
    await storage.close()


@pytest.fixture
def secret_key(monkeypatch):
    """Give the installation a key, or take it away with `secret_key(None)`."""

    def use(key: str | None) -> None:
        chosen = Settings(_env_file=None, secret_key=key)
        monkeypatch.setattr(crypto, "get_settings", lambda: chosen)

    use(Fernet.generate_key().decode())
    return use


@pytest.fixture
def remote(monkeypatch):
    return rpa.install(monkeypatch)


def refusal(call, *arguments) -> OnboardingError:
    with pytest.raises(OnboardingError) as caught:
        call(*arguments)
    return caught.value


# --- the address ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        ("http://127.0.0.1:18000", "http://127.0.0.1:18000"),
        ("  http://localhost:18000/  ", "http://localhost:18000"),
        ("http://[::1]:18000", "http://[::1]:18000"),
        ("https://rpa.example.test", "https://rpa.example.test"),
        ("https://rpa.example.test:8443/", "https://rpa.example.test:8443"),
    ],
)
def test_an_address_is_kept_as_the_platforms_origin(typed, kept):
    assert platform.clean_address(typed) == kept


@pytest.mark.parametrize(
    "typed",
    [
        "",
        "rpa.example.test",
        "ftp://127.0.0.1",
        "http://",
        "http://127.0.0.1:port",
        "http://user:secret@127.0.0.1:18000",
        "http://127.0.0.1:18000/console/",
        "https://rpa.example.test/?next=1",
        "https://rpa.example.test/#top",
    ],
)
def test_what_is_not_a_bare_origin_is_refused(typed):
    failure = refusal(platform.clean_address, typed)

    assert (failure.status_code, failure.code) == (422, "rpa_url_invalid")


@pytest.mark.parametrize(
    "typed", ["http://rpa.example.test:18000", "http://192.168.1.20:18000", "http://10.0.0.5"]
)
def test_only_a_platform_on_this_computer_may_be_reached_without_tls(typed):
    failure = refusal(platform.clean_address, typed)

    assert (failure.status_code, failure.code) == (422, "rpa_https_required")


# --- the key -------------------------------------------------------------------


def test_a_key_is_sent_as_typed_but_for_the_space_around_it():
    assert platform.clean_key(f"  {KEY}\n") == KEY
    # The platform's initial key has no prefix: its form is the platform's to judge.
    assert platform.clean_key(INITIAL) == INITIAL


def test_an_empty_key_is_refused():
    assert refusal(platform.clean_key, "   ").code == "rpa_key_missing"


@pytest.mark.parametrize("typed", ["rpa_1a2b 3c4d", "rpa_1a2b\n3c4d", "rpa_\x00", "k" * 513])
def test_what_no_key_can_be_is_refused(typed):
    failure = refusal(platform.clean_key, typed)

    assert (failure.status_code, failure.code) == (422, "rpa_key_malformed")


# --- asking the platform -------------------------------------------------------


async def test_the_key_goes_in_its_header_and_nowhere_else(remote):
    identity = await platform.read_identity(URL, KEY)

    assert identity == {"key_name": "Desk one", "auth_required": True}
    assert remote.asked == [("GET", f"{URL}/api/admin/api-keys", KEY)]
    assert KEY not in remote.asked[0][1]


async def test_the_initial_key_is_told_by_its_name(remote):
    assert (await platform.read_identity(URL, INITIAL))["key_name"] == "initial"


async def test_a_key_the_platform_does_not_know_is_refused(remote):
    with pytest.raises(platform.KeyRefused) as caught:
        await platform.read_identity(URL, "rpa_unknown_key")

    # Not 401: in this app that means its own sign-in.
    assert (caught.value.status_code, caught.value.code) == (409, "rpa_key_refused")
    assert "rpa_unknown_key" not in str(caught.value)


async def test_a_disabled_key_is_refused(remote):
    remote.disabled.add(KEY)

    with pytest.raises(platform.KeyRefused):
        await platform.read_identity(URL, KEY)


async def test_a_platform_that_checks_no_key_accepts_any_and_names_none(remote):
    remote.auth_required = False

    assert await platform.read_identity(URL, "anything") == {
        "key_name": None,
        "auth_required": False,
    }


async def test_a_platform_that_cannot_be_reached_is_unavailable(remote):
    remote.down = True

    with pytest.raises(OnboardingError) as caught:
        await platform.read_identity(URL, KEY)

    assert (caught.value.status_code, caught.value.code) == (503, "rpa_unavailable")
    assert KEY not in str(caught.value)


async def test_a_platform_that_cannot_look_keys_up_is_unavailable(remote):
    remote.answer = httpx.Response(
        503, json={"error": {"code": "AUTH_STORE_UNAVAILABLE", "message": "x"}}
    )

    with pytest.raises(OnboardingError) as caught:
        await platform.read_identity(URL, KEY)

    assert (caught.value.status_code, caught.value.code) == (503, "rpa_unavailable")


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404, json={"detail": "Not Found"}),
        httpx.Response(200, text="<html>hello</html>"),
        httpx.Response(200, json=["not", "an", "object"]),
        httpx.Response(200, json={"keys": []}),
        httpx.Response(200, json={"auth_required": True, "keys": "none"}),
        httpx.Response(500, text="boom"),
    ],
)
async def test_what_does_not_answer_like_the_platform_is_not_taken_for_it(remote, answer):
    remote.answer = answer

    with pytest.raises(OnboardingError) as caught:
        await platform.read_identity(URL, KEY)

    assert (caught.value.status_code, caught.value.code) == (502, "rpa_response_invalid")


async def test_a_redirect_is_not_followed_with_the_key(remote):
    remote.answer = httpx.Response(
        302, headers={"Location": "https://elsewhere.example.test/api/admin/api-keys"}
    )

    with pytest.raises(OnboardingError) as caught:
        await platform.read_identity(URL, KEY)

    assert caught.value.code == "rpa_response_invalid"
    assert [url for _method, url, _key in remote.asked] == [f"{URL}/api/admin/api-keys"]


# --- what is kept --------------------------------------------------------------


def test_the_preview_never_comes_to_most_of_the_key():
    assert preview_of(KEY) == "rpa_1a2b3c4d…DEFG"
    assert preview_of(INITIAL) == "5f2c9a71d3e8…1c24"
    assert preview_of("sixteen-chars-ok") == "sixt…ok"
    assert preview_of("short") == "…"


async def test_nothing_is_saved_at_first(store):
    assert store.saved() is None
    assert store.credentials() is None


async def test_a_saved_key_is_encrypted_and_only_its_preview_is_shown(store, secret_key):
    store.save(URL, KEY, "Desk one")

    saved = store.saved()
    assert (saved.url, saved.preview, saved.key_name) == (URL, "rpa_1a2b3c4d…DEFG", "Desk one")
    assert saved.encrypted is True and saved.refused_at is None
    assert KEY not in repr(saved)
    kept = store.connection.execute("SELECT key FROM rpa_onboarding_connection").fetchone()["key"]
    assert KEY not in kept
    assert store.credentials() == (URL, KEY)


async def test_without_a_secret_key_the_key_is_kept_as_typed_and_that_is_said(store, secret_key):
    secret_key(None)

    store.save(URL, KEY, None)

    assert store.saved().encrypted is False
    assert store.credentials() == (URL, KEY)


async def test_a_second_save_takes_the_place_of_the_first(store, secret_key):
    store.save(URL, KEY, "Desk one")
    store.refused()

    store.save("https://rpa.example.test", SECOND, "Desk two")

    saved = store.saved()
    assert (saved.url, saved.preview, saved.key_name) == (
        "https://rpa.example.test",
        "rpa_9z8y7x6w…wvut",
        "Desk two",
    )
    assert saved.refused_at is None
    assert (
        store.connection.execute("SELECT COUNT(*) FROM rpa_onboarding_connection").fetchone()[0]
        == 1
    )


async def test_a_refused_key_stays_until_it_is_accepted_again(store, secret_key):
    store.save(URL, KEY, "Desk one")

    store.refused()
    assert store.saved().refused_at is not None
    assert store.credentials() == (URL, KEY), "kept, to be replaced"

    store.accepted("Desk one, renamed")
    saved = store.saved()
    assert saved.refused_at is None and saved.key_name == "Desk one, renamed"
