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


# --- what a flow asks for ------------------------------------------------------


def test_a_flow_that_declares_nothing_asks_for_nothing():
    assert platform.params_of(None) == ([], True)
    assert platform.params_of(rpa.EMPTY_SCHEMA) == ([], True)


def test_text_numbers_and_fixed_choices_become_fields():
    schema = {
        "type": "object",
        "required": ["node"],
        "properties": {
            "node": {"title": "Exit node", "enum": ["worker-01", "worker-02"], "type": "string"},
            "limit": {"type": "integer", "description": "Leave empty for the default"},
            "ratio": {"type": "number"},
            "note": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "title": "Note",
                "default": None,
            },
        },
    }

    fields, supported = platform.params_of(schema)

    assert supported is True
    assert fields == [
        {"key": "node", "label": "Exit node", "type": "select", "required": True,
         "options": [{"value": "worker-01", "label": "worker-01"},
                     {"value": "worker-02", "label": "worker-02"}], "hint": None,
         "placeholder": None},
        {"key": "limit", "label": "limit", "type": "number", "required": False,
         "options": None, "hint": "Leave empty for the default", "placeholder": None},
        {"key": "ratio", "label": "ratio", "type": "number", "required": False,
         "options": None, "hint": None, "placeholder": None},
        {"key": "note", "label": "Note", "type": "text", "required": False,
         "options": None, "hint": None, "placeholder": None},
    ]  # fmt: skip


@pytest.mark.parametrize(
    "field",
    [
        {"type": "object"},
        {"type": "array", "items": {"type": "string"}},
        {"type": "boolean"},
        {"type": "string", "secret": True},
        {"anyOf": [{"type": "string"}, {"type": "integer"}]},
        {},
        "not a schema",
    ],
)
def test_what_a_form_cannot_show_yet_is_said_not_dropped_in_silence(field):
    schema = {"type": "object", "properties": {"name": {"type": "string"}, "odd": field}}

    fields, supported = platform.params_of(schema)

    assert supported is False
    assert [item["key"] for item in fields] == ["name"]


@pytest.mark.parametrize("schema", ["text", ["a"], {"properties": "none"}])
def test_a_schema_that_is_not_one_is_not_supported(schema):
    assert platform.params_of(schema) == ([], False)


# --- the platform's systems ----------------------------------------------------


async def test_the_platform_as_it_is_today_has_one_system_to_onboard_to(remote):
    systems = await platform.read_systems(URL, KEY)

    assert systems == [
        {"code": "iwz", "name": "ClaudeGateway", "version": "v1", "open": True,
         "params": [], "params_supported": True,
         # What to send for an order number, as the flow's own guide gives it.
         "order_apply": {"system": "iwz", "kind": "account"}},
    ]  # fmt: skip
    # The demo system has neither flow, so nothing more is asked about it.
    assert remote.paths() == [
        "/api/systems",
        "/api/admin/systems",
        "/api/sessions",
        "/api/systems/iwz/versions/v1/flows/get_auth_link",
    ]
    assert {key for _method, _url, key in remote.asked} == {KEY}
    assert all(KEY not in url for _method, url, _key in remote.asked)


async def test_another_system_with_both_flows_appears_by_itself(remote):
    remote.add_system(
        "oneday",
        "1DayAPI",
        schema={"type": "object", "required": ["node"], "properties": {"node": {"type": "string"}}},
    )

    systems = await platform.read_systems(URL, KEY)

    assert [item["code"] for item in systems] == ["iwz", "oneday"]
    assert systems[1]["name"] == "1DayAPI"
    assert [item["key"] for item in systems[1]["params"]] == ["node"]
    assert systems[1]["params"][0]["required"] is True


async def test_a_system_with_only_one_of_the_flows_is_not_listed(remote):
    remote.plugins["iwz"] = {"v1": ["get_auth_link"]}

    assert await platform.read_systems(URL, KEY) == []


@pytest.mark.parametrize("flag", ["enabled", "plugin_found", "session_supported"])
async def test_a_system_the_platform_cannot_run_is_not_listed(remote, flag):
    remote.configured["iwz"][flag] = False

    assert await platform.read_systems(URL, KEY) == []


