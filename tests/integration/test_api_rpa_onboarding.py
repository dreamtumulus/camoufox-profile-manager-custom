"""The connection to the RPA platform over the API: the key never comes back."""

import asyncio
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from camoufox_pm.api import dependencies
from camoufox_pm.config import get_settings
from camoufox_pm.core import auth
from camoufox_pm.core.app_settings import set_authentik_password, set_automation_enabled
from camoufox_pm.core.browser_session import BrowserSessionManager
from camoufox_pm.core.rpa_onboarding.store import RpaStore
from tests.support import accounts, rpa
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


# --- the systems -----------------------------------------------------------------


async def systems_of(client):
    response = await client.get(f"{BASE}/systems")
    assert response.status_code == 200
    return response.json()


async def test_systems_cannot_be_read_before_a_connection_is_saved(client, remote):
    response = await client.get(f"{BASE}/systems")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_connection_missing"
    assert remote.asked == []


async def test_the_platforms_systems_come_with_what_is_kept_here(client, remote):
    await save(client)

    answer = await systems_of(client)

    assert answer["problem"] is None
    assert answer["connection"]["saved"] is True and answer["connection"]["refused"] is False
    assert answer["systems"] == [
        {"code": "iwz", "name": "ClaudeGateway", "version": "v1", "open": True, "params": [],
         "params_supported": True, "picked": False, "values": {}},
    ]  # fmt: skip
    assert KEY not in str(answer)


async def test_the_systems_are_read_anew_each_time(client, remote):
    await save(client)
    assert (await systems_of(client))["systems"][0]["open"] is True

    remote.sessions["iwz"] = ("stopped", "v1")
    assert (await systems_of(client))["systems"][0]["open"] is False

    remote.add_system("oneday", "1DayAPI")
    assert [item["code"] for item in (await systems_of(client))["systems"]] == ["iwz", "oneday"]


async def test_a_system_is_ticked_and_stays_ticked(client, remote):
    await save(client)

    response = await client.put(f"{BASE}/systems/iwz/picked", json={"picked": True})

    assert response.status_code == 200
    assert response.json() == {"code": "iwz", "picked": True}
    assert (await systems_of(client))["systems"][0]["picked"] is True
    await client.put(f"{BASE}/systems/iwz/picked", json={"picked": False})
    assert (await systems_of(client))["systems"][0]["picked"] is False


async def test_ticking_asks_the_platform_nothing(client, remote):
    await save(client)
    asked = len(remote.asked)

    await client.put(f"{BASE}/systems/iwz/picked", json={"picked": True})
    await client.put(f"{BASE}/systems/iwz/params", json={"values": {"note": "x"}})

    assert len(remote.asked) == asked


async def test_a_tick_outlasts_the_platform_closing_the_system_or_losing_it(client, remote):
    await save(client)
    await client.put(f"{BASE}/systems/iwz/picked", json={"picked": True})

    remote.sessions.clear()
    closed = (await systems_of(client))["systems"][0]
    assert (closed["open"], closed["picked"]) == (False, True)

    del remote.configured["iwz"]
    assert (await systems_of(client))["systems"] == []

    remote.configured["iwz"] = rpa.configured("ClaudeGateway")
    remote.sessions["iwz"] = ("ready", "v1")
    back = (await systems_of(client))["systems"][0]
    assert (back["open"], back["picked"]) == (True, True)


async def test_a_system_that_appears_later_is_not_ticked(client, remote):
    await save(client)
    await client.put(f"{BASE}/systems/iwz/picked", json={"picked": True})
    remote.add_system("oneday", "1DayAPI")

    found = {item["code"]: item["picked"] for item in (await systems_of(client))["systems"]}

    assert found == {"iwz": True, "oneday": False}


async def test_what_is_filled_in_for_a_system_is_kept_and_comes_back(client, remote):
    await save(client)
    remote.add_system(
        "oneday",
        "1DayAPI",
        schema={
            "type": "object",
            "required": ["node"],
            "properties": {"node": {"enum": ["worker-01", "worker-02"], "type": "string"}},
        },
    )

    response = await client.put(
        f"{BASE}/systems/oneday/params", json={"values": {"node": "worker-02", "note": "第一批"}}
    )

    assert response.status_code == 200
    assert response.json() == {"code": "oneday", "values": {"node": "worker-02", "note": "第一批"}}
    by_code = {item["code"]: item for item in (await systems_of(client))["systems"]}
    assert by_code["oneday"]["values"] == {"node": "worker-02", "note": "第一批"}
    assert by_code["oneday"]["params"][0]["options"] == [
        {"value": "worker-01", "label": "worker-01", "node": None},
        {"value": "worker-02", "label": "worker-02", "node": None},
    ]
    assert by_code["iwz"]["values"] == {}, "each system has its own"


@pytest.mark.parametrize("code", ["IWZ", "1dayapi", "a-b", "x" * 65, "a.b"])
async def test_what_is_not_a_system_code_is_refused(client, remote, code):
    await save(client)

    picked = await client.put(f"{BASE}/systems/{code}/picked", json={"picked": True})
    params = await client.put(f"{BASE}/systems/{code}/params", json={"values": {}})

    assert picked.status_code == 422 and params.status_code == 422


@pytest.mark.parametrize(
    "values",
    [{"k" * 101: "v"}, {"note": "v" * 2001}, {"": "v"}, {f"k{n}": "v" for n in range(51)}],
)
async def test_what_is_too_long_to_keep_is_refused(client, remote, values):
    await save(client)

    response = await client.put(f"{BASE}/systems/iwz/params", json={"values": values})

    assert response.status_code == 422
    assert (await systems_of(client))["systems"][0]["values"] == {}


async def test_a_refused_key_is_the_answer_and_is_noted_on_the_connection(client, remote):
    await save(client)
    remote.disabled.add(KEY)

    answer = await systems_of(client)

    assert answer["problem"] == "rpa_key_refused"
    assert answer["systems"] == []
    assert answer["connection"]["refused"] is True
    assert (await connection_of(client))["refused"] is True


async def test_systems_read_again_with_an_accepted_key_clear_the_refusal(client, remote):
    await save(client)
    remote.disabled.add(KEY)
    await systems_of(client)
    remote.disabled.clear()

    answer = await systems_of(client)

    assert answer["problem"] is None
    assert answer["connection"]["refused"] is False
    assert answer["connection"]["key_name"] == "Desk one", "what it was called is kept"
    assert [item["code"] for item in answer["systems"]] == ["iwz"]


@pytest.mark.parametrize(
    ("failing", "problem"), [("down", "rpa_unavailable"), ("malformed", "rpa_response_invalid")]
)
async def test_a_platform_that_cannot_answer_is_said_and_refuses_nothing(
    client, remote, failing, problem
):
    await save(client)
    before = await connection_of(client)
    if failing == "down":
        remote.down = True
    else:
        remote.answer = httpx.Response(200, text="<html>maintenance</html>")

    answer = await systems_of(client)

    assert answer["problem"] == problem
    assert answer["systems"] == []
    assert answer["connection"] == before
    assert await connection_of(client) == before


async def test_one_read_the_platform_cannot_answer_gives_no_systems_at_all(client, remote):
    await save(client)
    remote.unavailable = "/api/sessions"

    answer = await systems_of(client)

    assert (answer["problem"], answer["systems"]) == ("rpa_unavailable", [])


# --- the configuration scope -------------------------------------------------------


def library():
    """What the account library's rows are put into: the manager, with its storage and folder."""
    return dependencies.get_profile_manager()


def account(group, email, exit_ip="203.0.113.18", ok=True, **more):
    """An account of the account library, in a group, with a proxy that was checked."""
    return accounts.put(library(), group, email, exit_ip=exit_ip, ok=ok, **more)


async def profile_with_email(client, name, email):
    """A profile of the profiles page in a group, with an address: what was onboarded before the library."""
    group_id = (await client.post("/api/v1/groups", json={"name": "Old"})).json()["id"]
    created = (await client.post("/api/v1/profiles", json={"name": name, "group": group_id})).json()
    current = (await client.get(f"/api/v1/profiles/{created['id']}")).json()
    await dependencies.get_storage_manager().db.set_profile_email(
        created["id"], email, current["row_version"]
    )
    return created


async def scope_of(client):
    response = await client.get(f"{BASE}/scope")
    assert response.status_code == 200
    return response.json()


async def choose(client, group_id):
    return await client.put(f"{BASE}/scope", json={"group": group_id})


def onboard(profile, email, system):
    RpaStore(dependencies.get_storage_manager()).record_onboarded(profile["id"], email, system)


async def test_with_no_account_in_the_library_there_is_no_scope(client, remote):
    assert await scope_of(client) == {"groups": [], "group": None, "rows": []}


async def test_a_profile_is_no_account_and_is_not_offered(client, remote):
    # A profile in a group with an address was a row before the account library.
    await profile_with_email(client, "UK 17", "user17@example.com")

    assert await scope_of(client) == {"groups": [], "group": None, "rows": []}


async def test_every_group_of_the_library_is_offered_and_one_is_listed(client, remote):
    first = account("UK", "User17@Example.com", exit_ip="203.0.113.17")
    second = account("UK", "user18@example.com", exit_ip="203.0.113.18")
    account("DE", "de1@example.com")

    scope = await scope_of(client)

    # No connection is saved: the scope is this installation's own, not the platform's.
    assert remote.asked == []
    # A group is told by its name; the one added to last comes first.
    assert scope["groups"] == [
        {"id": "DE", "name": "DE", "size": 1},
        {"id": "UK", "name": "UK", "size": 2},
    ]
    assert scope["group"] == "DE"
    assert (await choose(client, "UK")).json()["rows"] == [
        {
            "profile_id": second["id"],
            "email": "user18@example.com",
            "exit_ip": "203.0.113.18",
            "proxy_ok": True,
            "onboarded": [],
            "last_results": {},
            "last_reasons": {},
        },
        {
            "profile_id": first["id"],
            "email": "User17@Example.com",
            "exit_ip": "203.0.113.17",
            "proxy_ok": True,
            "onboarded": [],
            "last_results": {},
            "last_reasons": {},
        },
    ]


