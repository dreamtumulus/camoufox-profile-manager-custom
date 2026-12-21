"""The account library over HTTP: checking proxies, adding, listing and deleting.

The network and the fingerprint machinery are stood in for. A proxy answers by
its host: one beginning `10.` never answers, one beginning `172.` fails its
first round and passes the next, any other passes at once; `network.down`
takes a host down later. A generated device and a resolved fingerprint are
small invented values, and the catalogue of real devices has three for macOS.
"""

import asyncio
import json

import pytest
from cryptography.fernet import Fernet

from camoufox_pm.api import dependencies
from camoufox_pm.config import get_settings
from camoufox_pm.core import (
    auth,
    fingerprint_generator,
    fingerprint_store,
    host_device,
    proxy_check,
)
from camoufox_pm.core.account_library import FOLDER

BASE = "/api/v1/account-library"
PASSWORD = "strong-test-password"
A, B, C, D = (f"http://u{n}:secret-{n}@192.0.2.{n}:8000" for n in (1, 2, 3, 4))
EMAILS = ["e1@example.test", "e2@example.test", "e3@example.test"]


class Network:
    def __init__(self):
        self.asked: list[str] = []
        self.down: set[str] = set()
        self.hold: asyncio.Event | None = None

    async def resolve(self, proxy, timeout=proxy_check.DEFAULT_TIMEOUT):
        host = proxy.server.rsplit(":", 1)[0]
        self.asked.append(host)
        if self.hold is not None:
            await self.hold.wait()
        first = self.asked.count(host) == 1
        if host.startswith("10.") or host in self.down or (host.startswith("172.") and first):
            raise ConnectionError("The proxy did not answer in time.")
        return host, 42

    @staticmethod
    def locate(ip):
        return proxy_check.ProxyLocation(
            ip=ip, country="US", timezone="America/New_York", latitude=40.7, longitude=-74.0
        )


class Devices:
    """Stands in for fpgen, Camoufox's resolver and the catalogue of real devices."""

    def __init__(self):
        self.drawn = 0
        self.resolvable = True
        self.presets = {
            "macos": [
                {
                    "navigator": {
                        "hardwareConcurrency": 8 + n,
                        "deviceMemory": 16,
                        "maxTouchPoints": 0,
                        "userAgent": "Mozilla/5.0 (Macintosh; rv:158.0) Gecko/20100101 Firefox/158.0",
                    },
                    "screen": {"width": 1440, "height": 900},
                    "webgl": {"unmaskedRenderer": f"Mac GPU {n}"},
                }
                for n in range(3)
            ]
        }

    def draw(self, os_name=None):
        self.drawn += 1
        return {
            "os": {"windows": "Windows", "macos": "MacOS", "linux": "Linux"}[os_name],
            "navigator": {"hardwareConcurrency": 4, "deviceMemory": 8, "maxTouchPoints": 0},
            "screen": {"width": 1920, "height": 1080},
            "gpu": {"renderer": f"GPU {self.drawn}"},
        }

    def resolve(self, launch_options, preset=None, fpgen_fingerprint=None):
        if not self.resolvable:
            return {}
        navigator = (preset or fpgen_fingerprint)["navigator"]
        return {
            "navigator.userAgent": "Mozilla/5.0 (X; rv:158.0) Gecko/20100101 Firefox/158.0",
            "navigator.platform": "MacIntel" if preset else "Win32",
            "navigator.hardwareConcurrency": navigator["hardwareConcurrency"],
            "fonts": ["Arial", "Menlo", "Times"],
            "locale": launch_options["locale"],
        }


@pytest.fixture
def network(monkeypatch):
    network = Network()
    monkeypatch.setattr(proxy_check, "resolve_exit_ip", network.resolve)
    monkeypatch.setattr(proxy_check, "locate", network.locate)
    # The wait between two rounds is the real one's business; here nothing waits.
    monkeypatch.setattr(proxy_check, "CHECK_GAP", 0)
    return network


@pytest.fixture
def devices(monkeypatch):
    devices = Devices()
    monkeypatch.setattr(fingerprint_store, "can_resolve", lambda: True)
    monkeypatch.setattr(fingerprint_store, "resolve", devices.resolve)
    monkeypatch.setattr(fingerprint_store, "_presets", lambda: devices.presets)
    monkeypatch.setattr(fingerprint_generator, "generate_fpgen_fingerprint", devices.draw)
    return devices