async def test_a_system_that_is_not_configured_on_the_platform_is_not_listed(remote):
    del remote.configured["iwz"]

    assert await platform.read_systems(URL, KEY) == []


@pytest.mark.parametrize(
    ("status", "is_open"),
    [
        ("ready", True),
        ("busy", True),
        ("recovering", True),
        ("starting", False),
        ("stopping", False),
        ("stopped", False),
        ("start_failed", False),
        ("broken", False),
    ],
)
async def test_a_system_is_open_while_its_session_takes_calls(remote, status, is_open):
    remote.sessions["iwz"] = (status, "v1")

    assert (await platform.read_systems(URL, KEY))[0]["open"] is is_open


async def test_a_system_without_a_session_is_listed_and_not_open(remote):
    remote.sessions.clear()

    systems = await platform.read_systems(URL, KEY)

    assert [(item["code"], item["open"]) for item in systems] == [("iwz", False)]


async def test_a_session_of_another_version_does_not_open_the_system(remote):
    remote.sessions["iwz"] = ("ready", "v0")

    assert (await platform.read_systems(URL, KEY))[0]["open"] is False


async def test_a_system_without_a_name_goes_by_its_code(remote):
    remote.configured["iwz"]["name"] = "  "

    assert (await platform.read_systems(URL, KEY))[0]["name"] == "iwz"


async def test_a_parameter_that_cannot_be_shown_marks_the_system(remote):
    remote.schemas["iwz"] = {"type": "object", "properties": {"rules": {"type": "array"}}}

    systems = await platform.read_systems(URL, KEY)

    assert systems[0]["params"] == [] and systems[0]["params_supported"] is False


async def test_reading_systems_with_a_refused_key_is_a_refusal(remote):
    remote.disabled.add(KEY)

    with pytest.raises(platform.KeyRefused):
        await platform.read_systems(URL, KEY)


async def test_reading_systems_from_a_platform_that_is_down_is_unavailable(remote):
    remote.down = True

    with pytest.raises(OnboardingError) as caught:
        await platform.read_systems(URL, KEY)

    assert (caught.value.status_code, caught.value.code) == (503, "rpa_unavailable")


@pytest.mark.parametrize("path", ["/api/systems", "/api/admin/systems", "/api/sessions"])
async def test_one_read_the_platform_cannot_answer_fails_the_whole(remote, path):
    remote.unavailable = path

    with pytest.raises(OnboardingError) as caught:
        await platform.read_systems(URL, KEY)

    assert caught.value.code == "rpa_unavailable", "half a list would pass for the whole"


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, json={"systems": "none"}),
        httpx.Response(200, json={"systems": ["iwz"]}),
        httpx.Response(200, json={"other": []}),
        httpx.Response(404, json={"detail": "Not Found"}),
    ],
)
async def test_systems_that_do_not_come_as_the_platform_gives_them_are_not_taken(remote, answer):
    remote.answer = answer

    with pytest.raises(OnboardingError) as caught:
        await platform.read_systems(URL, KEY)

    assert caught.value.code == "rpa_response_invalid"


# --- what is ticked and filled in ----------------------------------------------


async def test_nothing_is_ticked_or_filled_in_at_first(store):
    assert store.picked() == set()
    assert store.values() == {}


async def test_ticks_are_kept_by_system(store):
    store.set_picked("iwz", True)
    store.set_picked("oneday", True)
    store.set_picked("iwz", True)

    assert store.picked() == {"iwz", "oneday"}

    store.set_picked("iwz", False)
    store.set_picked("never", False)

    assert store.picked() == {"oneday"}


async def test_what_is_filled_in_is_kept_by_system_and_replaced_whole(store):
    store.save_values("oneday", {"node": "worker-01", "note": "第一批"})
    store.save_values("iwz", {})

    assert store.values() == {"oneday": {"node": "worker-01", "note": "第一批"}, "iwz": {}}

    store.save_values("oneday", {"node": "worker-02"})

    assert store.values()["oneday"] == {"node": "worker-02"}


# --- an order number, and the authorize link ------------------------------------