async def test_a_group_with_nothing_left_to_onboard_is_still_offered(client, remote):
    only = account("UK", "user17@example.com")
    onboard(only, "user17@example.com", "iwz")

    scope = await scope_of(client)

    assert scope["groups"] == [{"id": "UK", "name": "UK", "size": 1}]
    assert scope["rows"][0]["onboarded"] == ["iwz"]


async def test_a_proxy_that_failed_its_last_check_is_said_and_keeps_its_exit(client, remote):
    account("UK", "user17@example.com", ok=False)

    row = (await scope_of(client))["rows"][0]

    assert (row["proxy_ok"], row["exit_ip"]) == (False, "203.0.113.18")


async def test_an_account_is_onboarded_system_by_system(client, remote):
    both = account("UK", "user17@example.com")
    one = account("UK", "user18@example.com")
    onboard(both, "User17@Example.com ", "oneday")
    onboard(both, "user17@example.com", "iwz")
    onboard(both, "user17@example.com", "iwz")
    onboard(one, "user18@example.com", "iwz")

    rows = {row["email"]: row["onboarded"] for row in (await scope_of(client))["rows"]}

    assert rows == {"user17@example.com": ["iwz", "oneday"], "user18@example.com": ["iwz"]}


async def test_the_same_address_in_another_group_is_another_account(client, remote):
    british = account("UK", "user17@example.com")
    account("DE", "user17@example.com")
    onboard(british, "user17@example.com", "iwz")

    assert (await choose(client, "UK")).json()["rows"][0]["onboarded"] == ["iwz"]
    assert (await choose(client, "DE")).json()["rows"][0]["onboarded"] == []


async def test_an_account_deleted_and_added_again_is_not_onboarded(client, remote):
    first = account("UK", "user17@example.com")
    onboard(first, "user17@example.com", "iwz")
    record(first, email="user17@example.com")

    accounts.remove(library(), first["id"])
    again = account("UK", "user17@example.com")
    row = (await scope_of(client))["rows"][0]

    assert row["profile_id"] == again["id"] != first["id"]
    assert (row["onboarded"], row["last_results"]) == ([], {})


async def test_what_a_profile_was_onboarded_to_is_no_accounts(client, remote):
    profile = await profile_with_email(client, "UK 17", "user17@example.com")
    onboard(profile, "user17@example.com", "iwz")
    account("UK", "user17@example.com")

    assert (await scope_of(client))["rows"][0]["onboarded"] == []


async def test_the_chosen_group_is_kept_and_its_accounts_are_listed(client, remote):
    account("UK", "user17@example.com")
    german = account("DE", "de1@example.com")
    before = await scope_of(client)
    other = next(item["id"] for item in before["groups"] if item["id"] != before["group"])

    chosen = await choose(client, other)

    assert chosen.status_code == 200
    assert chosen.json()["group"] == other
    assert chosen.json() == await scope_of(client)
    assert {item["id"] for item in chosen.json()["groups"]} == {"UK", "DE"}
    assert (await choose(client, "DE")).json()["rows"][0]["profile_id"] == german["id"]
    assert remote.asked == []


async def test_a_group_the_library_does_not_have_cannot_be_chosen(client, remote):
    account("UK", "user17@example.com")
    # A group of the profiles page is none of the library's, whatever it holds.
    old = (await client.post("/api/v1/groups", json={"name": "Old"})).json()["id"]
    await choose(client, "UK")

    for group in ("no-such-group", old, "Old"):
        refused = await choose(client, group)

        assert refused.status_code == 404
        assert refused.json()["error"]["code"] == "rpa_scope_unavailable"
    assert (await scope_of(client))["group"] == "UK"


async def test_a_chosen_group_that_has_nothing_left_gives_way_to_the_first(client, remote):
    account("UK", "user17@example.com")
    german = account("DE", "de1@example.com")
    await choose(client, "DE")

    accounts.remove(library(), german["id"])
    scope = await scope_of(client)

    assert [item["id"] for item in scope["groups"]] == ["UK"]
    assert scope["group"] == "UK"
    assert [row["email"] for row in scope["rows"]] == ["user17@example.com"]


async def test_a_scope_saved_before_the_library_gives_way_to_the_first(client, remote):
    # What was saved then is a profile group's id, which is no group's name.
    RpaStore(dependencies.get_storage_manager()).set_scope("grp_3f9a1c")
    account("UK", "user17@example.com")

    assert (await scope_of(client))["group"] == "UK"


@pytest.mark.parametrize("body", [{}, {"group": ""}, {"group": "g" * 121}, {"group": 7}])
async def test_what_is_not_a_group_id_is_refused(client, remote, body):
    assert (await client.put(f"{BASE}/scope", json=body)).status_code == 422


# --- the records -------------------------------------------------------------------


def record(profile, result="done", system="iwz", order="IWZ-ACC-1", email=None, reason=None):
    """Note an onboarding, as onboarding does; returns the record's id.

    Of an account, which has no name, or of a profile from before the library.
    """
    return RpaStore(dependencies.get_storage_manager()).add_record(
        profile["id"],
        profile["name"],
        email or profile.get("email") or f"{profile['id']}@example.com",
        system,
        {"iwz": "ClaudeGateway"}.get(system, system),
        result,
        order,
        reason,
    )


async def records_of(client, **params):
    response = await client.get(f"{BASE}/records", params=params)
    assert response.status_code == 200
    return response.json()


async def test_there_are_no_records_before_anything_is_onboarded(client, remote):
    assert await records_of(client) == {"records": [], "total": 0, "left": 0}
    assert remote.asked == []


async def test_a_record_says_who_was_onboarded_where_and_what_came_of_it(client, remote):
    profile = account("UK", "user17@example.com")
    first = record(profile, "failed", order=None)
    second = record(profile, "unknown", order="IWZ-ACC-20261130-000002")

    read = await records_of(client)

    assert (read["total"], read["left"]) == (2, 0)
    assert [item["id"] for item in read["records"]] == [second, first]
    newest = read["records"][0]
    assert datetime.fromisoformat(newest.pop("at").replace("Z", "+00:00")).tzinfo is not None
    assert newest == {
        "id": second,
        "profile_id": profile["id"],
        # An account is called by its address alone.
        "profile_name": "",
        "email": "user17@example.com",
        "system": "iwz",
        "system_name": "ClaudeGateway",
        "order_no": "IWZ-ACC-20261130-000002",
        "result": "unknown",
        "reason": None,
    }
    assert (read["records"][1]["order_no"], read["records"][1]["result"]) == (None, "failed")


async def test_records_come_a_page_at_a_time_from_the_newest(client, remote):
    profile = account("UK", "user17@example.com")
    ids = [record(profile, order=f"IWZ-ACC-{number}") for number in range(1, 251)]

    first = await records_of(client)
    second = await records_of(client, before=first["records"][-1]["id"])
    # One onboarded while the drawer is open does not move the pages already read.
    record(profile, order="IWZ-ACC-late")
    third = await records_of(client, before=second["records"][-1]["id"])

    assert [item["id"] for item in first["records"]] == ids[:149:-1]
    assert (first["total"], first["left"]) == (250, 150)
    assert [item["id"] for item in second["records"]] == ids[149:49:-1]
    assert (second["total"], second["left"]) == (250, 50)
    assert [item["id"] for item in third["records"]] == ids[49::-1]
    assert (third["total"], third["left"]) == (251, 0)
    assert await records_of(client, before=ids[0]) == {"records": [], "total": 251, "left": 0}
    assert [
        item["id"] for item in (await records_of(client, before=ids[5], limit=2))["records"]
    ] == [
        ids[4],
        ids[3],
    ]


async def test_a_record_outlasts_its_account_being_deleted(client, remote):
    kept = account("UK", "user17@example.com")
    deleted = account("UK", "user18@example.com")
    record(kept)
    record(deleted)
    accounts.remove(library(), deleted["id"])

    read = await records_of(client)

    assert [(item["profile_id"], item["email"]) for item in read["records"]] == [
        (deleted["id"], "user18@example.com"),
        (kept["id"], "user17@example.com"),
    ]


async def test_a_record_from_before_the_library_is_kept_with_its_profile_name(client, remote):
    renamed = await profile_with_email(client, "UK 17", "user17@example.com")
    deleted = await profile_with_email(client, "UK 18", "user18@example.com")
    record(renamed, email="user17@example.com")
    record(deleted, email="user18@example.com")
    current = (await client.get(f"/api/v1/profiles/{renamed['id']}")).json()
    changed = await client.put(
        f"/api/v1/profiles/{renamed['id']}",
        json={"name": "UK 17 (old)", "row_version": current["row_version"]},
    )
    assert changed.status_code == 200, changed.text
    await client.delete(f"/api/v1/profiles/{deleted['id']}")
    record(account("UK", "user19@example.com"))

    read = await records_of(client)

    assert [(item["profile_name"], item["email"]) for item in read["records"]] == [
        ("", "user19@example.com"),
        ("UK 18", "user18@example.com"),
        ("UK 17", "user17@example.com"),
    ]


@pytest.mark.parametrize(
    "params", [{"before": 0}, {"before": "x"}, {"limit": 0}, {"limit": 101}, {"limit": "all"}]
)
async def test_what_is_not_a_page_of_records_is_refused(client, remote, params):
    assert (await client.get(f"{BASE}/records", params=params)).status_code == 422


async def test_a_record_has_no_place_for_a_key_a_link_or_a_code(client):
    columns = {
        row["name"]
        for row in dependencies.get_storage_manager().db._connection.execute(
            "SELECT name FROM pragma_table_info('rpa_onboarding_record')"
        )
    }
    assert columns == {
        "id",
        "at",
        "profile_id",
        "profile_name",
        "email",
        "system",
        "system_name",
        "order_no",
        "result",
        "reason",
    }


# --- the casual browser ------------------------------------------------------------


class StandInBrowser:
    """Stands in for the bundled browser; counts how often it was started and closed."""

    def __init__(self):
        self.started: list[dict] = []
        self.closed = 0
        self.fail: Exception | None = None
        self.handlers: dict[str, list] = {}
        handlers = self.handlers
        # The browser as a launch hands it back; `quit_by_hand` fires what it listens for.
        self.context = type(
            "Context",
            (),
            {"on": lambda _self, event, handler: handlers.setdefault(event, []).append(handler)},
        )()

    def quit_by_hand(self):
        for handler in self.handlers.get("close", []):
            handler()

    def launch(self, **options):
        stand_in = self

        class Camoufox:
            async def start(self):
                if stand_in.fail is not None:
                    raise stand_in.fail
                stand_in.started.append(options)
                return stand_in.context

            async def __aexit__(self, *_exc):
                stand_in.closed += 1

        return Camoufox()