@pytest.fixture
async def library(client, network, devices, monkeypatch):
    monkeypatch.setenv("CPM_SECRET_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("CPM_API_KEY", raising=False)
    get_settings.cache_clear()
    yield client
    get_settings.cache_clear()


def database():
    return dependencies.get_storage_manager().db._connection


async def settled(client, check_id, stage):
    for _ in range(400):
        response = await client.get(f"{BASE}/checks/{check_id}")
        assert response.status_code == 200, response.text
        if response.json()["stage"] == stage:
            return response.json()
        await asyncio.sleep(0.005)
    raise AssertionError(f"the submission never came to {stage}")


async def check(client, group, emails, proxies=(), **options):
    response = await client.post(
        f"{BASE}/checks",
        json={
            "group": group,
            "emails": "\n".join(emails),
            "proxies": "\n".join(proxies),
            "options": options,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["stage"] == "checking"
    return await settled(client, response.json()["id"], "checked")


async def add(client, checked):
    response = await client.post(f"{BASE}/checks/{checked['id']}/add")
    assert response.status_code == 200, response.text
    return await settled(client, checked["id"], "done")


async def submit(client, group, emails, proxies=(), **options):
    return await add(client, await check(client, group, emails, proxies, **options))


async def accounts(client, group=None):
    listed = (await client.get(BASE)).json()["accounts"]
    return [account for account in listed if group in (None, account["group"])]


def given(submission):
    """The proxy each added email got, by its address, in the order of the emails."""
    addresses = {proxy["n"]: proxy["address"] for proxy in submission["proxies"]}
    return [
        addresses[email["proxy"]] for email in submission["emails"] if email["state"] == "added"
    ]


def bare(url):
    return "http://" + url.split("@")[1]


# --- one submission from start to end ----------------------------------------------


async def test_a_submission_is_checked_previewed_and_added(library, network, tmp_path):
    proxies = [
        "socks5://u81:pw-81@192.0.2.31:1080",
        "http://u82:pw-82@10.0.3.9:8000",
        "172.16.5.52:8000",
        "ftp://u9:pw-9@192.0.2.42:21",
        "socks5://u81:pw-81@192.0.2.31:1080",
    ]
    emails = [*EMAILS, "E1@example.test", "not-an-email", "e6@example.test"]

    checked = await check(library, " 美国01 ", emails, proxies)

    assert checked["group"] == "美国01" and checked["pasted"] and checked["rounds"] == 3
    assert [(proxy["state"], proxy["problem"]) for proxy in checked["proxies"]] == [
        ("ok", None),
        ("bad", None),
        ("ok", None),
        ("bad", {"kind": "format", "line": None}),
        ("bad", {"kind": "repeated", "line": 1}),
    ]
    # One that passes is asked once; one that fails, three rounds; one that
    # passes on its second round, twice. A line that cannot be used, never.
    assert {host: network.asked.count(host) for host in set(network.asked)} == {
        "192.0.2.31": 1,
        "10.0.3.9": 3,
        "172.16.5.52": 2,
    }
    assert [proxy["round"] for proxy in checked["proxies"][:3]] == [1, 3, 2]
    assert checked["proxies"][0]["check"] == {
        "ok": True,
        "ip": "192.0.2.31",
        "country": "US",
        "latency_ms": 42,
        "error": None,
        "checked_at": None,
    }
    assert checked["proxies"][1]["check"]["error"] == "The proxy did not answer in time."
    assert checked["proxies"][0]["display"] == "socks5://u81:••••@192.0.2.31:1080"
    assert checked["proxies"][2]["address"] == "http://172.16.5.52:8000"
    # The emails that can be added take the proxies that passed, in order, round again.
    assert [(email["problem"], email["proxy"]) for email in checked["emails"]] == [
        (None, 1),
        (None, 3),
        (None, 1),
        ({"kind": "repeated", "line": 1}, None),
        ({"kind": "invalid", "line": None}, None),
        (None, 3),
    ]
    assert [proxy["given"] for proxy in checked["proxies"]] == [2, 0, 2, 0, 0]
    # Nothing is added by a check.
    assert await accounts(library) == []

    done = await add(library, checked)

    assert [email["state"] for email in done["emails"]] == [
        "added",
        "added",
        "added",
        "waiting",
        "waiting",
        "added",
    ]
    assert done["fresh_after"] == 0
    listed = await accounts(library)
    assert [(a["seq"], a["email"], a["proxy"], a["proxy_order"]) for a in listed] == [
        (1, "e1@example.test", "socks5://192.0.2.31:1080", 1),
        (2, "e2@example.test", "http://172.16.5.52:8000", 2),
        (3, "e3@example.test", "socks5://192.0.2.31:1080", 1),
        (4, "e6@example.test", "http://172.16.5.52:8000", 2),
    ]
    first = listed[0]
    assert first["group"] == "美国01" and not first["busy"]
    assert first["check"]["ok"] and first["check"]["ip"] == "192.0.2.31"
    assert first["check"]["checked_at"]
    assert first["options"] == {
        "os": "windows",
        "source": "fpgen",
        "languages": "en-US, en",
        "timezone": "",
        "webrtc": "replace",
    }
    assert (first["cores"], first["memory_gb"], first["browser_major"]) == (4, 8, 158)
    assert first["preset_id"] is None
    # Every account has a folder for its browser data, under the library's own.
    for account in listed:
        assert (tmp_path / FOLDER / f"account_{account['id']}").is_dir()


async def test_everything_generated_is_in_the_row_and_no_other_table_is_touched(library):
    await submit(
        library,
        "g",
        ["e1@example.test"],
        ["socks5://u1:pw-secret@192.0.2.31:1080"],
        languages="ja-JP,ja",
        timezone="Asia/Tokyo",
        webrtc="none",
    )

    row = dict(database().execute("SELECT * FROM account_library").fetchone())
    assert (row["group_name"], row["email"], row["email_key"]) == ("g", "e1@example.test") + (
        "e1@example.test",
    )
    assert (row["proxy_type"], row["proxy_server"], row["proxy_username"]) == (
        "socks5",
        "192.0.2.31:1080",
        "u1",
    )
    # The password is kept encrypted, as the proxy library keeps its own.
    assert row["proxy_password"].startswith("enc:") and "pw-secret" not in row["proxy_password"]
    assert (row["os"], row["fingerprint_source"], row["languages"]) == (
        "windows",
        "fpgen",
        "ja-JP, ja",
    )
    assert (row["timezone"], row["webrtc_mode"]) == ("Asia/Tokyo", "none")
    assert row["data_dir"] == f"{FOLDER}/account_{row['id']}"
    # The whole machine is resolved when the account is added, not at a first launch.
    pin = json.loads(row["fingerprint"])
    assert pin["navigator.platform"] == "Win32" and pin["locale"] == "ja-JP,ja"
    assert json.loads(row["fpgen_sample"])["gpu"] == {"renderer": "GPU 1"}
    assert row["identity_key"].startswith("sample:") and row["fingerprint_preset_id"] is None
    assert (row["browser_major"], row["platform"], row["font_count"]) == (158, "Win32", 3)
    assert (row["hardware_concurrency"], row["device_memory"], row["max_touch_points"]) == (4, 8, 0)
    assert row["user_agent"].endswith("Firefox/158.0")
    assert (row["exit_ip"], row["country"], row["proxy_timezone"], row["latency_ms"]) == (
        "192.0.2.31",
        "US",
        "America/New_York",
        42,
    )
    assert row["proxy_ok"] == 1 and row["proxy_error"] is None and row["checked_at"]
    assert row["locked_by"] is None and row["created_at"] == row["updated_at"]
    for table in (
        "profiles",
        "proxy_inventory",
        "profile_groups",
        "profile_fingerprint_allocations",
    ):
        assert database().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0, table


async def test_no_response_carries_a_password(library):
    seen = []
    proxies = ["socks5://u81:pw-secret@192.0.2.31:1080", "ftp://u9:pw-other@192.0.2.42:21"]
    started = await library.post(
        f"{BASE}/checks",
        json={"group": "g", "emails": "e1@example.test", "proxies": "\n".join(proxies)},
    )
    seen.append(started.text)
    checked = await settled(library, started.json()["id"], "checked")
    seen.append(json.dumps(checked))
    seen.append(json.dumps(await add(library, checked)))
    seen.append((await library.get(BASE)).text)
    seen.append(json.dumps(await check(library, "g", ["e2@example.test"])))

    for text in seen:
        assert "pw-secret" not in text and "pw-other" not in text and "enc:" not in text


# --- adding to a group that is there ------------------------------------------------


async def test_pasted_then_pasted_again_then_left_empty(library):
    # The example of the design: A and B; then C and D only; then all four,
    # going on after the one given last.
    first = await submit(library, "g", EMAILS, [A, B])
    assert given(first) == [bare(A), bare(B), bare(A)]

    second = await submit(
        library, "g", ["e4@example.test", "e5@example.test", "e6@example.test"], [C, D]
    )
    assert given(second) == [bare(C), bare(D), bare(C)]
    assert sorted({(a["proxy"], a["proxy_order"]) for a in await accounts(library)}) == [
        (bare(A), 1),
        (bare(B), 2),
        (bare(C), 3),
        (bare(D), 4),
    ]

    more = [f"e{n}@example.test" for n in range(7, 12)]
    checked = await check(library, "g", more)
    assert not checked["pasted"]
    assert [(proxy["n"], proxy["address"]) for proxy in checked["proxies"]] == [
        (1, bare(A)),
        (2, bare(B)),
        (3, bare(C)),
        (4, bare(D)),
    ]
    assert checked["proxies"][0]["display"] == "http://u1:••••@192.0.2.1:8000"
    third = await add(library, checked)
    assert given(third) == [bare(D), bare(A), bare(B), bare(C), bare(D)]
    assert third["fresh_after"] == 6

    # The last was D, the group's last: the next begins at its first.
    fourth = await submit(library, "g", ["e12@example.test"])
    assert given(fourth) == [bare(A)]


async def test_left_empty_a_proxy_that_fails_now_sits_out_and_its_accounts_say_so(library, network):
    await submit(library, "g", EMAILS, [A, B])
    await submit(library, "other", ["e1@example.test"], [B])
    network.down.add("192.0.2.2")

    checked = await check(library, "g", ["e4@example.test", "e5@example.test", "e6@example.test"])

    assert [proxy["state"] for proxy in checked["proxies"]] == ["ok", "bad"]
    # Written to the accounts that use it as soon as it is known, before anything is added.
    by_email = {a["email"]: a for a in await accounts(library, "g")}
    assert not by_email["e2@example.test"]["check"]["ok"]
    assert by_email["e2@example.test"]["check"]["error"] == "The proxy did not answer in time."
    # A failed check does not know the exit address: what was known stays.
    assert by_email["e2@example.test"]["check"]["ip"] == "192.0.2.2"
    assert by_email["e1@example.test"]["check"]["ok"]
    # Another group that uses the same proxy was not checked, and says what it said.
    assert (await accounts(library, "other"))[0]["check"]["ok"]

    assert given(await add(library, checked)) == [bare(A), bare(A), bare(A)]

    # Up again: it is back in the rotation, and its accounts say so.
    network.down.clear()
    again = await submit(library, "g", ["e7@example.test", "e8@example.test"])
    assert given(again) == [bare(B), bare(A)]
    assert all(a["check"]["ok"] for a in await accounts(library, "g"))


async def test_a_pasted_proxy_the_group_has_keeps_its_place_and_updates_its_accounts(
    library, network
):
    await submit(library, "g", EMAILS[:2], [A, B])
    network.down.add("192.0.2.2")

    done = await submit(library, "g", ["e3@example.test", "e4@example.test"], [C, B, A])

    # B failed: its old account says so, and only C and A take turns.
    assert given(done) == [bare(C), bare(A)]
    listed = {a["email"]: a for a in await accounts(library, "g")}
    assert not listed["e2@example.test"]["check"]["ok"]
    # A keeps its place; C is new and follows the group's last.
    assert (listed["e3@example.test"]["proxy_order"], listed["e4@example.test"]["proxy_order"]) == (
        3,
        1,
    )


async def test_the_same_email_may_be_in_another_group_but_not_twice_in_one(library):
    await submit(library, "us", ["Mia@example.test"], [A])

    other = await submit(library, "jp", ["mia@example.test"], [B])
    assert [email["state"] for email in other["emails"]] == ["added"]

    same = await check(library, "us", ["MIA@EXAMPLE.TEST", "new@example.test"])
    assert [email["problem"] for email in same["emails"]] == [
        {"kind": "in_group", "line": None},
        None,
    ]
    await add(library, same)
    assert [a["email"] for a in await accounts(library, "us")] == [
        "Mia@example.test",
        "new@example.test",
    ]


async def test_an_email_the_group_got_between_check_and_add_is_not_added_twice(library):
    slow = await check(library, "g", ["e1@example.test", "e2@example.test"], [A, B])
    await submit(library, "g", ["e1@example.test"], [A])

    done = await add(library, slow)

    assert [(email["state"], email["problem"]) for email in done["emails"]] == [
        ("waiting", {"kind": "in_group", "line": None}),
        ("added", None),
    ]
    # The one that is left takes the first turn: the refused email took none.
    assert given(done) == [bare(A)]
    assert len(await accounts(library, "g")) == 2


# --- what cannot be submitted -------------------------------------------------------


async def test_when_no_proxy_passes_nothing_can_be_added(library):
    checked = await check(
        library, "g", EMAILS[:2] + ["nope"], ["http://10.0.0.1:8000", "ftp://x:1"]
    )

    assert [email["problem"] for email in checked["emails"]] == [
        {"kind": "no_proxy", "line": None},
        {"kind": "no_proxy", "line": None},
        {"kind": "invalid", "line": None},
    ]
    response = await library.post(f"{BASE}/checks/{checked['id']}/add")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "account_nothing_to_add"
    assert await accounts(library) == []


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"group": "new", "emails": "e@example.test", "proxies": ""}, "account_proxies_missing"),
        ({"group": "   ", "emails": "e@example.test", "proxies": A}, "account_group_invalid"),
        ({"group": "x" * 65, "emails": "e@example.test", "proxies": A}, "account_group_invalid"),
        ({"group": "g", "emails": " \n ", "proxies": A}, "account_lines_invalid"),
        (
            {"group": "g", "emails": "\n".join(f"e{n}@x.test" for n in range(101)), "proxies": A},
            "account_lines_invalid",
        ),
        (
            {
                "group": "g",
                "emails": "e@x.test",
                "proxies": "\n".join(f"10.1.1.{n}:80" for n in range(101)),
            },
            "account_lines_invalid",
        ),
        (
            {
                "group": "g",
                "emails": "e@x.test",
                "proxies": A,
                "options": {"timezone": "Mars/Olympus"},
            },
            "account_options_invalid",
        ),
        (
            {"group": "g", "emails": "e@x.test", "proxies": A, "options": {"languages": "en US"}},
            "account_options_invalid",
        ),
    ],
)
async def test_a_submission_that_cannot_be_checked_is_refused(library, network, body, code):
    response = await library.post(f"{BASE}/checks", json=body)

    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == code
    assert network.asked == []


