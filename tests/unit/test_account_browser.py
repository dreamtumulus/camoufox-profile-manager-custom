"""The browser of an account of the account library: what it is started with,
how it is placed, and how its row is taken and handed back.

The browser itself and the network are stood in for.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from camoufox_pm.config import get_settings
from camoufox_pm.core import account_browser, browser_install, host_device, proxy_check
from camoufox_pm.core.database import StorageManager
from camoufox_pm.core.leases import ProfileLocked
from camoufox_pm.core.proxy_inventory import _stored_password
from tests.support import accounts


class Sessions:
    """Stands in for the session manager: what was launched, and what is running."""

    def __init__(self):
        self.active_sessions: dict[str, SimpleNamespace] = {}
        self.launched: list[tuple[str, dict]] = []
        self.fail: BaseException | None = None

    def is_running(self, account_id):
        return account_id in self.active_sessions

    is_live = is_running

    async def launch(self, account_id, options, on_exit=None):
        if self.fail is not None:
            raise self.fail
        self.launched.append((account_id, options))
        self.active_sessions[account_id] = SimpleNamespace(process_id=4321)
        return self.active_sessions[account_id]


class Network:
    def __init__(self):
        self.exit = "198.51.100.7"
        self.down = False
        self.unplaced: set[str] = set()

    async def resolve(self, _proxy, timeout=None):
        if self.down:
            raise ConnectionError("The proxy did not answer in time.")
        return self.exit, 42

    def locate(self, ip):
        if ip in self.unplaced:
            raise proxy_check.LocationUnavailable("not in the database")
        return proxy_check.ProxyLocation(
            ip=ip, country="US", timezone="America/Chicago", latitude=41.8, longitude=-87.6
        )


@pytest.fixture
def network(monkeypatch):
    network = Network()
    monkeypatch.setattr(proxy_check, "resolve_exit_ip", network.resolve)
    monkeypatch.setattr(proxy_check, "locate", network.locate)
    return network


@pytest.fixture
async def manager(tmp_path, monkeypatch, network):
    monkeypatch.setenv("CPM_SECRET_KEY", Fernet.generate_key().decode())
    get_settings.cache_clear()
    monkeypatch.setattr(browser_install, "ensure_browser_ready", lambda: None)
    monkeypatch.setattr(host_device, "host_os", lambda: "macos")
    monkeypatch.setattr(host_device, "screen", lambda: (1440, 900))
    monkeypatch.setattr(host_device, "remember_gpu", lambda _folder: None)
    storage = StorageManager(str(tmp_path / "accounts.db"))
    await storage.initialize()
    yield SimpleNamespace(
        storage=storage,
        data_dir=tmp_path,
        lease_holder="this-instance",
        browser_sessions=Sessions(),
    )
    await storage.close()
    get_settings.cache_clear()


def row_of(manager, account_id):
    return manager.storage.db._connection.execute(
        "SELECT * FROM account_library WHERE id = ?", (account_id,)
    ).fetchone()


def take_for(manager, account_id, holder, seconds):
    connection = manager.storage.db._connection
    with connection:
        connection.execute(
            "UPDATE account_library SET locked_by = ?, "
            "lock_expires = datetime('now', ? || ' seconds') WHERE id = ?",
            (holder, f"{seconds:+d}", account_id),
        )


# --- what it is started with ------------------------------------------------------


async def test_the_browser_is_started_with_what_the_row_holds(manager):
    made = accounts.put(
        manager,
        "UK",
        "user17@example.com",
        proxy="socks5://192.0.2.9:1080",
        username="buyer",
        languages="ja-JP, ja",
    )
    connection = manager.storage.db._connection
    with connection:
        connection.execute(
            "UPDATE account_library SET proxy_password = ? WHERE id = ?",
            (_stored_password("s3cret"), made["id"]),
        )

    opened = await account_browser.open(manager, made["id"])

    assert opened == {"status": "launched", "process_id": 4321}
    ((account_id, options),) = manager.browser_sessions.launched
    assert account_id == made["id"]
    folder = Path(manager.data_dir) / "account-library" / f"account_{made['id']}"
    assert Path(options["user_data_dir"]) == folder.resolve()
    assert options["persistent_context"] is True and options["headless"] is False
    # Its own proxy, with the password as it was typed, not as it is kept.
    assert options["proxy"] == {
        "server": "socks5://192.0.2.9:1080",
        "username": "buyer",
        "password": "s3cret",
    }
    assert (options["os"], options["locale"]) == ("macos", "ja-JP,ja")
    # The machine of the row, with its own screen: that tells it from another
    # account. The graphics card, the row being a Mac's on a Mac, is this computer's.
    config = options["config"]
    assert config["navigator.platform"] == "MacIntel"
    assert config["navigator.hardwareConcurrency"] == 8
    assert config["fonts"] == ["Arial", "Menlo"]
    assert (config["screen.width"], config["screen.height"]) == (1920, 1080)
    assert not [key for key in config if key.startswith("webGl")]
    # In a window that fits that screen and this computer's display of 1440 by
    # 900, and opens in the middle of it.
    assert (config["window.outerWidth"], config["window.outerHeight"]) == (1280, 729)
    assert "window" not in options and options["no_viewport"] is True
    assert json.loads((folder / "xulstore.json").read_text())[
        "chrome://browser/content/browser.xhtml"
    ]["main-window"] == {
        "sizemode": "normal",
        "screenX": "80",
        "screenY": "85",
        "width": "1280",
        "height": "729",
    }
    # Placed by where the proxy comes out now.
    assert options["geoip"] == "198.51.100.7"
    assert "timezone" not in config and "block_webrtc" not in options


async def test_a_timezone_chosen_for_the_account_and_webrtc_off_are_kept(manager):
    made = accounts.put(manager, "JP", "yui@example.com", zone="Asia/Tokyo", webrtc="none")

    await account_browser.open(manager, made["id"])

    ((_, options),) = manager.browser_sessions.launched
    assert options["config"]["timezone"] == "Asia/Tokyo"
    assert options["block_webrtc"] is True


async def test_no_profile_is_read_or_written(manager):
    made = accounts.put(manager, "UK", "user17@example.com")
    connection = manager.storage.db._connection

    await account_browser.open(manager, made["id"])

    assert connection.execute("SELECT COUNT(*) FROM profiles").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM usage_stats").fetchone()[0] == 0


# --- a proxy that does not answer -------------------------------------------------


async def test_a_proxy_that_does_not_answer_is_placed_by_its_last_check(manager, network):
    made = accounts.put(manager, "UK", "user17@example.com", exit_ip="203.0.113.18")
    network.down = True

    opened = await account_browser.open(manager, made["id"])

    assert opened["status"] == "launched"
    ((_, options),) = manager.browser_sessions.launched
    assert options["geoip"] == "203.0.113.18"


@pytest.mark.parametrize("exit_ip", [None, "203.0.113.18"])
async def test_an_exit_that_cannot_be_placed_leaves_the_timezone_its_check_found(
    manager, network, exit_ip
):
    made = accounts.put(
        manager, "UK", "user17@example.com", exit_ip=exit_ip, proxy_zone="Europe/London"
    )
    network.down = True
    network.unplaced.add("203.0.113.18")

    await account_browser.open(manager, made["id"])

    ((_, options),) = manager.browser_sessions.launched
    assert options["geoip"] is False
    assert options["config"]["timezone"] == "Europe/London"
    # WebRTC never shows this computer's own address: the last exit known, or nothing.
    if exit_ip:
        assert options["config"]["webrtc:ipv4"] == exit_ip and "block_webrtc" not in options
    else:
        assert options["block_webrtc"] is True and "webrtc:ipv4" not in options["config"]


async def test_opening_writes_nothing_about_the_proxy(manager, network):
    made = accounts.put(manager, "UK", "user17@example.com", ok=False)
    before = dict(row_of(manager, made["id"]))
    network.down = True

    await account_browser.open(manager, made["id"])

    after = dict(row_of(manager, made["id"]))
    kept = ("proxy_ok", "proxy_error", "exit_ip", "country", "proxy_timezone", "checked_at")
    assert {key: after[key] for key in kept} == {key: before[key] for key in kept}


# --- the row is taken while the browser runs --------------------------------------


async def test_the_row_is_taken_and_handed_back(manager):
    made = accounts.put(manager, "UK", "user17@example.com")
    storage = manager.storage

    await account_browser.open(manager, made["id"])

    assert accounts.holder(manager, made["id"]) == "this-instance"
    # What renews and hands back a profile's lease does the same for the row.
    assert await storage.renew_lease([made["id"]], "this-instance", 600) == 1
    assert await storage.renew_lease([made["id"]], "another-instance", 600) == 0
    assert await storage.release_lease(made["id"], "another-instance") is False
    assert accounts.holder(manager, made["id"]) == "this-instance"
    assert await storage.release_lease(made["id"], "this-instance") is True
    assert accounts.holder(manager, made["id"]) is None


async def test_a_browser_already_running_here_is_not_started_again(manager):
    made = accounts.put(manager, "UK", "user17@example.com")
    await account_browser.open(manager, made["id"])

    again = await account_browser.open(manager, made["id"])

    assert again == {"status": "already_running", "process_id": 4321}
    assert len(manager.browser_sessions.launched) == 1
    assert accounts.holder(manager, made["id"]) == "this-instance"


async def test_a_row_another_instance_has_is_not_opened(manager):
    made = accounts.put(manager, "UK", "user17@example.com")
    take_for(manager, made["id"], "another-instance", 600)

    with pytest.raises(ProfileLocked) as refused:
        await account_browser.open(manager, made["id"])

    assert refused.value.holder == "another-instance"
    assert manager.browser_sessions.launched == []
    assert accounts.holder(manager, made["id"]) == "another-instance"


async def test_a_row_whose_holder_is_gone_is_taken_over(manager):
    made = accounts.put(manager, "UK", "user17@example.com")
    take_for(manager, made["id"], "another-instance", -5)

    await account_browser.open(manager, made["id"])

    assert accounts.holder(manager, made["id"]) == "this-instance"


@pytest.mark.parametrize("failure", [RuntimeError("no display"), asyncio.CancelledError()])
async def test_a_browser_that_does_not_start_leaves_the_row_free(manager, failure):
    made = accounts.put(manager, "UK", "user17@example.com")
    manager.browser_sessions.fail = failure

    with pytest.raises(type(failure)):
        await account_browser.open(manager, made["id"])

    assert accounts.holder(manager, made["id"]) is None


async def test_what_is_no_account_is_not_opened(manager):
    with pytest.raises(account_browser.AccountNotFound):
        await account_browser.open(manager, "no-such-account")

    assert manager.browser_sessions.launched == []
    assert account_browser.find(manager, "no-such-account") is None
    assert account_browser.data_folder(manager, "no-such-account") is None


async def test_a_stored_folder_outside_the_library_is_not_used(manager):
    made = accounts.put(manager, "UK", "user17@example.com")
    connection = manager.storage.db._connection
    with connection:
        connection.execute(
            "UPDATE account_library SET data_dir = '../elsewhere' WHERE id = ?", (made["id"],)
        )

    with pytest.raises(ValueError, match="inside the account library"):
        await account_browser.open(manager, made["id"])

    assert manager.browser_sessions.launched == []
    assert accounts.holder(manager, made["id"]) is None


async def test_an_account_is_found_by_its_row(manager):
    made = accounts.put(manager, "UK", "User17@Example.com")

    found = account_browser.find(manager, made["id"])

    assert (found.id, found.group, found.email, found.name) == (
        made["id"],
        "UK",
        "User17@Example.com",
        "",
    )