@pytest.fixture
def bundled(monkeypatch):
    from camoufox_pm.core import browser_session
    from camoufox_pm.core.rpa_onboarding import firefox

    stand_in = StandInBrowser()
    monkeypatch.setattr(browser_session, "CAMOUFOX_AVAILABLE", True)
    monkeypatch.setattr(browser_session, "AsyncCamoufox", stand_in.launch)
    # One for an installation: every test is an installation of its own.
    monkeypatch.setattr(firefox, "_firefox", None)
    return stand_in


async def firefox_state(client):
    response = await client.get(f"{BASE}/firefox")
    assert response.status_code == 200
    return response.json()


async def test_the_casual_browser_is_closed_at_first(client, remote, bundled):
    assert await firefox_state(client) == {"state": "closed"}
    assert bundled.started == []


async def test_the_casual_browser_is_opened_and_closed(client, remote, bundled, tmp_path):
    opened = await client.post(f"{BASE}/firefox/open")

    assert (opened.status_code, opened.json()) == (200, {"state": "open"})
    assert await firefox_state(client) == {"state": "open"}
    (options,) = bundled.started
    # Its own folder under the installation's data, and no proxy but the system's own.
    assert Path(options["user_data_dir"]).parent == tmp_path / "rpa-firefox"
    assert "proxy" not in options and options["firefox_user_prefs"]["network.proxy.type"] == 5
    # It needs no connection to the RPA platform, and asks it nothing.
    assert remote.asked == []

    closed = await client.post(f"{BASE}/firefox/close")

    assert (closed.status_code, closed.json()) == (200, {"state": "closed"})
    assert await firefox_state(client) == {"state": "closed"}
    assert bundled.closed == 1
    assert list((tmp_path / "rpa-firefox").iterdir()) == []


async def test_only_one_casual_browser_is_opened(client, remote, bundled):
    await client.post(f"{BASE}/firefox/open")

    again = await client.post(f"{BASE}/firefox/open")

    assert (again.status_code, again.json()) == (200, {"state": "open"})
    assert len(bundled.started) == 1
    assert (await client.post(f"{BASE}/firefox/close")).json() == {"state": "closed"}
    assert (await client.post(f"{BASE}/firefox/close")).json() == {"state": "closed"}
    assert bundled.closed == 1


async def test_opening_and_closing_the_casual_browser_are_audited_once_each(
    client, remote, bundled
):
    await client.post(f"{BASE}/firefox/open")
    await client.post(f"{BASE}/firefox/open")
    await client.post(f"{BASE}/firefox/close")
    await client.post(f"{BASE}/firefox/close")

    assert audited("%rpa_firefox") == [("open_rpa_firefox", None), ("close_rpa_firefox", None)]


def audit_trail(like="%rpa_firefox"):
    """Who did what: (actor kind, action, what about)."""
    connection = dependencies.get_storage_manager().db._connection
    return [
        tuple(row)
        for row in connection.execute(
            "SELECT actor_kind, action, object_id FROM audit_events WHERE action LIKE ? ORDER BY id",
            (like,),
        )
    ]


async def test_a_casual_browser_closed_by_hand_is_audited_as_the_systems_doing(
    client, remote, bundled
):
    await client.post(f"{BASE}/firefox/open")

    bundled.quit_by_hand()
    for _ in range(100):
        if (await firefox_state(client))["state"] == "closed":
            break
        await asyncio.sleep(0.01)

    assert await firefox_state(client) == {"state": "closed"}
    opened, closed = audit_trail()
    assert opened[1:] == ("open_rpa_firefox", None)
    assert closed == ("system", "close_rpa_firefox", "window_closed")
    assert opened[0] != "system"
    # Closing it again from the page finds it closed, and adds nothing.
    await client.post(f"{BASE}/firefox/close")
    assert len(audit_trail()) == 2


async def test_a_casual_browser_open_when_the_application_stops_is_audited(client, remote, bundled):
    from camoufox_pm.core.rpa_onboarding import firefox

    await client.post(f"{BASE}/firefox/open")

    await firefox.shutdown()

    assert bundled.closed == 1
    assert audit_trail()[-1] == ("system", "close_rpa_firefox", "application_stopped")
    assert len(audit_trail()) == 2


async def test_a_casual_browser_closed_from_the_page_is_audited_as_whoever_closed_it(
    client, remote, bundled
):
    await client.post(f"{BASE}/firefox/open")
    await client.post(f"{BASE}/firefox/close")

    opened, closed = audit_trail()

    assert closed[1:] == ("close_rpa_firefox", None)
    assert closed[0] == opened[0] != "system"


async def test_a_bundled_browser_that_is_not_installed_is_said(
    client, remote, bundled, monkeypatch
):
    from camoufox_pm.core.browser_session import BrowserLaunchError

    def missing():
        raise BrowserLaunchError("The browser needs setup.")

    monkeypatch.setattr("camoufox_pm.core.browser_install.ensure_browser_ready", missing)

    refused = await client.post(f"{BASE}/firefox/open")

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "rpa_firefox_not_installed"
    assert await firefox_state(client) == {"state": "closed"}
    assert audited("%rpa_firefox") == []


async def test_a_bundled_browser_that_does_not_start_is_said(client, remote, bundled, tmp_path):
    bundled.fail = RuntimeError("no display at /private/secret")

    refused = await client.post(f"{BASE}/firefox/open")

    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "rpa_firefox_failed"
    assert "secret" not in refused.text
    assert await firefox_state(client) == {"state": "closed"}
    assert list((tmp_path / "rpa-firefox").iterdir()) == []


# --- onboarding, step one: the row's browser on claude.ai -----------------------------


class Tab:
    def __init__(self, url="about:blank"):
        self.url = url
        self.fronted = 0
        self.went: list[str] = []
        self.handlers: dict[str, list] = {}
        # The page with the code on it: what it shows, and its Copy code button.
        self.shows = ""
        self.closed = False
        self.listening = False
        self.presses = 0
        self.pressed = asyncio.Event()
        # What the app's goto lands on; None means the address it was given.
        self.goto_to: str | None = None
        #: Who the browser is signed in as, as claude.ai's account endpoint says; None
        #: when it cannot be told (no order is held back for that).
        self.account: str | None = None

    def is_closed(self):
        return self.closed

    def on(self, event, handler):
        self.handlers.setdefault(event, []).append(handler)

    async def bring_to_front(self):
        self.fronted += 1

    async def goto(self, url, **_options):
        self.went.append(url)
        self.moves(self.goto_to or url)

    async def wait_for_load_state(self, *_args, **_kwargs):
        return None

    async def wait_for_selector(self, *_args, **_kwargs):
        return None

    def moves(self, url):
        """Its address changes, by the page's own doing or the person's."""
        self.url = url
        self.listening, self.presses = False, 0
        frame = type("Frame", (), {"url": url, "parent_frame": None})()
        for handler in self.handlers.get("framenavigated", []):
            handler(frame)

    def press(self):
        """Someone presses the page's Copy code button."""
        if self.listening:
            self.presses += 1
            self.pressed.set()

    async def evaluate(self, script):
        from camoufox_pm.core import browser_session
        from camoufox_pm.core.rpa_onboarding import watch

        if script == browser_session._ACCOUNT:
            return {"status": 200, "email": self.account} if self.account else {"status": 401}
        if script == watch.LISTEN:
            self.listening = True
        elif script == watch.TAKEN:
            self.presses = 0
            self.pressed.clear()
        elif script == watch.READ:
            return self.shows
        return None

    async def wait_for_function(self, _script, **_options):
        while self.presses == 0:
            if self.closed:
                raise RuntimeError("Target page, context or browser has been closed")
            await self.pressed.wait()

    async def close(self):
        self.closed = True
        self.pressed.set()


class RowBrowser:
    """Stands in for the browser an account's launch starts: its tabs, and how often it started.

    And for the network a launch asks where the account's proxy comes out now.
    """

    def __init__(self):
        self.started: list[dict] = []
        self.fail: Exception | None = None
        # Where every proxy comes out now, how often that was asked, and whether any answers.
        self.exit = "198.51.100.7"
        self.exit_asked = 0
        self.proxy_down = False
        self.tabs = [Tab()]
        self.listeners: dict[str, list] = {}
        browser = self
        self.context = type(
            "Context",
            (),
            {
                "pages": property(lambda _self: browser.tabs),
                "on": lambda _self, event, handler: browser.listeners.setdefault(event, []).append(
                    handler
                ),
                "new_page": lambda _self: browser.new_tab(),
                "close": lambda _self: browser.close(),
            },
        )()

    def close(self):
        """The whole browser closing: every tab goes, and whoever listens is told."""
        for tab in self.tabs:
            tab.closed = True
        for handler in self.listeners.get("close", []):
            handler()

    async def new_tab(self):
        self.tabs.append(Tab())
        for handler in self.listeners.get("page", []):
            handler(self.tabs[-1])
        return self.tabs[-1]

    def launch(self, **options):
        browser = self

        class Camoufox:
            async def start(self):
                if browser.fail is not None:
                    raise browser.fail
                browser.started.append(options)
                return browser.context

            async def __aexit__(self, *_exc):
                browser.close()
                return None

        return Camoufox()


@pytest.fixture
def row_browser(monkeypatch):
    from camoufox_pm.core import browser_session, host_device, proxy_check

    stand_in = RowBrowser()
    monkeypatch.setattr(browser_session, "CAMOUFOX_AVAILABLE", True)
    monkeypatch.setattr(browser_session, "AsyncCamoufox", stand_in.launch)

    async def exit_of(_proxy, timeout=None):
        stand_in.exit_asked += 1
        if stand_in.proxy_down:
            raise ConnectionError("The proxy did not answer in time.")
        return stand_in.exit, 42

    # The machine is the row's own (accounts.PIN): nothing is resolved at a launch.
    monkeypatch.setattr(proxy_check, "resolve_exit_ip", exit_of)
    monkeypatch.setattr(
        proxy_check,
        "locate",
        lambda ip: proxy_check.ProxyLocation(
            ip=ip, country="US", timezone="America/Chicago", latitude=41.8, longitude=-87.6
        ),
    )
    monkeypatch.setattr(host_device, "host_os", lambda: "macos")
    monkeypatch.setattr(host_device, "screen", lambda: (1440, 900))
    return stand_in