async def test_an_order_number_is_asked_for_as_the_flows_guide_says(remote):
    number = await platform.apply_order(URL, KEY, {"system": "iwz", "kind": "account"})

    assert number == "IWZ-ACC-20261130-000001"
    assert remote.orders[number]["status"] == "issued"
    method, url, key = remote.asked[-1]
    assert (method, httpx.URL(url).path, key) == ("POST", "/api/orders", KEY)


async def test_the_link_is_asked_for_with_the_number_beside_the_parameters(remote):
    number = await platform.apply_order(URL, KEY, {"system": "iwz", "kind": "account"})

    kind, link = await platform.get_auth_link(URL, KEY, "iwz", "v1", number, {})

    assert kind == "link" and link == remote.links[number]
    # The number is not a parameter; the call waits for its result and makes no task.
    assert remote.link_requests == [{"params": {}, "mode": "sync", "order_no": number}]
    assert httpx.URL(remote.asked[-1][1]).path == (
        "/api/systems/iwz/versions/v1/flows/get_auth_link/execute"
    )


async def test_an_order_behind_another_is_queued_and_asked_for_again(remote):
    number = await platform.apply_order(URL, KEY, {"system": "iwz", "kind": "account"})
    remote.queued["iwz"] = 1

    assert await platform.get_auth_link(URL, KEY, "iwz", "v1", number, {}) == ("queued", None)
    kind, link = await platform.get_auth_link(URL, KEY, "iwz", "v1", number, {})

    assert kind == "link" and link


async def test_an_order_that_has_its_result_is_said_to_be_settled(remote):
    remote.answer = httpx.Response(
        200, json={"result": {"order_no": "IWZ-ACC-1", "status": "succeeded"}}
    )

    assert await platform.get_auth_link(URL, KEY, "iwz", "v1", "IWZ-ACC-1", {}) == (
        "settled",
        "succeeded",
    )


@pytest.mark.parametrize(
    ("refused", "code"),
    [
        ((409, "SESSION_NOT_READY", "会话未启动"), "SESSION_NOT_READY"),
        ((502, "FLOW_STEP_FAILED", "生成授权链接失败"), "FLOW_STEP_FAILED"),
        ((503, "SESSION_BUSY_TIMEOUT", "排队超时"), "SESSION_BUSY_TIMEOUT"),
    ],
)
async def test_what_the_platform_refuses_is_kept_in_its_own_words(remote, refused, code):
    number = await platform.apply_order(URL, KEY, {"system": "iwz", "kind": "account"})
    remote.refuse_link = refused

    with pytest.raises(platform.PlatformRefused) as error:
        await platform.get_auth_link(URL, KEY, "iwz", "v1", number, {})

    assert error.value.code == "rpa_platform_refused"
    assert error.value.platform_code == code
    assert str(error.value) == refused[2]


async def test_a_key_refused_while_acting_is_a_refused_key(remote):
    remote.disabled.add(KEY)

    with pytest.raises(platform.KeyRefused):
        await platform.apply_order(URL, KEY, {"system": "iwz", "kind": "account"})


async def test_a_platform_that_cannot_be_reached_while_acting_is_unavailable(remote):
    remote.down = True

    with pytest.raises(OnboardingError) as error:
        await platform.apply_order(URL, KEY, {"system": "iwz", "kind": "account"})

    assert (error.value.status_code, error.value.code) == (503, "rpa_unavailable")


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=[]),
        httpx.Response(201, json={"order": "x"}),
        httpx.Response(500, json={"detail": "boom"}),
    ],
)
async def test_what_does_not_answer_like_the_platform_gives_no_order(remote, answer):
    remote.answer = answer

    with pytest.raises(OnboardingError) as error:
        await platform.apply_order(URL, KEY, {"system": "iwz", "kind": "account"})

    assert error.value.code == "rpa_response_invalid"


async def code_ready(remote):
    """An order with its link taken, and the code the sign-in site would show for it."""
    number = await platform.apply_order(URL, KEY, {"system": "iwz", "kind": "account"})
    await platform.get_auth_link(URL, KEY, "iwz", "v1", number, {})
    return number, remote.code_for(number)