async def test_an_unknown_system_or_source_is_a_validation_error(library):
    for options in ({"os": "solaris"}, {"source": "random"}, {"webrtc": "sometimes"}):
        response = await library.post(
            f"{BASE}/checks",
            json={"group": "g", "emails": "e@x.test", "proxies": A, "options": options},
        )
        assert (
            response.status_code == 422 and response.json()["error"]["code"] == "validation_error"
        )


async def test_without_the_browser_nothing_is_checked(library, network, monkeypatch):
    monkeypatch.setattr(fingerprint_store, "can_resolve", lambda: False)

    response = await library.post(
        f"{BASE}/checks", json={"group": "g", "emails": "e@x.test", "proxies": A}
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "account_browser_missing"
    assert network.asked == []


async def test_an_account_whose_fingerprint_cannot_be_made_is_not_added(library, devices, tmp_path):
    checked = await check(library, "g", EMAILS[:2], [A])
    devices.resolvable = False

    done = await add(library, checked)

    assert [(email["state"], email["problem"]) for email in done["emails"]] == [
        ("waiting", {"kind": "fingerprint", "line": None}),
        ("waiting", {"kind": "fingerprint", "line": None}),
    ]
    assert await accounts(library) == []
    assert not list((tmp_path / FOLDER).glob("account_*")) if (tmp_path / FOLDER).exists() else True


# --- the steps of a submission ------------------------------------------------------


async def test_a_submission_is_added_once_and_only_after_its_check(library, network):
    network.hold = asyncio.Event()
    started = await library.post(
        f"{BASE}/checks", json={"group": "g", "emails": "e1@example.test", "proxies": A}
    )
    check_id = started.json()["id"]
    assert started.json()["proxies"][0]["state"] == "checking"
    assert started.json()["emails"] == [
        {"n": 1, "email": "e1@example.test", "problem": None, "proxy": None, "state": "waiting"}
    ]

    early = await library.post(f"{BASE}/checks/{check_id}/add")
    assert early.status_code == 409 and early.json()["error"]["code"] == "account_check_not_ready"

    network.hold.set()
    await add(library, await settled(library, check_id, "checked"))
    again = await library.post(f"{BASE}/checks/{check_id}/add")
    assert again.status_code == 409 and again.json()["error"]["code"] == "account_check_not_ready"
    assert len(await accounts(library)) == 1


async def test_a_submission_that_is_left_is_forgotten_and_its_checks_stop(library, network):
    network.hold = asyncio.Event()
    started = await library.post(
        f"{BASE}/checks", json={"group": "g", "emails": "e1@example.test", "proxies": A}
    )
    check_id = started.json()["id"]

    assert (await library.delete(f"{BASE}/checks/{check_id}")).status_code == 204

    for method, path in (("get", ""), ("post", "/add")):
        response = await getattr(library, method)(f"{BASE}/checks/{check_id}{path}")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "account_check_not_found"
    # Forgetting one that is not there is not an error.
    assert (await library.delete(f"{BASE}/checks/{check_id}")).status_code == 204


# --- fingerprints -------------------------------------------------------------------


async def test_real_device_presets_are_taken_in_order_and_begin_again(library):
    emails = [f"e{n}@example.test" for n in range(1, 6)]

    done = await submit(library, "jp", emails, [A], os="macos", source="preset")

    assert [email["state"] for email in done["emails"]] == ["added"] * 5
    listed = await accounts(library, "jp")
    # Three presets for five accounts: 0, 1, 2, then the first again.
    assert [a["preset_id"] for a in listed] == [
        "macos:0",
        "macos:1",
        "macos:2",
        "macos:0",
        "macos:1",
    ]
    assert [a["cores"] for a in listed] == [8, 9, 10, 8, 9]
    assert {a["options"]["source"] for a in listed} == {"preset"}
    rows = database().execute(
        "SELECT identity_key, fpgen_sample, platform, device_memory FROM account_library ORDER BY seq"
    )
    assert [tuple(row) for row in rows][:2] == [
        ("preset:macos:0", None, "MacIntel", 16),
        ("preset:macos:1", None, "MacIntel", 16),
    ]

    # The one freed by a deletion is the next taken.
    await library.post(f"{BASE}/delete", json={"ids": [listed[2]["id"]]})
    await submit(library, "jp", ["e6@example.test"], os="macos", source="preset")
    assert (await accounts(library, "jp"))[-1]["preset_id"] == "macos:2"


async def test_a_system_without_presets_adds_nothing(library):
    done = await submit(library, "g", EMAILS[:1], [A], os="linux", source="preset")

    assert done["emails"][0]["problem"] == {"kind": "fingerprint", "line": None}
    assert await accounts(library) == []


async def test_a_generated_device_belongs_to_one_account(library, devices, monkeypatch):
    # The generator draws the same device twice: the second draw is thrown away.
    draws = iter([1, 1, 2])

    def draw(os_name=None):
        number = next(draws)
        return {
            "os": "Windows",
            "navigator": {"hardwareConcurrency": 4},
            "screen": {"width": 1920, "height": 1080},
            "audio": number,
        }

    monkeypatch.setattr(fingerprint_generator, "generate_fpgen_fingerprint", draw)

    await submit(library, "g", EMAILS[:2], [A])

    keys = [row[0] for row in database().execute("SELECT identity_key FROM account_library")]
    assert len(keys) == 2 and len(set(keys)) == 2


async def test_generated_accounts_may_have_the_same_card(library, monkeypatch):
    # As fpgen draws for macOS: one card nearly every time, the rest of the machine differing.
    drawn = 0

    def draw(os_name=None):
        nonlocal drawn
        drawn += 1
        return {
            "os": "MacOS",
            "navigator": {"hardwareConcurrency": 8},
            "screen": {"width": 1440, "height": 900},
            "gpu": {"renderer": "Apple M1, or similar"},
            "audio": drawn,
        }

    monkeypatch.setattr(fingerprint_generator, "generate_fpgen_fingerprint", draw)
    emails = [f"e{n}@example.test" for n in range(1, 7)]

    done = await submit(library, "g", emails, [A], os="macos")
    # A later submission is not held to the card the one before it ended on.
    again = await submit(library, "g", ["e7@example.test"], os="macos")

    assert [email["state"] for email in done["emails"]] == ["added"] * 6
    assert [email["state"] for email in again["emails"]] == ["added"]
    rows = database().execute("SELECT identity_key, fpgen_sample FROM account_library").fetchall()
    assert len({row[0] for row in rows}) == 7
    assert {json.loads(row[1])["gpu"]["renderer"] for row in rows} == {"Apple M1, or similar"}
    # Nothing was drawn to be thrown away for its card.
    assert drawn == 7


INTEL = ("Intel Inc.", "Intel(R) HD Graphics, or similar")


def mac(cores, width, height, number):
    return {
        "os": "MacOS",
        "navigator": {"hardwareConcurrency": cores},
        "screen": {"width": width, "height": height},
        "gpu": {"renderer": "Apple M1, or similar"},
        "audio": number,
    }


async def test_a_generated_machine_that_cannot_have_this_computers_card_is_drawn_again(
    library, monkeypatch
):
    # The page is shown this computer's card, whatever card was drawn: ten cores
    # or a notched panel beside an Intel card is a Mac that was never made.
    monkeypatch.setattr(host_device.sys, "platform", "darwin")
    monkeypatch.setattr(host_device, "card", lambda folder: INTEL)
    machines = iter([(10, 2560, 1440), (8, 1512, 982), (8, 1440, 900), (12, 1920, 1080)])
    drawn = 0

    def draw(os_name=None):
        nonlocal drawn
        drawn += 1
        return mac(*next(machines), drawn)

    monkeypatch.setattr(fingerprint_generator, "generate_fpgen_fingerprint", draw)

    done = await submit(library, "g", EMAILS[:2], [A], os="macos")

    assert [email["state"] for email in done["emails"]] == ["added", "added"]
    samples = [
        json.loads(row[0])
        for row in database().execute("SELECT fpgen_sample FROM account_library ORDER BY seq")
    ]
    assert [
        (s["navigator"]["hardwareConcurrency"], s["screen"]["width"], s["screen"]["height"])
        for s in samples
    ] == [(8, 1440, 900), (12, 1920, 1080)]
    assert drawn == 4


async def test_an_account_waits_when_no_machine_drawn_can_have_this_computers_card(
    library, monkeypatch
):
    monkeypatch.setattr(host_device.sys, "platform", "darwin")
    monkeypatch.setattr(host_device, "card", lambda folder: INTEL)
    drawn = 0

    def draw(os_name=None):
        nonlocal drawn
        drawn += 1
        return mac(10, 1512, 982, drawn)

    monkeypatch.setattr(fingerprint_generator, "generate_fpgen_fingerprint", draw)

    done = await submit(library, "g", EMAILS[:1], [A], os="macos")

    assert done["emails"][0]["state"] == "waiting"
    assert done["emails"][0]["problem"] == {"kind": "fingerprint", "line": None}
    assert await accounts(library) == []
    assert drawn == 30


async def test_a_machine_of_another_system_is_not_held_to_this_computers_card(library, monkeypatch):
    monkeypatch.setattr(host_device.sys, "platform", "darwin")
    monkeypatch.setattr(host_device, "card", lambda folder: INTEL)
    drawn = 0

    def draw(os_name=None):
        nonlocal drawn
        drawn += 1
        return {
            "os": "Windows",
            "navigator": {"hardwareConcurrency": 10},
            "screen": {"width": 1512, "height": 982},
            "audio": drawn,
        }

    monkeypatch.setattr(fingerprint_generator, "generate_fpgen_fingerprint", draw)

    done = await submit(library, "g", EMAILS[:1], [A], os="windows")

    assert [email["state"] for email in done["emails"]] == ["added"]
    assert drawn == 1


async def test_an_account_whose_machine_fails_does_not_stop_the_rest(library, devices, monkeypatch):
    resolve, asked = devices.resolve, 0

    def failing_second(launch_options, preset=None, fpgen_fingerprint=None):
        nonlocal asked
        asked += 1
        if asked == 2:
            raise RuntimeError("the resolver broke")
        return resolve(launch_options, preset, fpgen_fingerprint)

    monkeypatch.setattr(fingerprint_store, "resolve", failing_second)

    done = await submit(library, "g", EMAILS, [A])

    assert [email["state"] for email in done["emails"]] == ["added", "waiting", "added"]
    assert done["emails"][1]["problem"] == {"kind": "fingerprint", "line": None}
    assert [a["email"] for a in await accounts(library)] == [EMAILS[0], EMAILS[2]]


# --- deleting -----------------------------------------------------------------------


async def test_deleting_removes_the_rows_and_their_browser_data(library, tmp_path):
    await submit(library, "g", EMAILS, [A, B])
    listed = await accounts(library)
    folders = [tmp_path / FOLDER / f"account_{a['id']}" for a in listed]
    (folders[0] / "cookies.sqlite").write_text("kept by the browser")
    # The second has its browser open in RPA onboarding.
    database().execute(
        "UPDATE account_library SET locked_by = 'rpa', lock_expires = datetime('now', '+60 seconds') "
        "WHERE id = ?",
        (listed[1]["id"],),
    )
    database().commit()
    assert [a["busy"] for a in await accounts(library)] == [False, True, False]

    response = await library.post(
        f"{BASE}/delete", json={"ids": [listed[0]["id"], listed[1]["id"], "gone", listed[0]["id"]]}
    )

    assert response.status_code == 200
    assert response.json() == {
        "deleted": [listed[0]["id"]],
        "skipped": [
            {"id": listed[1]["id"], "reason": "busy"},
            {"id": "gone", "reason": "not_found"},
        ],
    }
    assert [a["email"] for a in await accounts(library)] == ["e2@example.test", "e3@example.test"]
    assert [folder.exists() for folder in folders] == [False, True, True]

    # A lease that ran out no longer keeps the row.
    database().execute("UPDATE account_library SET lock_expires = datetime('now', '-1 seconds')")
    database().commit()
    await library.post(f"{BASE}/delete", json={"ids": [listed[1]["id"]]})
    assert [a["email"] for a in await accounts(library)] == ["e3@example.test"]


async def test_a_stored_folder_outside_the_library_is_never_removed(library, tmp_path):
    await submit(library, "g", EMAILS[:1], [A])
    account = (await accounts(library))[0]
    outside = tmp_path / "profiles"
    (outside / "keep.txt").write_text("not the library's")
    database().execute("UPDATE account_library SET data_dir = 'profiles'")
    database().commit()

    await library.post(f"{BASE}/delete", json={"ids": [account["id"]]})

    assert await accounts(library) == [] and (outside / "keep.txt").exists()


async def test_a_proxy_nobody_uses_any_more_is_no_longer_the_groups(library):
    await submit(library, "g", EMAILS, [A, B])
    on_b = [a["id"] for a in await accounts(library) if a["proxy"] == bare(B)]
    await library.post(f"{BASE}/delete", json={"ids": on_b})

    checked = await check(library, "g", ["e4@example.test", "e5@example.test"])

    assert [proxy["address"] for proxy in checked["proxies"]] == [bare(A)]
    # A group whose accounts are all gone is a new group again.
    await library.post(f"{BASE}/delete", json={"ids": [a["id"] for a in await accounts(library)]})
    response = await library.post(f"{BASE}/checks", json={"group": "g", "emails": "e@x.test"})
    assert response.json()["error"]["code"] == "account_proxies_missing"


# --- who may ------------------------------------------------------------------------


async def sign_in(client, role):
    storage = dependencies.get_storage_manager()
    await storage.create_user(auth.new_user_id(), "admin", auth.hash_password(PASSWORD))
    await storage.create_user(auth.new_user_id(), "member", auth.hash_password(PASSWORD), role=role)
    login = await client.post(
        "/api/v1/auth/login", json={"username": "member", "password": PASSWORD}
    )
    assert login.status_code == 200


async def test_an_operator_has_the_library_as_an_administrator_does(library, network):
    before = await submit(library, "g", EMAILS[:1], [A])
    await sign_in(library, "operator")

    # What an administrator added is seen, added to, and deleted.
    assert [account["email"] for account in await accounts(library)] == EMAILS[:1]
    done = await submit(library, "g", EMAILS[1:2])
    assert done["stage"] == "done"
    theirs, mine = await accounts(library)
    assert (theirs["email"], mine["email"]) == (EMAILS[0], EMAILS[1])
    left = await check(library, "g", EMAILS[2:], [B])
    assert (await library.delete(f"{BASE}/checks/{left['id']}")).status_code == 204
    assert (await library.get(f"{BASE}/checks/{before['id']}")).status_code == 200
    deleted = await library.post(f"{BASE}/delete", json={"ids": [mine["id"], theirs["id"]]})
    assert deleted.status_code == 200, deleted.text
    assert await accounts(library) == []

    # And it is the operator the audit trail names.
    trail = database().execute(
        "SELECT action, actor_username FROM audit_events "
        "WHERE action LIKE 'account_library%' ORDER BY id"
    )
    rows = [tuple(row) for row in trail]
    assert [action for action, _ in rows] == [
        "account_library_add",
        "account_library_add",
        "account_library_delete",
        "account_library_delete",
    ]
    assert [who for _, who in rows[1:]] == ["member"] * 3
    assert rows[0][1] != "member"


async def test_a_viewer_has_nothing_of_the_library(library, network):
    done = await submit(library, "g", EMAILS[:1], [A])
    asked = len(network.asked)
    await sign_in(library, "viewer")

    for method, path, body in (
        ("get", "", {}),
        ("post", "/checks", {"json": {"group": "g", "emails": "e@x.test", "proxies": A}}),
        ("get", f"/checks/{done['id']}", {}),
        ("post", f"/checks/{done['id']}/add", {}),
        ("delete", f"/checks/{done['id']}", {}),
        ("post", "/delete", {"json": {"ids": ["x"]}}),
    ):
        response = await getattr(library, method)(f"{BASE}{path}", **body)
        assert response.status_code == 403, f"{method} {path}"
    assert len(network.asked) == asked