async def open_row(client, profile):
    return await client.post(f"{BASE}/rows/{profile['id']}/open")


async def shown(row_browser):
    """Let the page that is opened in the background get on its way."""
    for _ in range(100):
        if any(tab.went for tab in row_browser.tabs):
            return
        await asyncio.sleep(0.01)


async def a_row(client, email="user17@example.com", **more):
    return account("UK", email, **more)


async def test_onboarding_a_row_opens_its_browser_on_claude(client, remote, row_browser):
    profile = await a_row(client)

    opened = await open_row(client, profile)
    await shown(row_browser)

    assert opened.status_code == 200, opened.text
    assert opened.json() == {
        "profile_id": profile["id"],
        "browser": "launched",
        "url": "https://claude.ai",
        # No connection is saved, so there is no system to watch the browser for.
        "systems": [],
    }
    (options,) = row_browser.started
    # The account's own browser: its data folder in the library's, with a window.
    folder = Path(library().data_dir) / "account-library" / f"account_{profile['id']}"
    assert Path(options["user_data_dir"]) == folder.resolve() and options["headless"] is False
    # Through the account's own proxy, placed by where that comes out now.
    assert options["proxy"]["server"] == "http://192.0.2.1:8000"
    assert options["geoip"] == "198.51.100.7"
    assert options["locale"] == "en-US,en"
    # The screen is the machine's of the row, which tells it from another
    # account; the card is this computer's. Where its window is, is not said.
    assert "window" not in options
    config = options["config"]
    assert (config["screen.width"], config["screen.height"]) == (1920, 1080)
    assert not [key for key in config if key.startswith("webGl")]
    assert "window.screenX" not in config and "window.screenY" not in config
    assert options["config"]["navigator.platform"] == "MacIntel"
    assert options["config"]["navigator.hardwareConcurrency"] == 8
    assert [tab.went for tab in row_browser.tabs] == [["https://claude.ai"]]
    # The first step asks the platform nothing, and writes no record.
    assert remote.asked == []
    assert (await records_of(client))["total"] == 0
    assert audited("open_rpa_row") == [("open_rpa_row", profile["id"])]


async def test_the_press_and_the_browser_it_opened_are_on_the_onboarding_trail(
    client, remote, row_browser, tmp_path
):
    import json

    from camoufox_pm.core.rpa_onboarding import trail

    path = trail.open_in(tmp_path / "trail")
    try:
        profile = await a_row(client)
        await open_row(client, profile)
        await shown(row_browser)
        trail._handler.flush()
        lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    finally:
        trail.close()
        trail._runs.clear()

    assert [(line["step"], line["event"]) for line in lines] == [
        ("press", "pressed"),
        ("press", "systems_chosen"),
        ("launch", "launched"),
        ("watch", "not_watched"),
        ("start_page", "opening"),
        # The page's own task, apart from the press, on the same run.
        ("start_page", "shown"),
        ("sign_in", "skipped"),
    ]
    assert {line["run_id"] for line in lines} == {lines[0]["run_id"]}
    assert {line["profile"] for line in lines} == {profile["id"]}
    assert lines[0]["automation"] is False and lines[0]["trigger"] == "onboard"
    assert lines[1]["systems"] == [] and lines[3]["reason"] == "no_systems"
    assert isinstance(lines[2]["ms"], int)


async def test_a_row_whose_browser_is_running_is_not_started_again(client, remote, row_browser):
    profile = await a_row(client)
    await open_row(client, profile)
    await shown(row_browser)
    tab = row_browser.tabs[0]

    again = await open_row(client, profile)

    assert again.json()["browser"] == "already_running"
    assert len(row_browser.started) == 1
    # Its tab on claude.ai is brought to the front as it is: not loaded again, and no other opened.
    assert tab.fronted == 1 and tab.went == ["https://claude.ai"]
    assert len(row_browser.tabs) == 1


async def test_a_running_browser_without_a_tab_on_claude_gets_one(client, remote, row_browser):
    profile = await a_row(client)
    await open_row(client, profile)
    await shown(row_browser)
    row_browser.tabs[0].url = "https://example.com/inbox"
    row_browser.tabs[0].went.clear()

    again = await open_row(client, profile)
    await shown(row_browser)

    assert again.json()["browser"] == "already_running"
    # The tab that shows something else is left alone.
    assert row_browser.tabs[0].url == "https://example.com/inbox"
    assert [tab.went for tab in row_browser.tabs] == [[], ["https://claude.ai"]]


@pytest.mark.parametrize("on", [True, False])
async def test_the_address_is_entered_only_with_automation_on(
    client, remote, row_browser, monkeypatch, on
):
    from camoufox_pm.core import browser_session

    entered = []

    async def sign_in(page, url, email, sso_password=None, human=None):
        entered.append((email, sso_password))
        return "entered"

    monkeypatch.setattr(browser_session, "_sign_in_with_sso", sign_in)
    monkeypatch.setattr("camoufox_pm.api.routes.rpa_onboarding.automation_enabled", lambda _s: on)
    if on:
        set_authentik_password(dependencies.get_storage_manager(), "shared-secret")
    profile = await a_row(client)
    # Signed out, as a new profile's browser is: claude.ai sends it to its sign-in page.
    row_browser.tabs[0].goto_to = "https://claude.ai/login"

    await open_row(client, profile)
    await shown(row_browser)
    for _ in range(20):
        await asyncio.sleep(0.01)

    assert entered == ([("user17@example.com", "shared-secret")] if on else [])


@pytest.mark.parametrize("which", ["profile", "deleted", "unknown"])
async def test_what_is_no_account_is_not_opened(client, remote, row_browser, which):
    if which == "profile":
        # A profile in a group with an address was a row before the account library.
        profile = await profile_with_email(client, "UK 17", "user17@example.com")
    elif which == "deleted":
        profile = await a_row(client)
        accounts.remove(library(), profile["id"])
    else:
        profile = {"id": "no-such-account"}

    for step in ("open", "retry"):
        refused = await client.post(f"{BASE}/rows/{profile['id']}/{step}")

        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "rpa_row_unavailable"
    assert row_browser.started == []
    assert audited("open_rpa_row") == []


async def test_an_account_whose_proxy_failed_its_last_check_is_opened_all_the_same(
    client, remote, row_browser
):
    profile = await a_row(client, ok=False)

    opened = await open_row(client, profile)

    assert opened.status_code == 200, opened.text
    assert len(row_browser.started) == 1
    # Asked once where it comes out, to place the browser. That is no check: what the
    # account library says of the proxy is left as its last check left it.
    assert row_browser.exit_asked == 1
    assert (await scope_of(client))["rows"][0]["proxy_ok"] is False


@pytest.mark.parametrize(
    ("last", "placed"),
    [
        # Where it came out when last checked is where the browser is placed.
        ({"exit_ip": "203.0.113.18"}, {"geoip": "203.0.113.18"}),
        # Never placed: the timezone that check found, and nothing asked of the address.
        (
            {"exit_ip": None, "proxy_zone": "Europe/London"},
            {"geoip": False, "zone": "Europe/London"},
        ),
        # The timezone chosen for the account stands, whatever the proxy.
        (
            {"exit_ip": None, "zone": "Asia/Tokyo", "proxy_zone": "Europe/London"},
            {"geoip": False, "zone": "Asia/Tokyo"},
        ),
    ],
)
async def test_a_proxy_that_does_not_answer_now_does_not_keep_the_browser_from_opening(
    client, remote, row_browser, last, placed
):
    profile = await a_row(client, **last)
    row_browser.proxy_down = True

    opened = await open_row(client, profile)

    assert opened.status_code == 200, opened.text
    (options,) = row_browser.started
    assert options["geoip"] == placed["geoip"]
    if "zone" in placed:
        assert options["config"]["timezone"] == placed["zone"]


async def test_an_account_being_onboarded_is_taken_and_cannot_be_deleted(
    client, remote, row_browser
):
    profile = await a_row(client)
    manager = library()
    assert accounts.holder(manager, profile["id"]) is None

    await open_row(client, profile)
    await shown(row_browser)

    assert accounts.holder(manager, profile["id"]) == manager.lease_holder
    listed = (await client.get("/api/v1/account-library")).json()["accounts"]
    assert [(item["id"], item["busy"]) for item in listed] == [(profile["id"], True)]
    refused = await client.post("/api/v1/account-library/delete", json={"ids": [profile["id"]]})
    assert refused.json() == {"deleted": [], "skipped": [{"id": profile["id"], "reason": "busy"}]}
    # The heartbeat that renews a profile's lease renews the row's too.
    assert await manager.storage.renew_lease([profile["id"]], manager.lease_holder, 600) == 1

    # Closed, the row is handed back and can be deleted.
    await manager.browser_sessions.close_and_release(profile["id"])

    assert accounts.holder(manager, profile["id"]) is None
    gone = await client.post("/api/v1/account-library/delete", json={"ids": [profile["id"]]})
    assert gone.json() == {"deleted": [profile["id"]], "skipped": []}


async def test_a_browser_that_does_not_start_is_said_as_a_launch_says_it(
    client, remote, row_browser
):
    profile = await a_row(client)
    row_browser.fail = RuntimeError("no display")

    refused = await open_row(client, profile)

    assert refused.status_code == 500
    assert refused.json()["error"]["code"] == "rpa_browser_failed"
    # An administrator is told what the manager said.
    assert "no display" in refused.json()["error"]["message"]
    assert audited("open_rpa_row") == []
    # Nothing is left held: the row is handed back, and the next press starts it.
    assert accounts.holder(library(), profile["id"]) is None
    row_browser.fail = None
    assert (await open_row(client, profile)).json()["browser"] == "launched"