async def test_the_code_is_handed_over_with_the_orders_number(remote):
    number, code = await code_ready(remote)

    assert await platform.submit_auth_code(URL, KEY, "iwz", "v1", number, code) == (
        "succeeded",
        None,
    )
    assert remote.code_requests == [
        {"params": {"code_state": code}, "mode": "sync", "order_no": number}
    ]
    assert httpx.URL(remote.asked[-1][1]).path == (
        "/api/systems/iwz/versions/v1/flows/submit_auth_code/execute"
    )
    # In the body, never in the address.
    assert all(code not in url for _method, url, _key in remote.asked)


@pytest.mark.parametrize(
    ("creates", "came"),
    [("failed", ("failed", "该账号已存在")), ("unknown", ("unknown", "创建超时，结果未知"))],
)
async def test_an_account_not_created_comes_back_with_why(remote, creates, came):
    number, code = await code_ready(remote)
    remote.creates = creates

    assert await platform.submit_auth_code(URL, KEY, "iwz", "v1", number, code) == came


async def test_a_code_that_is_not_the_links_is_refused_in_the_platforms_words(remote):
    number, _code = await code_ready(remote)

    with pytest.raises(platform.PlatformRefused) as error:
        await platform.submit_auth_code(URL, KEY, "iwz", "v1", number, "wrong#state")

    assert (error.value.platform_code, error.value.platform_status) == ("BUSINESS_REJECTED", 409)
    assert str(error.value) == "授权码与当前授权链接不匹配"


async def test_an_answer_without_a_result_is_not_taken_for_one(remote):
    remote.answer = httpx.Response(200, json={"result": {"order_no": "X", "status": "queued"}})

    with pytest.raises(OnboardingError) as error:
        await platform.submit_auth_code(URL, KEY, "iwz", "v1", "X", "c#s")

    assert error.value.code == "rpa_response_invalid"


async def test_an_order_says_where_it_stands(remote):
    number, code = await code_ready(remote)

    assert await platform.read_order(URL, KEY, number) == "processing"
    await platform.submit_auth_code(URL, KEY, "iwz", "v1", number, code)
    assert await platform.read_order(URL, KEY, number) == "succeeded"
    assert (remote.asked[-1][0], httpx.URL(remote.asked[-1][1]).path) == (
        "GET",
        f"/api/orders/{number}",
    )


@pytest.mark.parametrize(
    ("order", "apply"),
    [
        ({"apply": {"system": "iwz", "kind": "account"}}, {"system": "iwz", "kind": "account"}),
        (None, None),
        ({}, None),
        ({"apply": {}}, None),
        ({"apply": {"system": 7}}, None),
        ("account", None),
    ],
)
def test_what_to_send_for_an_order_is_taken_from_the_guide_or_not_at_all(order, apply):
    assert platform._order_apply(order) == apply


FIELDS = [
    {"key": "node", "type": "select", "required": True},
    {"key": "limit", "type": "number", "required": False},
    {"key": "note", "type": "text", "required": False},
]


@pytest.mark.parametrize(
    ("values", "sent"),
    [
        ({"node": "worker-01"}, {"node": "worker-01"}),
        ({"node": " worker-01 ", "limit": "3", "note": ""}, {"node": "worker-01", "limit": 3}),
        ({"node": "w", "limit": "2.5", "note": "x"}, {"node": "w", "limit": 2.5, "note": "x"}),
        # A required one is missing, or a number is not one: not to be onboarded to yet.
        ({}, None),
        ({"node": "  "}, None),
        ({"node": "w", "limit": "many"}, None),
    ],
)
def test_what_is_filled_in_is_sent_as_the_flow_takes_it(values, sent):
    system = {"params": FIELDS, "params_supported": True}

    assert platform.params_for(system, values) == sent


def test_a_system_no_form_can_show_is_not_onboarded_to():
    assert platform.params_for({"params": [], "params_supported": False}, {}) is None
    assert platform.params_for({"params": [], "params_supported": True}, {"stray": "x"}) == {}


# --- the table of orders -------------------------------------------------------


