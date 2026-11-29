"""The connection to the RPA platform over the API: the key never comes back."""

import httpx
import pytest

from camoufox_pm.api import dependencies
from camoufox_pm.config import get_settings
from camoufox_pm.core import auth
from tests.support import rpa
from tests.support.rpa import INITIAL, KEY, SECOND, URL

BASE = "/api/v1/rpa-onboarding"
PASSWORD = "strong-test-password"


@pytest.fixture
def remote(monkeypatch):
    return rpa.install(monkeypatch)


async def save(client, url=URL, key=KEY):
    return await client.put(f"{BASE}/connection", json={"url": url, "key": key})


async def connection_of(client):
    return (await client.get(f"{BASE}/connection")).json()


def audited(like="%rpa_connection"):
    connection = dependencies.get_storage_manager().db._connection
    return [
        tuple(row)
        for row in connection.execute(
            "SELECT action, object_id FROM audit_events WHERE action LIKE ? ORDER BY id", (like,)
        )
    ]


# --- saving ----------------------------------------------------------------------


async def test_nothing_is_saved_at_first(client, remote):
    assert await connection_of(client) == {
        "saved": False,
        "url": "http://127.0.0.1:18000",
        "preview": None,
        "key_name": None,
        "read_at": None,
        "refused": False,
        "refused_at": None,
        "encrypted": None,
    }
    assert remote.asked == [], "reading what is saved does not ask the platform"


async def test_an_accepted_key_is_saved_and_never_comes_back(client, remote):
    response = await save(client)

    assert response.status_code == 200
    saved = response.json()
    assert saved["replaced"] is False
    assert saved["connection"]["saved"] is True
    assert saved["connection"]["url"] == URL
    assert saved["connection"]["preview"] == "rpa_1a2b3c4d…DEFG"
    assert saved["connection"]["key_name"] == "Desk one"
    assert saved["connection"]["refused"] is False
    assert saved["connection"]["read_at"]
    assert remote.asked == [("GET", f"{URL}/api/admin/api-keys", KEY)]
    for answer in (response, await client.get(f"{BASE}/connection")):
        assert KEY not in answer.text
    assert audited() == [("save_rpa_connection", None)]
    connection = dependencies.get_storage_manager().db._connection
    everything = " ".join(
        str(tuple(row)) for row in connection.execute("SELECT * FROM audit_events")
    )
    assert KEY not in everything


async def test_the_address_is_kept_as_the_origin_and_the_key_without_the_space_around_it(
    client, remote
):
    response = await save(client, url=f"  {URL}/ ", key=f" {KEY}\n")

    assert response.status_code == 200
    assert response.json()["connection"]["url"] == URL
    assert remote.asked == [("GET", f"{URL}/api/admin/api-keys", KEY)]


async def test_the_platforms_initial_key_can_be_used(client, remote):
    response = await save(client, key=INITIAL)

    assert response.status_code == 200
    assert response.json()["connection"]["key_name"] == "initial"
    assert response.json()["connection"]["preview"] == "5f2c9a71d3e8…1c24"


async def test_a_platform_that_checks_no_key_is_saved_without_a_name(client, remote):
    remote.auth_required = False

    response = await save(client, key="whatever-was-typed-here-0000")

    assert response.status_code == 200
    assert response.json()["connection"]["key_name"] is None


@pytest.mark.parametrize(
    ("url", "key", "code"),
    [
        ("rpa.example.test", KEY, "rpa_url_invalid"),
        (f"{URL}/console/", KEY, "rpa_url_invalid"),
        ("http://user:secret@127.0.0.1:18000", KEY, "rpa_url_invalid"),
        ("http://rpa.example.test:18000", KEY, "rpa_https_required"),
        (URL, "   ", "rpa_key_missing"),
        (URL, "rpa_1a2b 3c4d", "rpa_key_malformed"),
    ],
)
async def test_what_cannot_be_an_address_or_a_key_is_refused_unasked(
    client, remote, url, key, code
):
    response = await save(client, url=url, key=key)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert remote.asked == [], "nothing is sent anywhere"
    assert (await connection_of(client))["saved"] is False


async def test_a_key_the_platform_refuses_is_not_saved(client, remote):
    response = await save(client, key="rpa_unknown_key_0000")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_key_refused"
    assert "rpa_unknown_key_0000" not in response.text
    assert (await connection_of(client))["saved"] is False
    assert audited() == []


async def test_a_platform_that_cannot_be_reached_saves_nothing(client, remote):
    remote.down = True

    response = await save(client)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "rpa_unavailable"
    assert KEY not in response.text
    assert (await connection_of(client))["saved"] is False


async def test_an_address_that_is_not_the_platform_saves_nothing(client, remote):
    remote.answer = httpx.Response(200, text="<html>some other site</html>")

    response = await save(client)

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "rpa_response_invalid"
    assert (await connection_of(client))["saved"] is False


# --- replacing -------------------------------------------------------------------


async def test_another_key_takes_the_place_of_the_saved_one(client, remote):
    await save(client)

    response = await save(client, key=SECOND)

    assert response.status_code == 200
    assert response.json()["replaced"] is True
    assert response.json()["connection"]["preview"] == "rpa_9z8y7x6w…wvut"
    assert response.json()["connection"]["key_name"] == "Desk two"
    assert audited() == [("save_rpa_connection", None), ("replace_rpa_connection", None)]