async def test_an_account_open_on_another_instance_is_said(client, remote, row_browser):
    profile = await a_row(client)
    connection = dependencies.get_storage_manager().db._connection
    with connection:
        connection.execute(
            "UPDATE account_library SET locked_by = 'another-instance', "
            "lock_expires = datetime('now', '+600 seconds') WHERE id = ?",
            (profile["id"],),
        )

    refused = await open_row(client, profile)

    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "rpa_browser_locked"
    assert row_browser.started == []


# --- onboarding, step two: from sign-in to onboarding, the authorize link --------------


@pytest.fixture
def fast(monkeypatch):
    from camoufox_pm.core.rpa_onboarding import watch

    monkeypatch.setattr(watch, "RETRY_EVERY", 0.01)
    # One for an installation: every test is an installation of its own.
    monkeypatch.setattr(watch, "_onboarding", None)
    # The link is opened by the session manager's own code; a tab is had by opening one.
    from camoufox_pm.core import browser_session

    async def new_tab(context):
        return await context.new_page()

    monkeypatch.setattr(browser_session, "_new_tab", new_tab)


async def ready(client, *picked):
    """A saved connection, and these systems ticked."""
    assert (await save(client)).status_code == 200
    for code in picked or ("iwz",):
        await client.put(f"{BASE}/systems/{code}/picked", json={"picked": True})


async def progress_of(client):
    response = await client.get(f"{BASE}/progress")
    assert response.status_code == 200
    return response.json()["rows"]


async def settled(client, profile, state, system="iwz"):
    """Wait for a row to come to a state with a system, and return what is said of it."""
    for _ in range(200):
        said = (await progress_of(client)).get(profile["id"], {}).get(system)
        if said and said["state"] == state:
            return said
        await asyncio.sleep(0.01)
    raise AssertionError(f"never {state}: {await progress_of(client)}")


async def onboarded(client, profile, system="iwz"):
    """Wait for the scope to say the profile's account is on the system."""
    for _ in range(200):
        scope = await scope_of(client)
        row = next((item for item in scope["rows"] if item["profile_id"] == profile["id"]), None)
        if row is not None and system in row["onboarded"]:
            return row
        await asyncio.sleep(0.01)
    raise AssertionError(f"never onboarded: {await scope_of(client)}")


async def recorded(client, result):
    """Wait for the newest record to be of this result, and return it."""
    for _ in range(200):
        page = await records_of(client, limit=5)
        if page["records"] and page["records"][0]["result"] == result:
            return page["records"][0]
        await asyncio.sleep(0.01)
    raise AssertionError(f"never a {result} record: {await records_of(client, limit=5)}")


async def sign_in_to_onboarding(row_browser):
    tab = row_browser.tabs[0]
    tab.moves("https://claude.ai/login")
    tab.moves("https://claude.ai/onboarding")


async def test_pressing_onboard_has_the_browser_watched_for_the_chosen_systems(
    client, remote, row_browser, fast
):
    await ready(client)
    profile = await a_row(client)
    asked = len(remote.asked)

    opened = await open_row(client, profile)
    await shown(row_browser)

    assert opened.json()["systems"] == ["iwz"]
    assert await progress_of(client) == {
        profile["id"]: {
            "iwz": {"state": "waiting", "reason": None, "message": None, "order_no": None}
        }
    }
    # The press read the platform's systems; it took no order and asked for no link.
    assert all(method == "GET" for method, _url, _key in remote.asked[asked:])
    assert remote.orders == {}


async def test_from_sign_in_to_onboarding_the_link_is_opened_in_a_new_tab(
    client, remote, row_browser, fast
):
    await ready(client)
    profile = await a_row(client)
    await open_row(client, profile)
    await shown(row_browser)

    await sign_in_to_onboarding(row_browser)
    said = await settled(client, profile, "opened")

    (number,) = remote.orders
    assert said["order_no"] == number
    # A tab beside the one that is on claude.ai, which is left where it is.
    first, second = row_browser.tabs
    assert first.url == "https://claude.ai/onboarding"
    for _ in range(50):
        if second.went:
            break
        await asyncio.sleep(0.01)
    assert second.went == [remote.links[number]]
    assert audited("open_rpa_auth_link") == [("open_rpa_auth_link", profile["id"])]
    # The order is kept; the link is in no table and in no answer.
    dump = "\n".join(dependencies.get_storage_manager().db._connection.iterdump())
    assert number in dump and remote.links[number] not in dump
    assert remote.links[number] not in (await client.get(f"{BASE}/progress")).text
    # Step two writes no record and onboards nothing.
    assert (await records_of(client))["total"] == 0
    assert (await scope_of(client))["rows"][0]["onboarded"] == []


async def test_only_what_is_ticked_open_and_filled_in_is_watched_for(
    client, remote, row_browser, fast
):
    remote.add_system("crm", "CRM pool")
    remote.add_system("closed", "Closed one", session="stopped")
    remote.add_system(
        "needy",
        "Needs a node",
        schema={
            "type": "object",
            "properties": {"node": {"type": "string", "title": "Node"}},
            "required": ["node"],
        },
    )
    await ready(client, "iwz", "closed", "needy")
    profile = await a_row(client)

    opened = await open_row(client, profile)

    # Not ticked, not open on the platform, a required parameter empty: none of those.
    assert opened.json()["systems"] == ["iwz"]

    await client.put(f"{BASE}/systems/needy/params", json={"values": {"node": "worker-01"}})
    again = await open_row(client, profile)
    assert again.json()["systems"] == ["iwz", "needy"]
    await sign_in_to_onboarding(row_browser)
    await settled(client, profile, "opened", "needy")
    # What is filled in goes with the request for the link, not with the order.
    assert [body["params"] for body in remote.link_requests] == [{}, {"node": "worker-01"}]


async def test_a_platform_that_refuses_is_said_in_its_own_words(client, remote, row_browser, fast):
    await ready(client)
    profile = await a_row(client)
    await open_row(client, profile)
    await shown(row_browser)
    remote.refuse_link = (502, "FLOW_STEP_FAILED", "生成授权链接失败: 等待 30 秒超时")

    await sign_in_to_onboarding(row_browser)
    said = await settled(client, profile, "failed")

    assert said["reason"] == "rpa_platform_refused"
    assert said["message"] == "FLOW_STEP_FAILED: 生成授权链接失败: 等待 30 秒超时"
    scope = await scope_of(client)
    row = next(one for one in scope["rows"] if one["profile_id"] == profile["id"])
    assert row["last_reasons"]["iwz"] == "FLOW_STEP_FAILED: 生成授权链接失败: 等待 30 秒超时"
    assert len(row_browser.tabs) == 1


async def test_pressing_onboard_again_on_the_onboarding_page_goes_through_what_failed(
    client, remote, row_browser, fast
):
    await ready(client)
    profile = await a_row(client)
    await open_row(client, profile)
    await shown(row_browser)
    remote.sessions["iwz"] = ("stopped", "v1")
    # Open when Onboard was pressed, closed by the time the browser got to onboarding.
    await sign_in_to_onboarding(row_browser)
    await settled(client, profile, "failed")
    remote.sessions["iwz"] = ("ready", "v1")
    tab = row_browser.tabs[0]
    loaded = list(tab.went)

    again = await open_row(client, profile)
    await settled(client, profile, "opened")

    assert again.json()["browser"] == "already_running"
    assert len(remote.orders) == 2
    # The tab on the onboarding page is neither loaded again nor brought to the front.
    assert tab.went == loaded and tab.fronted == 0
    assert len(row_browser.tabs) == 2


async def test_with_no_system_to_onboard_to_the_browser_is_opened_and_not_watched(
    client, remote, row_browser, fast
):
    await save(client)
    profile = await a_row(client)

    opened = await open_row(client, profile)
    await shown(row_browser)
    await sign_in_to_onboarding(row_browser)
    await asyncio.sleep(0.03)

    assert opened.json() == {
        "profile_id": profile["id"],
        "browser": "launched",
        "url": "https://claude.ai",
        "systems": [],
    }
    assert await progress_of(client) == {} and remote.orders == {}


@pytest.mark.parametrize("failing", ["down", "refused"])
async def test_a_platform_that_cannot_be_read_does_not_keep_the_browser_from_opening(
    client, remote, row_browser, fast, failing
):
    await ready(client)
    profile = await a_row(client)
    if failing == "down":
        remote.down = True
    else:
        remote.disabled.add(KEY)

    opened = await open_row(client, profile)

    assert opened.status_code == 200
    assert opened.json()["systems"] == []
    assert len(row_browser.started) == 1
    assert (await connection_of(client))["refused"] is (failing == "refused")


# --- onboarding, step three: Copy code, and the code handed to the platform ------------


async def link_tab_of(client, remote, row_browser, profile):
    """Steps one and two: the row's browser is signed in, and the link is open in a second tab."""
    await open_row(client, profile)
    await shown(row_browser)
    await sign_in_to_onboarding(row_browser)
    await settled(client, profile, "opened")
    tab = row_browser.tabs[1]
    for _ in range(50):
        if tab.went:
            break
        await asyncio.sleep(0.01)
    return tab


async def authorize(remote, tab):
    """The person agrees on the authorize page: the tab comes to the page that shows the code."""
    (number,) = remote.orders
    tab.shows = (
        f"Authentication code\nPaste this into Claude Code:\n{remote.code_for(number)}\nCopy code"
    )
    tab.moves("https://platform.claude.com/oauth/code/callback?code=x&state=y")
    return number