async def test_orders_made_while_the_table_checked_its_states_are_carried_over(tmp_path):
    """The table first held `state` to three values; the later steps have more."""
    import sqlite3

    from camoufox_pm.core.rpa_onboarding.store import initialize_tables

    connection = sqlite3.connect(tmp_path / "old.db")
    connection.row_factory = sqlite3.Row
    connection.execute("""
        CREATE TABLE rpa_onboarding_order (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL,
            profile_id TEXT NOT NULL,
            email TEXT NOT NULL,
            system TEXT NOT NULL,
            order_no TEXT,
            state TEXT NOT NULL CHECK (state IN ('fetching', 'opened', 'failed')),
            reason TEXT
        )
    """)
    connection.execute(
        "CREATE INDEX rpa_onboarding_order_profile ON rpa_onboarding_order (profile_id, id)"
    )
    connection.execute(
        "INSERT INTO rpa_onboarding_order VALUES "
        "(7, 't1', 't2', 'p18', 'user18@example.com', 'iwz', 'IWZ-ACC-1', 'opened', NULL)"
    )
    connection.commit()

    initialize_tables(connection)
    initialize_tables(connection)

    (row,) = connection.execute("SELECT * FROM rpa_onboarding_order").fetchall()
    assert dict(row) == {
        "id": 7,
        "created_at": "t1",
        "updated_at": "t2",
        "profile_id": "p18",
        "email": "user18@example.com",
        "system": "iwz",
        "order_no": "IWZ-ACC-1",
        "state": "opened",
        "reason": None,
    }
    # The later states are taken, and the next id goes on from where it was.
    connection.execute("UPDATE rpa_onboarding_order SET state = 'succeeded' WHERE id = 7")
    cursor = connection.execute(
        "INSERT INTO rpa_onboarding_order (created_at, updated_at, profile_id, email, system, "
        "state) VALUES ('t', 't', 'p', 'e', 's', 'submitting')"
    )
    assert cursor.lastrowid == 8
    names = {r[0] for r in connection.execute("SELECT name FROM sqlite_master")}
    assert "rpa_onboarding_order_profile" in names and "rpa_onboarding_order_old" not in names
    connection.close()


async def test_records_made_before_their_reason_was_kept_are_carried_over(tmp_path):
    """The reason column was added later; the rows made before it stay as they were."""
    import sqlite3

    from camoufox_pm.core.rpa_onboarding.store import initialize_tables

    connection = sqlite3.connect(tmp_path / "old.db")
    connection.row_factory = sqlite3.Row
    connection.execute("""
        CREATE TABLE rpa_onboarding_record (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            at TIMESTAMP NOT NULL,
            profile_id TEXT NOT NULL,
            profile_name TEXT NOT NULL,
            email TEXT NOT NULL,
            system TEXT NOT NULL,
            system_name TEXT NOT NULL,
            order_no TEXT,
            result TEXT NOT NULL CHECK (result IN ('done', 'failed', 'unknown'))
        )
    """)
    connection.execute(
        "CREATE INDEX rpa_onboarding_record_profile ON rpa_onboarding_record (profile_id, id)"
    )
    connection.execute(
        "INSERT INTO rpa_onboarding_record "
        "(id, at, profile_id, profile_name, email, system, system_name, order_no, result) "
        "VALUES (3, 't', 'p18', 'UK 18', 'u@example.com', 'iwz', 'ClaudeGateway', 'IWZ-1', "
        "'failed')"
    )
    connection.commit()

    initialize_tables(connection)
    initialize_tables(connection)

    row = dict(connection.execute("SELECT * FROM rpa_onboarding_record").fetchone())
    assert (row["result"], row["reason"]) == ("failed", None)
    # The column is there for what comes next.
    connection.execute("UPDATE rpa_onboarding_record SET reason = 'why' WHERE id = 3")
    assert (
        connection.execute("SELECT reason FROM rpa_onboarding_record").fetchone()["reason"] == "why"
    )
    connection.close()