@pytest.mark.parametrize("failing", ["refused", "down", "malformed"])
async def test_a_replacement_that_fails_leaves_the_saved_connection_as_it_was(
    client, remote, failing
):
    await save(client)
    before = await connection_of(client)
    key = SECOND
    if failing == "refused":
        key = "rpa_unknown_key_0000"
    elif failing == "down":
        remote.down = True

    response = await save(client, url=URL if failing != "malformed" else "not an address", key=key)

    assert response.status_code in {409, 422, 503}
    assert await connection_of(client) == before
    remote.down = False
    refreshed = await client.post(f"{BASE}/connection/refresh")
    assert refreshed.json()["refused"] is False, (
        "the saved key is still the first one, and still good"
    )
    assert remote.asked[-1][2] == KEY


# --- refreshing ------------------------------------------------------------------


async def test_refreshing_without_a_connection_is_refused_unasked(client, remote):
    response = await client.post(f"{BASE}/connection/refresh")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_connection_missing"
    assert remote.asked == []


async def test_refreshing_asks_the_platform_with_the_saved_key(client, remote):
    await save(client)
    first = (await connection_of(client))["read_at"]
    remote.keys[KEY]["name"] = "Desk one, renamed"

    response = await client.post(f"{BASE}/connection/refresh")

    assert response.status_code == 200
    refreshed = response.json()
    assert refreshed["refused"] is False
    assert refreshed["key_name"] == "Desk one, renamed"
    assert refreshed["read_at"] >= first
    assert remote.asked[-1] == ("GET", f"{URL}/api/admin/api-keys", KEY)
    assert KEY not in response.text


async def test_a_key_disabled_since_is_reported_refused_and_kept(client, remote):
    await save(client)
    remote.disabled.add(KEY)

    response = await client.post(f"{BASE}/connection/refresh")

    assert response.status_code == 200, "the refusal is the answer, not an error"
    refreshed = response.json()
    assert refreshed["saved"] is True and refreshed["refused"] is True
    assert refreshed["refused_at"]
    assert refreshed["preview"] == "rpa_1a2b3c4d…DEFG"
    assert (await connection_of(client))["refused"] is True


async def test_a_refused_key_that_is_enabled_again_is_no_longer_refused(client, remote):
    await save(client)
    remote.disabled.add(KEY)
    await client.post(f"{BASE}/connection/refresh")
    remote.disabled.clear()

    refreshed = (await client.post(f"{BASE}/connection/refresh")).json()

    assert refreshed["refused"] is False and refreshed["refused_at"] is None


async def test_a_refused_key_is_replaced_by_one_the_platform_accepts(client, remote):
    await save(client)
    remote.disabled.add(KEY)
    await client.post(f"{BASE}/connection/refresh")

    response = await save(client, key=SECOND)

    assert response.status_code == 200
    assert response.json()["connection"]["refused"] is False
    assert response.json()["connection"]["preview"] == "rpa_9z8y7x6w…wvut"


@pytest.mark.parametrize(("failing", "status"), [("down", 503), ("malformed", 502)])
async def test_a_refresh_that_cannot_be_answered_changes_nothing(client, remote, failing, status):
    await save(client)
    before = await connection_of(client)
    if failing == "down":
        remote.down = True
    else:
        remote.answer = httpx.Response(200, text="<html>maintenance</html>")

    response = await client.post(f"{BASE}/connection/refresh")

    assert response.status_code == status
    assert await connection_of(client) == before, "an unreachable platform has not refused the key"


# --- who may ---------------------------------------------------------------------


async def sign_in(client, role, monkeypatch):
    monkeypatch.delenv("CPM_API_KEY", raising=False)
    get_settings.cache_clear()
    storage = dependencies.get_storage_manager()
    await storage.create_user(auth.new_user_id(), "admin", auth.hash_password(PASSWORD))
    await storage.create_user(auth.new_user_id(), "member", auth.hash_password(PASSWORD), role=role)
    login = await client.post(
        "/api/v1/auth/login", json={"username": "member", "password": PASSWORD}
    )
    assert login.status_code == 200


async def test_a_viewer_has_no_business_with_the_key(client, remote, monkeypatch):
    await save(client)
    asked = len(remote.asked)
    await sign_in(client, "viewer", monkeypatch)

    for method, path, body in (
        ("get", "connection", {}),
        ("put", "connection", {"json": {"url": URL, "key": SECOND}}),
        ("post", "connection/refresh", {}),
    ):
        response = await getattr(client, method)(f"{BASE}/{path}", **body)
        assert response.status_code == 403, f"{method} {path}"
    assert len(remote.asked) == asked


async def test_an_operator_saves_and_refreshes_the_connection(client, remote, monkeypatch):
    await sign_in(client, "operator", monkeypatch)

    assert (await save(client)).status_code == 200
    assert (await client.post(f"{BASE}/connection/refresh")).status_code == 200
    assert (await connection_of(client))["key_name"] == "Desk one"


async def test_the_unversioned_prefix_serves_the_same_routes(client, remote):
    await save(client)

    assert (await client.get("/api/rpa-onboarding/connection")).json()[
        "preview"
    ] == "rpa_1a2b3c4d…DEFG"