async def test_copy_code_onboards_the_account_and_closes_the_tab(client, remote, row_browser, fast):
    await ready(client)
    profile = await a_row(client)
    tab = await link_tab_of(client, remote, row_browser, profile)

    number = await authorize(remote, tab)
    await settled(client, profile, "awaiting_copy")
    assert remote.code_requests == []

    tab.press()
    await onboarded(client, profile)
    # The whole browser is closed with the result, so the row is no longer watched.
    assert (await progress_of(client)) == {}

    assert remote.code_requests == [
        {"params": {"code_state": remote.code_for(number)}, "mode": "sync", "order_no": number}
    ]
    # The whole browser is closed, both tabs with it.
    assert all(each.closed for each in row_browser.tabs)
    # The row is onboarded to the system, and there is a record of it.
    scope = await scope_of(client)
    assert scope["rows"][0]["onboarded"] == ["iwz"]
    records = await records_of(client)
    assert records["total"] == 1
    record = records["records"][0]
    assert (
        record["profile_id"],
        record["profile_name"],
        record["email"],
        record["system"],
        record["system_name"],
        record["order_no"],
        record["result"],
        record["reason"],
    ) == (
        profile["id"],
        "",
        "user17@example.com",
        "iwz",
        "ClaudeGateway",
        number,
        "done",
        None,
    )
    assert audited("submit_rpa_auth_code") == [("submit_rpa_auth_code", profile["id"])]
    # The browser is closed with the result, and the account's row handed back.
    assert accounts.holder(library(), profile["id"]) is None
    # The code is in no table and in no answer.
    code = remote.code_for(number)
    dump = "\n".join(dependencies.get_storage_manager().db._connection.iterdump())
    assert code not in dump and code.split("#")[0] not in dump
    for path in ("progress", "records", "scope"):
        assert code.split("#")[0] not in (await client.get(f"{BASE}/{path}")).text


async def test_an_onboarded_row_is_no_longer_watched_for_that_system(
    client, remote, row_browser, fast
):
    await ready(client)
    profile = await a_row(client)
    tab = await link_tab_of(client, remote, row_browser, profile)
    await authorize(remote, tab)
    await settled(client, profile, "awaiting_copy")
    tab.press()
    await onboarded(client, profile)
    assert (await progress_of(client)) == {}

    again = await open_row(client, profile)

    assert again.json()["systems"] == []
    assert len(remote.orders) == 1


@pytest.mark.parametrize(
    ("creates", "state", "result", "message"),
    [
        ("failed", "failed", "failed", "该账号已存在"),
        ("unknown", "unknown", "unknown", "创建超时，结果未知"),
    ],
)
async def test_an_account_that_was_not_created_is_recorded_and_can_be_tried_again(
    client, remote, row_browser, fast, creates, state, result, message
):
    await ready(client)
    profile = await a_row(client)
    remote.creates = creates
    tab = await link_tab_of(client, remote, row_browser, profile)
    await authorize(remote, tab)
    await settled(client, profile, "awaiting_copy")

    tab.press()
    record = await recorded(client, result)

    assert record["reason"] == message
    assert all(each.closed for each in row_browser.tabs)
    assert (await progress_of(client)) == {}
    assert (await scope_of(client))["rows"][0]["onboarded"] == []
    # Not onboarded, so the next press of Onboard is for this system again.
    assert (await open_row(client, profile)).json()["systems"] == ["iwz"]


async def test_a_code_the_platform_refuses_leaves_the_tab_and_writes_no_record(
    client, remote, row_browser, fast
):
    await ready(client)
    profile = await a_row(client)
    tab = await link_tab_of(client, remote, row_browser, profile)
    await authorize(remote, tab)
    await settled(client, profile, "awaiting_copy")
    remote.refuse_code = (409, "BUSINESS_REJECTED", "授权码与当前授权链接不匹配")

    tab.press()
    said = await settled(client, profile, "failed")

    assert said["message"] == "BUSINESS_REJECTED: 授权码与当前授权链接不匹配"
    assert tab.closed is False
    assert (await records_of(client))["total"] == 0
    # Pressed again once the platform takes it, it goes through.
    remote.refuse_code = None
    tab.press()
    await onboarded(client, profile)
    assert all(each.closed for each in row_browser.tabs)


async def test_a_failed_row_can_retry_after_its_own_new_page_loads(
    client, remote, row_browser, fast
):
    await ready(client)
    profile = await a_row(client)
    record(profile, result="failed", order="IWZ-ACC-20261130-000001", email="user17@example.com")
    # Signed in already, as this row's own address: it stays signed in.
    row_browser.tabs[0].account = "user17@example.com"

    response = await client.post(f"{BASE}/rows/{profile['id']}/retry")

    assert response.status_code == 200, response.text
    assert response.json()["systems"] == ["iwz"]
    assert response.json()["url"] == "https://claude.ai/new"
    # It is the app's page that goes to /new, before an order is asked for.
    assert row_browser.tabs[0].went == ["https://claude.ai/new"]
    await settled(client, profile, "opened")
    assert len(remote.orders) == 1
    assert audited("retry_rpa_row") == [("retry_rpa_row", profile["id"])]


async def test_a_retry_that_does_not_load_new_takes_no_order(client, remote, row_browser, fast):
    await ready(client)
    profile = await a_row(client)
    record(profile, result="failed", order="IWZ-ACC-20261130-000001", email="user17@example.com")
    row_browser.tabs[0].goto_to = "https://claude.ai/other"

    response = await client.post(f"{BASE}/rows/{profile['id']}/retry")

    assert response.status_code == 200, response.text
    said = await settled(client, profile, "failed")
    assert said["reason"] == "rpa_page_not_ready"
    assert remote.orders == {}


async def test_automation_off_never_passes_the_authentik_password(
    client, remote, row_browser, fast, monkeypatch
):
    await ready(client)
    profile = await a_row(client)
    storage = dependencies.get_storage_manager()
    set_authentik_password(storage, "shared-secret")
    seen = {}

    def open_start_page(self, profile_id, url, email=None, sso_password=None, human_level="basic"):
        seen.update(email=email, sso_password=sso_password)

    monkeypatch.setattr(BrowserSessionManager, "open_start_page", open_start_page)

    response = await client.post(f"{BASE}/rows/{profile['id']}/open")

    assert response.status_code == 200, response.text
    assert seen == {"email": None, "sso_password": None}


async def test_automation_on_without_a_password_does_not_open_the_browser(
    client, remote, row_browser, fast
):
    await ready(client)
    profile = await a_row(client)
    set_automation_enabled(dependencies.get_storage_manager(), True)

    response = await client.post(f"{BASE}/rows/{profile['id']}/open")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_sso_password_missing"
    assert row_browser.started == []


async def test_automation_on_passes_the_password_to_the_start_page(
    client, remote, row_browser, fast, monkeypatch
):
    await ready(client)
    profile = await a_row(client)
    storage = dependencies.get_storage_manager()
    set_automation_enabled(storage, True)
    set_authentik_password(storage, "shared-secret")
    seen = {}

    def open_start_page(self, profile_id, url, email=None, sso_password=None, human_level="basic"):
        seen.update(email=email, sso_password=sso_password)

    monkeypatch.setattr(BrowserSessionManager, "open_start_page", open_start_page)

    response = await client.post(f"{BASE}/rows/{profile['id']}/open")

    assert response.status_code == 200, response.text
    assert seen == {"email": "user17@example.com", "sso_password": "shared-secret"}


async def test_a_retry_without_a_failed_record_is_refused(client, remote, row_browser, fast):
    await ready(client)
    profile = await a_row(client)

    response = await client.post(f"{BASE}/rows/{profile['id']}/retry")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_retry_not_available"
    assert row_browser.started == []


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
        ("get", "systems", {}),
        ("put", "systems/iwz/picked", {"json": {"picked": True}}),
        ("put", "systems/iwz/params", {"json": {"values": {"note": "x"}}}),
        ("get", "scope", {}),
        ("put", "scope", {"json": {"group": "g1"}}),
        ("get", "records", {}),
        ("get", "firefox", {}),
        ("post", "firefox/open", {}),
        ("post", "firefox/close", {}),
        ("post", "rows/some-profile/open", {}),
        ("get", "progress", {}),
    ):
        response = await getattr(client, method)(f"{BASE}/{path}", **body)
        assert response.status_code == 403, f"{method} {path}"
    assert len(remote.asked) == asked


async def test_an_operator_saves_and_refreshes_the_connection(client, remote, monkeypatch):
    await sign_in(client, "operator", monkeypatch)

    assert (await save(client)).status_code == 200
    assert (await client.post(f"{BASE}/connection/refresh")).status_code == 200
    assert (await connection_of(client))["key_name"] == "Desk one"
    assert (
        await client.put(f"{BASE}/systems/iwz/picked", json={"picked": True})
    ).status_code == 200
    assert (await client.put(f"{BASE}/systems/iwz/params", json={"values": {}})).status_code == 200
    assert [item["picked"] for item in (await systems_of(client))["systems"]] == [True]


async def test_an_operator_sees_every_account(client, remote, monkeypatch):
    first = account("UK", "user17@example.com")
    second = account("UK", "user18@example.com")
    account("DE", "de1@example.com")
    await choose(client, "UK")
    # Nothing is granted: an account is no profile, and no right to one is asked for.
    await sign_in(client, "operator", monkeypatch)

    scope = await scope_of(client)

    assert scope["groups"] == [
        {"id": "DE", "name": "DE", "size": 1},
        {"id": "UK", "name": "UK", "size": 2},
    ]
    assert scope["group"] == "UK"
    assert [row["profile_id"] for row in scope["rows"]] == [second["id"], first["id"]]
    assert (await choose(client, "DE")).status_code == 200


async def test_an_operator_has_the_account_library_itself(client, remote, monkeypatch):
    added = account("UK", "user17@example.com")
    await sign_in(client, "operator", monkeypatch)

    listed = await client.get("/api/v1/account-library")

    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["accounts"]] == [added["id"]]


async def test_an_operator_reads_every_account_s_records_and_the_granted_profiles(
    client, remote, monkeypatch
):
    mine = await profile_with_email(client, "UK 17", "user17@example.com")
    other = await profile_with_email(client, "UK 18", "user18@example.com")
    kept = account("UK", "user19@example.com")
    deleted = account("UK", "user20@example.com")
    ids = [record(mine), record(other), record(kept), record(other), record(deleted)]
    accounts.remove(library(), deleted["id"])
    await sign_in(client, "operator", monkeypatch)
    await dependencies.get_storage_manager().set_profile_grant("member", mine["id"])

    first = await records_of(client, limit=2)
    second = await records_of(client, limit=2, before=first["records"][-1]["id"])

    # Every account's, deleted or not; of the profiles from before, only the one granted.
    assert ([item["id"] for item in first["records"]], first["total"], first["left"]) == (
        [ids[4], ids[2]],
        3,
        1,
    )
    assert ([item["id"] for item in second["records"]], second["total"], second["left"]) == (
        [ids[0]],
        3,
        0,
    )