def test_latest_results_keep_the_newest_record_for_each_system(store):
    store.add_record("p18", "UK 18", "u@example.com", "iwz", "ClaudeGateway", "failed", "IWZ-1")
    store.add_record("p18", "UK 18", "u@example.com", "iwz", "ClaudeGateway", "done", "IWZ-2")
    store.add_record("p18", "UK 18", "u@example.com", "ccmax", "S1", "unknown", "CCMAX-1")
    # A new address on the same profile is another account: these are not its results.
    store.add_record("p18", "UK 18", "other@example.com", "iwz", "ClaudeGateway", "failed", "IWZ-3")

    assert store.latest_results([("p18", "u@example.com")]) == {
        "p18": {"iwz": "done", "ccmax": "unknown"}
    }
    assert store.latest_results([("p18", "other@example.com")]) == {"p18": {"iwz": "failed"}}
    assert store.latest_results([("p99", "none@example.com")]) == {}
    assert store.latest_results([]) == {}


def test_a_record_keeps_the_platforms_reason(store):
    store.add_record(
        "p18",
        "UK 18",
        "u@example.com",
        "iwz",
        "ClaudeGateway",
        "failed",
        "IWZ-1",
        "该账号已存在",
    )
    rows, total, _left = store.records(None)
    assert total == 1
    assert (rows[0]["result"], rows[0]["reason"]) == ("failed", "该账号已存在")


async def test_an_orders_states_are_the_codes_to_keep(store):
    order = store.add_order("p18", "User18@Example.com", "iwz", "IWZ-ACC-1")

    for state in ("opened", "submitting", "succeeded", "create_failed", "unknown", "failed"):
        store.set_order_state(order, state, "why" if state == "failed" else None)
        assert store.orders("p18")[0]["state"] == state

    assert store.orders("p18")[0]["email"] == "user18@example.com"
    assert store.orders("p18")[0]["reason"] == "why"


def test_live_options_are_value_label_objects_with_dependent_hints():
    schema = {
        "type": "object",
        "required": ["org", "node"],
        "properties": {
            "org": {"type": "string", "title": "Organization"},
            "node": {"type": "string", "title": "Node"},
            "group": {"type": "string", "title": "IP group"},
        },
    }
    live = {
        "org": [
            {
                "value": "org-1",
                "label": "普通04 team",
                "default_node": "worker-01",
                "default_group": "any",
            }
        ],
        "node": [{"value": "worker-01", "label": "worker-01 · 在线"}],
        "group": [{"value": "any", "label": "任意分组 · 空闲代理 36", "node": "worker-01"}],
    }

    fields, supported = platform.params_of(schema, live)

    assert supported is True
    assert fields[0] == {
        "key": "org",
        "label": "Organization",
        "type": "select",
        "required": True,
        "options": [
            {
                "value": "org-1",
                "label": "普通04 team",
                "default_node": "worker-01",
                "default_group": "any",
            }
        ],
        "hint": None,
        "placeholder": None,
    }
    assert fields[2]["options"][0]["node"] == "worker-01"


def test_what_was_kept_for_a_parameter_no_longer_offered_is_not_sent():
    system = {
        "code": "onedayapi",
        "params_supported": True,
        "params": [
            {"key": "node", "type": "select", "required": True},
            {"key": "group", "type": "select", "required": False},
        ],
    }

    sent = platform.params_for(system, {"org": "org-1", "node": "worker-06", "group": ""})

    assert sent == {"node": "worker-06"}


def test_a_placeholder_from_the_platform_is_carried_to_the_field():
    schema = {
        "type": "object",
        "properties": {
            "org": {"type": "string", "placeholder": "自动归属（可留空）"},
        },
    }

    fields, supported = platform.params_of(schema)

    assert supported is True
    assert fields[0]["placeholder"] == "自动归属（可留空）"


def test_an_active_account_landing_on_new_after_sign_in_starts_the_round():
    from camoufox_pm.core.rpa_onboarding import watch as module

    seen = []
    page = object()
    watching = module.Watch("p1", "a@b.c", object(), [], None, lambda one: seen.append(one))

    watching._note(page, "https://claude.ai/login")
    watching._note(page, "https://claude.ai/new")

    assert seen == [watching]