async def test_an_operator_opens_and_closes_the_casual_browser(
    client, remote, bundled, monkeypatch
):
    await sign_in(client, "operator", monkeypatch)

    assert (await client.post(f"{BASE}/firefox/open")).json() == {"state": "open"}
    assert (await client.post(f"{BASE}/firefox/close")).json() == {"state": "closed"}


async def test_an_operator_opens_any_row(client, remote, row_browser, monkeypatch):
    mine = account("UK", "user17@example.com")
    await sign_in(client, "operator", monkeypatch)

    opened = await open_row(client, mine)

    assert opened.status_code == 200, opened.text
    assert len(row_browser.started) == 1
    connection = dependencies.get_storage_manager().db._connection
    assert [
        tuple(row)
        for row in connection.execute(
            "SELECT actor_username, object_id FROM audit_events WHERE action = 'open_rpa_row'"
        )
    ] == [("member", mine["id"])]


async def test_an_operator_sees_the_progress_of_every_row(
    client, remote, row_browser, fast, monkeypatch
):
    await ready(client)
    mine = account("UK", "user17@example.com")
    other = account("UK", "user18@example.com")
    await open_row(client, other)
    await sign_in(client, "operator", monkeypatch)
    await open_row(client, mine)

    assert set(await progress_of(client)) == {mine["id"], other["id"]}
    # The order an operator's press leads to is taken in the operator's name.
    await sign_in_to_onboarding(row_browser)
    await settled(client, mine, "opened")
    connection = dependencies.get_storage_manager().db._connection
    for _ in range(200):
        named = {
            tuple(row)
            for row in connection.execute(
                "SELECT actor_username, object_id FROM audit_events "
                "WHERE action = 'open_rpa_auth_link'"
            )
        }
        if len(named) == 2:
            break
        await asyncio.sleep(0.01)
    # The stand-in is one browser for both rows, so both came to onboarding: each
    # link is recorded for whoever pressed Onboard on that row.
    assert named == {(None, other["id"]), ("member", mine["id"])}


async def test_the_unversioned_prefix_serves_the_same_routes(client, remote):
    await save(client)

    assert (await client.get("/api/rpa-onboarding/connection")).json()[
        "preview"
    ] == "rpa_1a2b3c4d…DEFG"


# --- the auto-onboarding queue over the API ---------------------------------------


class FakeAutoQueue:
    """Stands in for the queue: the route's checks, not the browsers, are what is tested."""

    def __init__(self, data=None, error=None):
        self.data = data or {"state": "idle", "pause_reason": None, "run": None, "rows": []}
        self.error = error
        self.started: tuple | None = None

    def status(self):
        return self.data

    async def start(self, rows, group_id=""):
        if self.error is not None:
            raise self.error
        if not rows:
            # As the queue itself answers a start with nothing to work.
            from camoufox_pm.core import onboarding_queue

            raise onboarding_queue.QueueError("No rows to onboard", "rpa_no_rows")
        self.started = (rows, group_id)
        return self.data

    async def pause(self, reason="paused"):
        if self.error is not None:
            raise self.error
        return self.data

    async def resume(self):
        if self.error is not None:
            raise self.error
        return self.data

    async def stop(self):
        if self.error is not None:
            raise self.error
        return self.data


def automation_ready() -> None:
    """Automation on and the shared password saved: what a queue needs before anything else."""
    storage = dependencies.get_storage_manager()
    set_automation_enabled(storage, True)
    set_authentik_password(storage, "shared-secret")


async def test_auto_onboarding_is_refused_while_automation_is_off(client, remote):
    response = await client.post(f"{BASE}/auto")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_automation_off"


async def test_auto_onboarding_is_refused_without_the_authentik_password(
    client, remote, monkeypatch
):
    from camoufox_pm.core import onboarding_queue

    set_automation_enabled(dependencies.get_storage_manager(), True)
    await ready(client)
    await a_row(client)
    queue = FakeAutoQueue()
    monkeypatch.setattr(onboarding_queue, "of", lambda _manager: queue)

    response = await client.post(f"{BASE}/auto")

    # Everything else is in place: the password alone keeps the queue from starting.
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_sso_password_missing"
    assert queue.started is None


async def test_auto_onboarding_starts_once_the_authentik_password_is_saved(
    client, remote, monkeypatch
):
    from camoufox_pm.core import onboarding_queue

    set_automation_enabled(dependencies.get_storage_manager(), True)
    await ready(client)
    profile = await a_row(client)
    queue = FakeAutoQueue()
    monkeypatch.setattr(onboarding_queue, "of", lambda _manager: queue)
    assert (await client.post(f"{BASE}/auto")).status_code == 409

    saved = await client.put(
        f"{BASE}/automation/authentik-password", json={"password": "shared-secret"}
    )
    assert saved.status_code == 200, saved.text
    started = await client.post(f"{BASE}/auto")

    assert started.status_code == 200, started.text
    assert queue.started == ([(profile["id"], "user17@example.com")], "UK")


async def test_resuming_is_refused_without_the_authentik_password(client, remote, monkeypatch):
    from camoufox_pm.core import onboarding_queue

    set_automation_enabled(dependencies.get_storage_manager(), True)
    resumed = []

    class Paused(FakeAutoQueue):
        async def resume(self):
            resumed.append(True)
            return self.data

    monkeypatch.setattr(onboarding_queue, "of", lambda _manager: Paused())

    response = await client.post(f"{BASE}/auto/resume")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_sso_password_missing"
    assert resumed == []

    set_authentik_password(dependencies.get_storage_manager(), "shared-secret")
    assert (await client.post(f"{BASE}/auto/resume")).status_code == 200
    assert resumed == [True]


async def test_resuming_with_automation_off_says_automation_not_the_password(client, remote):
    # The real queue: with the switch off it is the switch that is named.
    response = await client.post(f"{BASE}/auto/resume")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_automation_off"


async def test_auto_onboarding_is_refused_without_a_connection(client, remote):
    automation_ready()

    response = await client.post(f"{BASE}/auto")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_connection_missing"


async def test_auto_onboarding_is_refused_with_nothing_to_do(client, remote):
    automation_ready()
    await save(client)

    response = await client.post(f"{BASE}/auto")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_no_rows"


async def test_auto_onboarding_starts_with_the_groups_rows_and_is_readable(
    client, remote, monkeypatch
):
    from camoufox_pm.core import onboarding_queue

    automation_ready()
    await save(client)
    profile = await a_row(client)
    running = {
        "state": "running",
        "pause_reason": None,
        "run": {
            "id": "run-1",
            "state": "running",
            "pause_reason": None,
            "scope_group_id": "g",
            "created_at": "2026-12-01T00:00:00+00:00",
            "started_at": "2026-12-01T00:00:00+00:00",
            "finished_at": None,
            "last_error": None,
        },
        "rows": [
            {
                "position": 0,
                "profile_id": profile["id"],
                "email": "user17@example.com",
                "state": "queued",
                "reason": None,
            }
        ],
    }
    queue = FakeAutoQueue(running)
    monkeypatch.setattr(onboarding_queue, "of", lambda _manager: queue)

    started = await client.post(f"{BASE}/auto")

    assert started.status_code == 200
    assert started.json()["state"] == "running"
    assert queue.started is not None
    rows, group = queue.started
    assert rows == [(profile["id"], "user17@example.com")]
    # The scope is a group of the account library, told by its name.
    assert group == "UK"

    read = await client.get(f"{BASE}/auto")
    assert read.status_code == 200
    assert read.json()["run"]["id"] == "run-1"


async def queued_by_auto(client, monkeypatch):
    """Press auto onboarding with a queue that only notes what it was started with."""
    from camoufox_pm.core import onboarding_queue

    automation_ready()
    queue = FakeAutoQueue()
    monkeypatch.setattr(onboarding_queue, "of", lambda _manager: queue)
    return queue, await client.post(f"{BASE}/auto")


async def test_auto_onboarding_leaves_out_the_accounts_that_are_onboarded_already(
    client, remote, monkeypatch
):
    await ready(client)
    done = await a_row(client, "done@example.com")
    waiting = await a_row(client, "waiting@example.com")
    onboard(done, "done@example.com", "iwz")

    queue, started = await queued_by_auto(client, monkeypatch)

    assert started.status_code == 200, started.text
    # Not queued to be skipped when its turn comes: not in the queue at all.
    assert queue.started == ([(waiting["id"], "waiting@example.com")], "UK")


async def test_an_account_on_one_of_two_systems_is_still_queued(client, remote, monkeypatch):
    remote.add_system("crm", "CRM pool")
    await ready(client, "iwz", "crm")
    half = await a_row(client, "half@example.com")
    whole = await a_row(client, "whole@example.com")
    onboard(half, "half@example.com", "iwz")
    onboard(whole, "whole@example.com", "iwz")
    onboard(whole, "whole@example.com", "crm")

    queue, started = await queued_by_auto(client, monkeypatch)

    assert started.status_code == 200, started.text
    assert queue.started == ([(half["id"], "half@example.com")], "UK")


async def test_a_system_that_is_not_ticked_does_not_keep_an_account_in_the_queue(
    client, remote, monkeypatch
):
    remote.add_system("crm", "CRM pool")
    await ready(client)  # only iwz is ticked; the account is not on crm
    profile = await a_row(client)
    onboard(profile, "user17@example.com", "iwz")

    queue, started = await queued_by_auto(client, monkeypatch)

    assert started.status_code == 409
    assert started.json()["error"]["code"] == "rpa_all_onboarded"
    assert queue.started is None


async def test_the_queue_itself_is_not_started_when_every_account_is_onboarded(client, remote):
    automation_ready()
    await ready(client)
    profile = await a_row(client)
    onboard(profile, "user17@example.com", "iwz")

    # The real queue this time: it is what refuses a start with nothing to work.
    started = await client.post(f"{BASE}/auto")

    assert started.status_code == 409
    assert started.json()["error"]["code"] == "rpa_all_onboarded"
    assert (await client.get(f"{BASE}/auto")).json()["state"] == "idle"


async def test_an_account_onboarded_under_another_address_is_queued(client, remote, monkeypatch):
    await ready(client)
    profile = await a_row(client, "new@example.com")
    # The row was on the system as the address it had before.
    onboard(profile, "old@example.com", "iwz")

    queue, started = await queued_by_auto(client, monkeypatch)

    assert started.status_code == 200, started.text
    assert queue.started == ([(profile["id"], "new@example.com")], "UK")


async def test_a_busy_queue_is_refused(client, remote, monkeypatch):
    from camoufox_pm.core import onboarding_queue

    automation_ready()
    await save(client)
    queue = FakeAutoQueue(error=onboarding_queue.QueueError("busy", "rpa_auto_busy"))
    monkeypatch.setattr(onboarding_queue, "of", lambda _manager: queue)

    response = await client.post(f"{BASE}/auto")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "rpa_auto_busy"


# --- automation: the page's first block ----------------------------------------------


@pytest.fixture
def automation_environment(monkeypatch):
    def use(value: str | None) -> None:
        if value is None:
            monkeypatch.delenv("CPM_AUTOMATION_ENABLED", raising=False)
        else:
            monkeypatch.setenv("CPM_AUTOMATION_ENABLED", value)
        get_settings.cache_clear()

    use(None)
    yield use
    use(None)


async def automation_of(client):
    response = await client.get(f"{BASE}/automation")
    assert response.status_code == 200, response.text
    return response.json()


async def test_automation_is_off_with_nothing_saved_at_first(client, automation_environment):
    assert await automation_of(client) == {
        "enabled": False,
        "locked": False,
        "human_level": "basic",
        "password_saved": False,
    }


async def test_the_switch_is_saved_and_says_which_way_it_went(client, automation_environment):
    on = await client.put(f"{BASE}/automation", json={"enabled": True})

    assert on.status_code == 200 and on.json()["enabled"] is True
    assert (await automation_of(client))["enabled"] is True
    # The Settings page reads the same switch.
    assert (await client.get("/api/v1/system/config")).json()["data"]["automation_enabled"] is True

    off = await client.put(f"{BASE}/automation", json={"enabled": False})

    assert off.json()["enabled"] is False
    assert [action for action, _ in audited("%able_automation")] == [
        "enable_automation",
        "disable_automation",
    ]


@pytest.mark.parametrize("named,effective", [("true", True), ("false", False)])
async def test_the_environment_decides_the_switch_and_a_change_is_refused(
    client, automation_environment, named, effective
):
    automation_environment(named)

    state = await automation_of(client)
    assert (state["enabled"], state["locked"]) == (effective, True)
    refused = await client.put(f"{BASE}/automation", json={"enabled": not effective})
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "rpa_automation_locked"
    assert (await automation_of(client))["enabled"] is effective


@pytest.mark.parametrize("level", ["off", "basic", "realistic"])
async def test_the_human_level_is_saved(client, automation_environment, level):
    response = await client.put(f"{BASE}/automation/human-level", json={"level": level})

    assert response.status_code == 200 and response.json()["human_level"] == level
    assert (await automation_of(client))["human_level"] == level
    assert (await client.get("/api/v1/system/config")).json()["data"]["human_level"] == level
    assert audited("set_human_level") == [("set_human_level", None)]


async def test_the_password_is_saved_but_never_returned(client, automation_environment):
    response = await client.put(
        f"{BASE}/automation/authentik-password", json={"password": "shared-secret"}
    )

    assert response.status_code == 200 and response.json()["password_saved"] is True
    assert "shared-secret" not in response.text
    read = await client.get(f"{BASE}/automation")
    assert read.json()["password_saved"] is True and "shared-secret" not in read.text
    assert audited("set_rpa_authentik_password") == [("set_rpa_authentik_password", None)]


@pytest.mark.parametrize(
    "path,body",
    [
        ("automation", {}),
        ("automation", {"enabled": "maybe"}),
        ("automation", {"enabled": True, "scope": "all"}),
        ("automation/human-level", {}),
        ("automation/human-level", {"level": "superhuman"}),
        ("automation/authentik-password", {}),
        ("automation/authentik-password", {"password": ""}),
        ("automation/authentik-password", {"password": "x", "extra": 1}),
    ],
)
async def test_each_automation_setting_takes_one_plain_answer(
    client, automation_environment, path, body
):
    response = await client.put(f"{BASE}/{path}", json=body)

    assert response.status_code == 422
    assert await automation_of(client) == {
        "enabled": False,
        "locked": False,
        "human_level": "basic",
        "password_saved": False,
    }


async def test_an_operator_reads_and_changes_the_automation(
    client, automation_environment, monkeypatch
):
    await sign_in(client, "operator", monkeypatch)

    # The Settings routes stay the administrator's; the page does not need them.
    assert (await client.get("/api/v1/system/config")).status_code == 403
    assert (await automation_of(client))["enabled"] is False
    assert (await client.put(f"{BASE}/automation", json={"enabled": True})).status_code == 200
    assert (
        await client.put(f"{BASE}/automation/human-level", json={"level": "realistic"})
    ).status_code == 200
    assert (
        await client.put(f"{BASE}/automation/authentik-password", json={"password": "shared"})
    ).status_code == 200
    assert await automation_of(client) == {
        "enabled": True,
        "locked": False,
        "human_level": "realistic",
        "password_saved": True,
    }


async def test_a_viewer_has_no_business_with_the_automation(
    client, automation_environment, monkeypatch
):
    await sign_in(client, "viewer", monkeypatch)

    for method, path, body in (
        ("get", "automation", {}),
        ("put", "automation", {"json": {"enabled": True}}),
        ("put", "automation/human-level", {"json": {"level": "off"}}),
        ("put", "automation/authentik-password", {"json": {"password": "x"}}),
    ):
        response = await getattr(client, method)(f"{BASE}/{path}", **body)
        assert response.status_code == 403, f"{method} {path}"


# --- the log of a press is uploaded once the press is over ----------------------------


@pytest.fixture
async def log_uploads(client, remote, tmp_path, monkeypatch):
    """The uploads as the app starts them, with next to no wait after a run's end."""
    from camoufox_pm.core.rpa_onboarding import log_upload, trail

    monkeypatch.setattr(log_upload, "SETTLE_SECONDS", 0.01)
    monkeypatch.setattr(log_upload, "single_instance", False)
    trail.open_in(tmp_path / "trail")
    await log_upload.start(dependencies.get_profile_manager(), tmp_path / "trail")
    yield remote.client_logs
    await log_upload.stop()
    trail.close()
    trail._runs.clear()


async def uploaded(logs, count=1):
    for _ in range(200):
        if len(logs) >= count:
            return list(logs.values())
        await asyncio.sleep(0.01)
    raise AssertionError(f"{len(logs)} logs were uploaded, not {count}")


async def test_a_press_that_is_refused_is_over_at_once_and_its_log_uploaded(
    client, remote, row_browser, fast, log_uploads
):
    await ready(client)
    profile = await a_row(client)
    set_automation_enabled(dependencies.get_storage_manager(), True)

    response = await client.post(f"{BASE}/rows/{profile['id']}/open")
    assert response.status_code == 409

    (body,) = await uploaded(log_uploads)
    assert (body["account"], body["trigger"]) == ("user17@example.com", "onboard")
    assert (body["result"], body["reason"]) == ("stopped", "rpa_sso_password_missing")
    assert [(line["step"], line["event"]) for line in body["lines"]] == [
        ("press", "pressed"),
        ("press", "refused"),
    ]


async def test_a_retry_that_is_refused_is_uploaded_too(
    client, remote, row_browser, fast, log_uploads
):
    await ready(client)
    profile = await a_row(client)

    response = await client.post(f"{BASE}/rows/{profile['id']}/retry")
    assert response.status_code == 409

    (body,) = await uploaded(log_uploads)
    assert (body["trigger"], body["result"]) == ("retry", "stopped")
    assert body["reason"] == "rpa_retry_not_available"


async def test_a_press_whose_browser_does_not_start_is_uploaded_with_why(
    client, remote, row_browser, fast, log_uploads
):
    await ready(client)
    profile = await a_row(client)
    row_browser.fail = RuntimeError("no display")

    response = await client.post(f"{BASE}/rows/{profile['id']}/open")
    assert response.status_code == 500

    (body,) = await uploaded(log_uploads)
    assert (body["result"], body["reason"]) == ("stopped", "rpa_browser_failed")
    # The system was chosen and never begun: it is listed without a result.
    assert body["systems"] == [{"system": "iwz", "order_no": None, "result": None, "reason": None}]


async def test_a_press_that_is_watched_is_uploaded_when_its_browser_closes(
    client, remote, row_browser, fast, log_uploads
):
    await ready(client)
    profile = await a_row(client)

    assert (await open_row(client, profile)).status_code == 200
    await shown(row_browser)
    await asyncio.sleep(0.1)
    # The browser is open and watched: the press is not over.
    assert log_uploads == {}

    row_browser.close()

    (body,) = await uploaded(log_uploads)
    events = [(line["step"], line["event"]) for line in body["lines"]]
    assert events[0] == ("press", "pressed") and ("watch", "stopped") in events
    assert (body["trigger"], body["result"]) == ("onboard", "stopped")
    # Handed over with the saved key, and the key is nowhere in what was handed over.
    ((_log_id, request),) = remote.client_log_requests
    assert request.headers["x-api-key"] == KEY and KEY.encode() not in request.content


async def test_a_refused_press_of_a_row_that_is_watched_does_not_end_the_run(
    client, remote, row_browser, fast, log_uploads
):
    from camoufox_pm.core.rpa_onboarding import log_upload

    await ready(client)
    profile = await a_row(client)
    assert (await open_row(client, profile)).status_code == 200
    await shown(row_browser)

    # Nothing failed, so there is nothing to retry: refused, while the browser is watched.
    response = await client.post(f"{BASE}/rows/{profile['id']}/retry")
    assert response.status_code == 409

    # The press before it was replaced, and is uploaded; the refused one waits for the browser.
    (first,) = await uploaded(log_uploads)
    assert (first["trigger"], first["reason"]) == ("onboard", "pressed_again")
    await asyncio.sleep(0.1)
    assert len(log_uploads) == 1 and log_upload._settling == {}

    row_browser.close()
    _first, second = await uploaded(log_uploads, 2)
    assert (second["trigger"], second["reason"]) == ("retry", "rpa_retry_not_available")
