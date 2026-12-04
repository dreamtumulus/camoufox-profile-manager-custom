"""RPA onboarding: the connection, the systems and the scope, ahead of onboarding itself.

.venv/bin/python web/tests/rpa_onboarding_ui.py
Uses the same local server and isolated Chromium fixture as stage_one_ui.

The connection and the systems are real, so their routes are stood in for
here: a key the stand-in knows is accepted and anything else is refused as the
server would, and the systems are whatever the stand-in platform has. It
starts with two, so that what the page does with several can be seen: the one
the platform has today, which asks for nothing, and one that asks for
parameters. The scope is real too: the stand-in has two groups of the account
library with their accounts, one of whose proxy failed its last check, and
keeps the one chosen. So
are the records: the stand-in has 255 of them, as if accounts had been
onboarded, and hands them out a hundred at a time. What is checked is
the page: its four blocks, the automation settings, the address and key, choosing and opening systems,
their parameters, the scope and its table, and the records drawer.

Set RPA_ONBOARDING_SHOTS to a directory to have pictures of the page saved there.
"""

import copy
import json
import os
import re
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from select_field import choose_group, choose_option, expect_options
from playwright.sync_api import expect
from stage_one_ui import DesktopUI

SHOTS = os.environ.get("RPA_ONBOARDING_SHOTS")
URL = "http://127.0.0.1:18000"
KEY = "rpa_1a2b3c4d_abcdefghijklmnopqrstuvwxyz0123456789ABWx9z"
SECOND = "rpa_9z8y7x6w_ZYXWVUTSRQPONMLKJIHGFEDCBA9876543210zyAb12"
MASKED, SECOND_MASKED = "rpa_1a2b3c4d…Wx9z", "rpa_9z8y7x6w…Ab12"
SYSTEMS = "/rpa-onboarding/systems"
SCOPE = "/rpa-onboarding/scope"
RECORDS = "/rpa-onboarding/records"
FIREFOX = "/rpa-onboarding/firefox"
OPEN_ROW = "/rpa-onboarding/rows"
PROGRESS = "/rpa-onboarding/progress"
AUTO = "/rpa-onboarding/auto"
AUTOMATION = "/rpa-onboarding/automation"
SYSTEM_CONFIG = "/system/config"
# When the first of the stand-in's records was made; one every seven minutes since.
STARTED = datetime(2026, 11, 28, 6, 0)
OPENING = [("GET", "/rpa-onboarding/connection"), ("GET", SCOPE), ("GET", SYSTEMS), ("GET", FIREFOX), ("GET", PROGRESS)]


FIREFOX_PROBLEMS = {
    "rpa_firefox_not_installed": (409, "The bundled browser is not installed yet"),
    "rpa_firefox_failed": (503, "The bundled browser could not be started"),
    "rpa_firefox_not_closed": (503, "The bundled browser could not be closed"),
}


def at(state, reason=None, message=None, order_no=None):
    """How far a row has come with a system, as the server reports it."""
    return {"state": state, "reason": reason, "message": message, "order_no": order_no}


def account(number, email, exit_ip, *onboarded, proxy_ok=True):
    """An account of the account library as the server lists it: `profile_id` is its row's id."""
    return {"profile_id": f"sample-{number}", "email": email, "exit_ip": exit_ip, "proxy_ok": proxy_ok, "onboarded": list(onboarded)}


def records():
    """255 records, oldest first: enough for three pages, with every result among the newest."""
    accounts = [(row["profile_id"], row["email"]) for rows in ROWS.values() for row in rows]
    newest = [("018", "done"), ("017", "unknown"), ("016", "failed"), ("019", "done"), ("032", "done")]
    made = []
    for number in range(1, 256):
        back = 255 - number
        if back < len(newest):
            profile, email = next(item for item in accounts if item[0] == f"sample-{newest[back][0]}")
            result = newest[back][1]
        else:
            profile, email = accounts[number % len(accounts)]
            result = "failed" if number % 11 == 5 else "done"
        made.append({
            "id": number, "at": (STARTED + timedelta(minutes=7 * number)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            # An account has no name; the oldest ten are from before the account library, of profiles.
            "profile_id": profile, "profile_name": f"旧配置-{number:03d}" if number <= 10 else "", "email": email,
            "system": "iwz", "system_name": "ClaudeGateway",
            # The oldest one failed before the platform gave it a number.
            "order_no": None if number == 1 else f"IWZ-ACC-20261129-{number - 132:06d}" if number > 132 else f"IWZ-ACC-20261128-{number:06d}",
            "result": "failed" if number == 1 else result,
            "reason": {"failed": "该账号已存在", "unknown": "创建超时，结果未知", "done": None}[
                "failed" if number == 1 else result
            ],
        })
    return made


# Groups of the account library: a group is told by its name, which is its id.
GROUPS = [{"id": "德国住宅9", "name": "德国住宅9"}, {"id": "英国住宅3", "name": "英国住宅3"}]
ROWS = {
    "德国住宅9": [
        account("019", "mia.keller@example.test", "203.0.113.19", "iwz"),
        account("018", "jonas.weber@example.test", "203.0.113.18"),
        account("017", "lena.fischer@example.test", "203.0.113.17"),
        # Its proxy failed its last check; where it came out before is kept.
        account("016", "paul.schmidt@example.test", "203.0.113.16", proxy_ok=False),
    ],
    "英国住宅3": [
        account("032", "amy.turner@example.test", "198.51.100.32", "iwz"),
        account("031", "tom.hughes@example.test", "198.51.100.31"),
    ],
}


def system(code, name, **values):
    """A system as the server reports it, without what this installation keeps for it."""
    return {"code": code, "name": name, "version": "v1", "open": True, "params": [],
            "params_supported": True, **values}


def param(key, label, kind="text", **values):
    return {"key": key, "label": label, "type": kind, "required": False, "options": None, "hint": None, **values}


GATEWAY = system("iwz", "ClaudeGateway")
ONEDAY = system("oneday", "1DayAPI", params=[
    param("node", "Exit node", "select", required=True, options=[{"value": "worker-01", "label": "worker-01"}, {"value": "worker-02", "label": "worker-02"}]),
    param("concurrency", "Concurrency limit", "number", hint="Leave empty for the platform default."),
    param("note", "Notes"),
])


class RpaOnboardingUI(DesktopUI):
    def setUp(self):
        super().setUp()
        self.role = "administrator"
        # The stand-in server: what is saved, the keys the platform accepts, and how it fails.
        self.accepted = {KEY: "Desk one", SECOND: "Desk two"}
        self.saved = {"url": URL, "key": KEY}
        self.refused = False
        # "down": the platform cannot be reached; "strange": it does not answer like itself.
        self.failing = None
        self.requests = []
        # What the platform has, and what this installation keeps: the ticks and the values.
        self.systems = [copy.deepcopy(GATEWAY), copy.deepcopy(ONEDAY)]
        self.picked = {"iwz"}
        self.values = {}
        # Why the systems cannot be read, as the server says it: "rpa_unavailable", "rpa_response_invalid".
        self.systems_problem = None
        # Set to have saving a tick or the parameters fail.
        self.saving_fails = False
        # The account library's accounts by group, and the group chosen as the scope.
        self.rows = copy.deepcopy(ROWS)
        self.scope = None
        # Set to have choosing a group fail.
        self.choosing_fails = False
        # The built-in browser for casual use: whether it is open, and why it would not open or close.
        self.firefox = "closed"
        self.firefox_problem = None
        # The profiles whose browser runs, and why one would not start: as the server says it.
        self.running = set()
        self.launch_problem = None
        # How far the watched rows have come: {profile: {system: {state, reason, message, order_no}}}.
        self.progress = {}
        # Every onboarding recorded so far, oldest first; set the flag to have reading them fail.
        self.records = records()
        self.records_fail = False
        # The first block: the switch, the level and whether a password is saved; never the password.
        self.automation = {"enabled": True, "locked": False, "human_level": "basic", "password_saved": True}
        # Set to have saving any of the three fail.
        self.automation_fails = False
        # The whole-group queue as the server reports it.
        self.auto = {"state": "idle", "pause_reason": None, "run": None, "rows": []}
        # Set to (status, code, message) to have starting the queue refused.
        self.auto_problem = None
        # What was asked of the server outside this page's own routes.
        self.elsewhere = []

    def scope_data(self):
        groups = [{**group, "size": len(self.rows[group["id"]])} for group in GROUPS if self.rows.get(group["id"])]
        ids = [group["id"] for group in groups]
        chosen = self.scope if self.scope in ids else (ids[0] if ids else None)
        return {"groups": groups, "group": chosen, "rows": self.rows[chosen] if chosen else []}

    def connection(self):
        if self.saved is None:
            return {"saved": False, "url": URL, "preview": None, "key_name": None, "read_at": None,
                    "refused": False, "refused_at": None, "encrypted": None}
        key = self.saved["key"]
        return {
            "saved": True, "url": self.saved["url"], "preview": f"{key[:12]}…{key[-4:]}",
            "key_name": self.accepted.get(key), "read_at": "2026-11-29T12:00:00+00:00",
            "refused": self.refused, "refused_at": "2026-11-29T12:05:00+00:00" if self.refused else None,
            "encrypted": True,
        }

    def failure(self, route):
        """Why the platform could not be asked, as the server reports it; None when it can."""
        if self.failing == "down":
            return route.fulfill(status=503, json={"error": {"code": "rpa_unavailable", "message": "The RPA platform could not be reached: ConnectError"}})
        if self.failing == "strange":
            return route.fulfill(status=502, json={"error": {"code": "rpa_response_invalid", "message": "This address did not answer like an RPA platform."}})
        return None

    def route(self, route):
        request = route.request
        path = request.url.split("/api/v1", 1)[1]
        if path == "/auth/session":
            return route.fulfill(json={
                "user_auth_enabled": self.role != "administrator", "authenticated": True,
                "username": None if self.role == "administrator" else "member", "role": self.role,
                "actor_kind": "anonymous_local" if self.role == "administrator" else "session",
                "can_manage_access": self.role == "administrator",
            })
        if not path.startswith("/rpa-onboarding/"):
            self.elsewhere.append((request.method, path))
            return super().route(route)
        self.requests.append((request.method, path, request.post_data))
        if path == AUTOMATION and request.method == "GET":
            return route.fulfill(json=self.automation)
        if path.startswith(AUTOMATION) and request.method == "PUT":
            body = request.post_data_json
            if self.automation_fails:
                return route.fulfill(status=500, json={"error": {"code": "internal_error", "message": "The server could not save it"}})
            if path == AUTOMATION:
                if self.automation["locked"]:
                    return route.fulfill(status=409, json={"error": {"code": "rpa_automation_locked", "message": "Automation is set by CPM_AUTOMATION_ENABLED"}})
                self.automation["enabled"] = body["enabled"]
                # A running queue pauses between rows once automation is off.
                if not body["enabled"] and self.auto["state"] == "running":
                    self.auto = {**self.auto, "state": "paused", "pause_reason": "automation_off"}
            elif path == f"{AUTOMATION}/human-level":
                self.automation["human_level"] = body["level"]
            else:
                self.automation["password_saved"] = True
            return route.fulfill(json=self.automation)
        if path == "/rpa-onboarding/connection" and request.method == "GET":
            return route.fulfill(json=self.connection())
        if path == "/rpa-onboarding/connection" and request.method == "PUT":
            body = request.post_data_json
            if self.failing:
                return self.failure(route)
            if body["key"] not in self.accepted:
                return route.fulfill(status=409, json={"error": {"code": "rpa_key_refused", "message": "The RPA platform refused the key: it is invalid or was disabled."}})
            replaced = self.saved is not None
            self.saved, self.refused = {"url": body["url"], "key": body["key"]}, False
            return route.fulfill(json={"connection": self.connection(), "replaced": replaced})
        if path == "/rpa-onboarding/connection/refresh" and request.method == "POST":
            if self.failing:
                return self.failure(route)
            self.refused = self.saved["key"] not in self.accepted
            return route.fulfill(json=self.connection())
        if path.split("?")[0] == RECORDS and request.method == "GET":
            if self.records_fail:
                return route.fulfill(status=500, json={"error": {"code": "internal_error", "message": "The server could not read them"}})
            query = dict(item.split("=") for item in path.split("?")[1].split("&")) if "?" in path else {}
            before, limit = int(query.get("before", 10**9)), int(query.get("limit", 100))
            older = [item for item in reversed(self.records) if item["id"] < before]
            return route.fulfill(json={"records": older[:limit], "total": len(self.records), "left": max(0, len(older) - limit)})
        if path == FIREFOX and request.method == "GET":
            return route.fulfill(json={"state": self.firefox})
        if path in (f"{FIREFOX}/open", f"{FIREFOX}/close") and request.method == "POST":
            if self.firefox_problem:
                status, message = FIREFOX_PROBLEMS[self.firefox_problem]
                return route.fulfill(status=status, json={"error": {"code": self.firefox_problem, "message": message}})
            self.firefox = "open" if path.endswith("/open") else "closed"
            return route.fulfill(json={"state": self.firefox})
        if path.startswith(f"{OPEN_ROW}/") and path.endswith("/open") and request.method == "POST":
            profile = path.split("/")[3]
            if self.launch_problem:
                status, code, message = self.launch_problem
                return route.fulfill(status=status, json={"error": {"code": code, "message": message}})
            was = profile in self.running
            self.running.add(profile)
            # Watched from now on for what is ticked; what is known of a system is kept.
            known = self.progress.get(profile, {})
            self.progress[profile] = {code: known.get(code, at("waiting")) for code in sorted(self.picked)}
            return route.fulfill(json={"profile_id": profile, "browser": "already_running" if was else "launched",
                                       "url": "https://claude.ai", "systems": sorted(self.picked)})
        if path.startswith(f"{OPEN_ROW}/") and path.endswith("/retry") and request.method == "POST":
            profile = path.split("/")[3]
            if self.launch_problem:
                status, code, message = self.launch_problem
                return route.fulfill(status=status, json={"error": {"code": code, "message": message}})
            was = profile in self.running
            self.running.add(profile)
            self.progress[profile] = {code: at("waiting_page") for code in sorted(self.picked)}
            return route.fulfill(json={"profile_id": profile, "browser": "already_running" if was else "launched",
                                       "url": "https://claude.ai/new", "systems": sorted(self.picked)})
        if path == AUTO and request.method == "GET":
            return route.fulfill(json=self.auto)
        if path == AUTO and request.method == "POST" and self.auto_problem:
            status, code, message = self.auto_problem
            return route.fulfill(status=status, json={"error": {"code": code, "message": message}})
        if path == PROGRESS and request.method == "GET":
            return route.fulfill(json={"rows": self.progress})
        if path == SCOPE and request.method == "GET":
            return route.fulfill(json=self.scope_data())
        if path == SCOPE and request.method == "PUT":
            group = request.post_data_json["group"]
            if self.choosing_fails:
                return route.fulfill(status=500, json={"error": {"code": "internal_error", "message": "The server could not save it"}})
            if not self.rows.get(group):
                return route.fulfill(status=404, json={"error": {"code": "rpa_scope_unavailable", "message": "This group has no account"}})
            self.scope = group
            return route.fulfill(json=self.scope_data())
        if path == SYSTEMS and request.method == "GET":
            if self.saved is None:
                return route.fulfill(status=409, json={"error": {"code": "rpa_connection_missing", "message": "Save an address and a key first"}})
            if self.saved["key"] not in self.accepted:
                self.refused = True
                return route.fulfill(json={"connection": self.connection(), "systems": [], "problem": "rpa_key_refused"})
            if self.systems_problem:
                return route.fulfill(json={"connection": self.connection(), "systems": [], "problem": self.systems_problem})
            self.refused = False
            listed = [
                {**item, "picked": item["code"] in self.picked, "values": self.values.get(item["code"], {})}
                for item in self.systems
            ]
            return route.fulfill(json={"connection": self.connection(), "systems": listed, "problem": None})
        if path.startswith(f"{SYSTEMS}/") and request.method == "PUT":
            if self.saving_fails:
                return route.fulfill(status=500, json={"error": {"code": "internal_error", "message": "The server could not save it"}})
            code, what = path.split("/")[3:5]
            body = request.post_data_json
            if what == "picked":
                (self.picked.add if body["picked"] else self.picked.discard)(code)
                return route.fulfill(json={"code": code, "picked": body["picked"]})
            self.values[code] = body["values"]
            return route.fulfill(json={"code": code, "values": body["values"]})
        return route.fulfill(status=404, json={"detail": "Not Found"})

    def open(self):
        self.page.goto(f"{self.origin}/rpa-onboarding/")
        expect(self.page.get_by_test_id("rpa-connection")).to_be_visible()

    def system(self, code):
        return self.page.get_by_test_id(f"rpa-system-{code}")

    def toggle(self, code):
        return self.system(code).locator("button[aria-controls^='rpa-system-body-']")

    def pick(self, code):
        return self.system(code).get_by_role("checkbox")

    def row(self, profile):
        return self.page.locator(f"[data-testid=rpa-rows] tr[data-row=sample-{profile}]")

    def onboard(self, profile):
        return self.row(profile).get_by_role("button", name="Onboard")

    def box(self, locator):
        return locator.bounding_box()

    def open_systems(self):
        return self.page.locator("[data-testid^=rpa-system-][data-open=true]").evaluate_all(
            "items => items.map(item => item.dataset.testid.replace('rpa-system-', ''))"
        )

    def block(self):
        return self.page.get_by_test_id("rpa-connection")

    def panels(self):
        return self.page.locator("[data-testid^=rpa-system-][data-open]")

    def empty(self):
        """The one line the systems block shows when there is no panel to show."""
        return self.page.get_by_test_id("rpa-systems-empty")

    def refresh(self):
        self.block().get_by_role("button", name="Refresh").click()
        expect(self.block().get_by_role("button", name="Refresh")).to_be_enabled()

    def group(self):
        return self.page.get_by_test_id("rpa-group")

    def fx(self):
        return self.page.get_by_test_id("rpa-firefox")

    def state_of(self, profile, system="iwz"):
        """What a row says of a system, beside the system's name."""
        return self.row(profile).locator(f"[data-system={system}] span").nth(1)

    def press_fx(self, to):
        """Press the Firefox button and wait for the server's answer to it."""
        with self.page.expect_response(lambda response: response.url.endswith(f"{FIREFOX}/{to}")):
            self.fx().click()

    def choose(self, group):
        """Choose a group, and wait for the server's answer to it."""
        with self.page.expect_response(lambda response: response.url.endswith(SCOPE) and response.request.method == "PUT"):
            choose_group(self.group(), group)

    def asked(self, method=None):
        return [call[:2] for call in self.requests if method is None or call[0] == method]

    def rpa_asked(self):
        """The rpa-onboarding requests, without the reads of the queue and of the first block."""
        return [call for call in self.asked() if call[1] != AUTO and call != ("GET", AUTOMATION)]

    def change(self, key, url=None):
        """Open the form, type an address and a key, and save."""
        if self.page.get_by_test_id("rpa-url").count():
            self.block().get_by_role("button", name="Change").click()
        if url is not None:
            self.block().get_by_label("Platform address").fill(url)
        self.block().get_by_label("API key").fill(key)
        self.block().get_by_role("button", name="Save and verify").click()

    # --- the page as a whole -------------------------------------------------------

    def test_four_blocks_in_order_and_no_title(self):
        self.open()
        expect(self.page.locator("main h2")).to_have_text(["Automation", "RPA platform connection", "Systems to onboard to", "Configuration scope"])
        tops = [self.box(self.page.locator("main h2").nth(index))["y"] for index in range(4)]
        # Each heading is numbered as it stands.
        self.assertEqual(self.page.locator("main h2").evaluate_all("items => items.map(item => item.previousElementSibling.textContent)"), ["1", "2", "3", "4"])
        self.assertEqual(tops, sorted(tops))
        # The title is there for a screen reader only, and nothing introduces the page.
        heading = self.page.locator("main h1")
        expect(heading).to_have_text("RPA onboarding")
        self.assertLessEqual(self.box(heading)["width"], 1)
        expect(self.page.locator("main header")).to_have_count(0)
        # No note says what Onboard does: the first thing on the page is its first block.
        expect(self.page.get_by_role("note")).to_have_count(0)
        self.assertEqual(self.page.locator("main h1 + *").evaluate("item => item.getAttribute('aria-labelledby')"), "rpa-block-automation")

    # --- the automation block -------------------------------------------------------

    def automation_block(self):
        return self.page.get_by_test_id("rpa-automation")

    def switch(self):
        return self.page.get_by_test_id("rpa-automation-switch")

    def level(self):
        return self.page.get_by_test_id("rpa-human-level")

    def password(self):
        return self.automation_block().get_by_label("Authentik password")

    def automation_saved(self, path=AUTOMATION):
        return [json.loads(body) for method, asked, body in self.requests if method == "PUT" and asked == path]

    def test_the_automation_block_shows_the_three_settings_in_one_row_without_a_sentence(self):
        self.automation.update(enabled=True, human_level="realistic", password_saved=True)
        self.open()
        block = self.automation_block()
        expect(self.switch()).to_have_attribute("aria-checked", "true")
        expect(self.level()).to_have_text("Realistic")
        expect_options(self.level(), ["Off (fastest, least human-like)", "Basic", "Realistic"])
        expect(self.password()).to_have_attribute("placeholder", "Saved; enter a new one to replace it")
        expect(self.password()).to_have_value("")
        expect(block.get_by_role("button", name="Save password")).to_be_disabled()
        # One row: the switch, the level and the password box are side by side.
        tops = [self.box(item)["y"] for item in (self.switch(), self.level(), self.password())]
        lefts = [self.box(item)["x"] for item in (self.switch(), self.level(), self.password())]
        self.assertLess(max(tops) - min(tops), 12)
        self.assertEqual(lefts, sorted(lefts))
        # The card says nothing beyond its three labels and the button.
        self.assertEqual(
            [line for line in block.inner_text().splitlines() if line.strip() and line not in ("Off (fastest, least human-like)", "Basic", "Realistic")],
            ["Master switch", "Human level", "Authentik password", "Save password"],
        )

    def test_the_three_settings_are_each_on_their_own_row_in_a_narrow_window(self):
        self.page.set_viewport_size({"width": 560, "height": 900})
        self.open()
        tops = [self.box(item)["y"] for item in (self.switch(), self.level(), self.password())]
        self.assertEqual(tops, sorted(tops))
        self.assertGreater(tops[1] - tops[0], 30)
        self.assertGreater(tops[2] - tops[1], 30)
        self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 560)

    def test_the_switch_is_saved_as_it_is_pressed_and_decides_auto_onboarding(self):
        self.automation["enabled"] = False
        self.open()
        start = self.page.get_by_test_id("rpa-auto-start")
        expect(self.switch()).to_have_attribute("aria-checked", "false")
        expect(start).to_be_disabled()
        expect(start).to_have_attribute("title", "Turn automation on to use auto onboarding.")
        # A row can be onboarded all the same: its browser is opened and left alone.
        expect(self.onboard("018")).to_be_enabled()

        self.switch().click()

        expect(self.switch()).to_have_attribute("aria-checked", "true")
        expect(self.page.get_by_role("status").filter(has_text="Automation turned on")).to_be_visible()
        expect(start).to_be_enabled()
        self.assertIsNone(start.get_attribute("title"))
        self.switch().click()
        expect(self.switch()).to_have_attribute("aria-checked", "false")
        expect(self.page.get_by_role("status").filter(has_text="Automation turned off")).to_be_visible()
        expect(start).to_be_disabled()
        self.assertEqual(self.automation_saved(), [{"enabled": True}, {"enabled": False}])

    def test_a_switch_the_environment_decides_is_shown_but_not_offered(self):
        self.automation.update(enabled=True, locked=True)
        self.open()
        expect(self.switch()).to_have_attribute("aria-checked", "true")
        expect(self.switch()).to_be_disabled()
        expect(self.switch()).to_have_attribute("title", "Set by CPM_AUTOMATION_ENABLED in the environment. Change it there and restart.")
        self.assertEqual(self.automation_saved(), [])

    def test_a_switch_that_cannot_be_saved_stays_as_it_was(self):
        self.automation["enabled"] = False
        self.automation_fails = True
        self.open()
        self.switch().click()
        expect(self.page.get_by_role("status").filter(has_text="Could not change automation")).to_be_visible()
        expect(self.switch()).to_have_attribute("aria-checked", "false")
        expect(self.page.get_by_test_id("rpa-auto-start")).to_be_disabled()

    def test_the_human_level_is_saved_as_it_is_chosen(self):
        self.open()
        expect(self.level()).to_have_text("Basic")
        choose_option(self.level(), "Realistic")
        expect(self.page.get_by_role("status").filter(has_text="Human level saved")).to_be_visible()
        expect(self.level()).to_have_text("Realistic")
        self.assertEqual(self.automation_saved(f"{AUTOMATION}/human-level"), [{"level": "realistic"}])
        self.automation_fails = True
        choose_option(self.level(), "Off (fastest, least human-like)")
        expect(self.page.get_by_role("status").filter(has_text="Could not save the human level")).to_be_visible()
        expect(self.level()).to_have_text("Realistic")

    def test_the_password_is_saved_on_its_button_and_never_shown(self):
        self.automation["password_saved"] = False
        self.open()
        save = self.automation_block().get_by_role("button", name="Save password")
        expect(self.password()).to_have_attribute("placeholder", "Not saved yet")
        expect(self.password()).to_have_attribute("type", "password")
        self.password().fill("shared-secret")
        self.assertEqual(self.automation_saved(f"{AUTOMATION}/authentik-password"), [], "typing saves nothing")
        save.click()
        expect(self.page.get_by_role("status").filter(has_text="Authentik password saved")).to_be_visible()
        expect(self.password()).to_have_value("")
        expect(self.password()).to_have_attribute("placeholder", "Saved; enter a new one to replace it")
        expect(save).to_be_disabled()
        self.assertEqual(self.automation_saved(f"{AUTOMATION}/authentik-password"), [{"password": "shared-secret"}])
        self.assertNotIn("shared-secret", self.page.content())

    def test_a_row_refused_for_the_missing_password_leads_to_the_password_box(self):
        self.automation["password_saved"] = False
        self.launch_problem = (409, "rpa_sso_password_missing", "Set the Authentik password first")
        self.open()
        self.onboard("018").click()
        toast = self.page.get_by_role("status").filter(has_text="Could not launch browser")
        expect(toast).to_contain_text("Set the Authentik password first")
        expect(self.password()).to_be_focused()
        self.assertEqual(self.running, set())

    def test_auto_onboarding_cannot_start_until_the_password_is_saved(self):
        self.automation["password_saved"] = False
        self.open()
        start = self.page.get_by_test_id("rpa-auto-start")
        expect(self.switch()).to_have_attribute("aria-checked", "true")
        expect(start).to_be_disabled()
        expect(start).to_have_attribute("title", "Set the Authentik password first")

        self.password().fill("shared-secret")
        self.automation_block().get_by_role("button", name="Save password").click()

        expect(start).to_be_enabled()
        self.assertIsNone(start.get_attribute("title"))

    def test_with_automation_off_the_auto_button_names_the_switch_not_the_password(self):
        self.automation.update(enabled=False, password_saved=False)
        self.open()
        start = self.page.get_by_test_id("rpa-auto-start")
        expect(start).to_be_disabled()
        expect(start).to_have_attribute("title", "Turn automation on to use auto onboarding.")
        self.switch().click()
        # On now, and the next thing in the way is said.
        expect(start).to_be_disabled()
        expect(start).to_have_attribute("title", "Set the Authentik password first")

    def test_a_paused_queue_cannot_be_resumed_until_the_password_is_saved(self):
        rows = [{"position": 0, "profile_id": "sample-018", "email": "jonas.weber@example.test", "state": "done", "reason": None},
                {"position": 1, "profile_id": "sample-017", "email": "lena.fischer@example.test", "state": "queued", "reason": None}]
        self.auto = {"state": "paused", "pause_reason": "paused", "run": None, "rows": rows}
        self.automation["password_saved"] = False
        self.open()
        resume = self.page.get_by_test_id("rpa-auto-resume")
        expect(resume).to_be_disabled()
        expect(resume).to_have_attribute("title", "Set the Authentik password first")
        expect(self.page.get_by_test_id("rpa-auto-stop")).to_be_enabled()

        self.password().fill("shared-secret")
        self.automation_block().get_by_role("button", name="Save password").click()

        expect(resume).to_be_enabled()

    def test_a_start_refused_for_the_missing_password_leads_to_the_password_box(self):
        self.open()
        start = self.page.get_by_test_id("rpa-auto-start")
        expect(start).to_be_enabled()
        # The page was read while a password was saved; the server knows better by now.
        self.automation["password_saved"] = False
        self.auto_problem = (409, "rpa_sso_password_missing", "Set the Authentik password first")

        start.click()

        toast = self.page.get_by_role("status").filter(has_text="Could not change the auto onboarding queue")
        expect(toast).to_contain_text("Set the Authentik password first")
        expect(self.password()).to_be_focused()
        expect(self.password()).to_have_attribute("placeholder", "Not saved yet")
        expect(start).to_be_disabled()

    def test_a_paused_queue_cannot_be_resumed_while_automation_is_off(self):
        rows = [{"position": 0, "profile_id": "sample-018", "email": "jonas.weber@example.test", "state": "done", "reason": None},
                {"position": 1, "profile_id": "sample-017", "email": "lena.fischer@example.test", "state": "queued", "reason": None}]
        self.auto = {"state": "running", "pause_reason": None, "run": None, "rows": rows}
        self.open()
        expect(self.page.get_by_test_id("rpa-auto-pause")).to_be_visible()

        self.switch().click()

        # The run stops between two rows; it is the server that pauses it.
        resume = self.page.get_by_test_id("rpa-auto-resume")
        expect(resume).to_be_visible(timeout=6000)
        expect(resume).to_be_disabled()
        expect(resume).to_have_attribute("title", "Turn automation on to use auto onboarding.")
        expect(self.page.get_by_test_id("rpa-auto-status")).to_contain_text("Paused")
        expect(self.page.get_by_test_id("rpa-auto-stop")).to_be_enabled()
        self.switch().click()
        expect(resume).to_be_enabled()

    def test_an_operator_has_the_block_and_the_page_never_reads_settings(self):
        self.role = "operator"
        self.automation["enabled"] = False
        self.open()
        expect(self.switch()).to_be_enabled()
        self.switch().click()
        expect(self.switch()).to_have_attribute("aria-checked", "true")
        choose_option(self.level(), "Off (fastest, least human-like)")
        expect(self.level()).to_have_text("Off (fastest, least human-like)")
        self.password().fill("shared")
        self.automation_block().get_by_role("button", name="Save password").click()
        expect(self.page.get_by_role("status").filter(has_text="Authentik password saved")).to_be_visible()
        # Settings is the administrator's: asking it as an operator would be refused.
        self.assertEqual([call for call in self.elsewhere if call[1].startswith("/system/")], [])

    def test_the_menu_has_no_settings_and_the_page_does_not_name_it(self):
        self.automation["enabled"] = False
        self.open()
        self.assertEqual(
            self.page.locator("nav a").evaluate_all("items => items.map(item => item.textContent.trim())"),
            ["Account library", "RPA onboarding"],
        )
        expect(self.page.get_by_role("link", name="Settings")).to_have_count(0)
        self.assertNotIn("Settings", self.page.locator("main").inner_text())
        self.assertNotIn("Settings", self.page.get_by_test_id("rpa-auto-start").get_attribute("title"))

    def test_nothing_of_the_old_way_of_working_is_on_the_page(self):
        self.open()
        # What must not come back are the old page's buttons and its box for a code.
        text = self.page.locator("main").inner_text()
        for word in ["Run", "Stop", "authorize link", "Authorization code", "Finish authorizing", "Close browser", "Submit"]:
            self.assertNotIn(word, text)
        for name in ["Run", "Stop", "Generate authorize link", "Finish authorizing", "Submit"]:
            expect(self.page.get_by_role("button", name=name, exact=True)).to_have_count(0)
        expect(self.page.locator("main textarea")).to_have_count(0)
        expect(self.page.get_by_role("dialog")).to_have_count(0)

    def test_onboarding_asks_for_the_rows_browser_and_for_nothing_else(self):
        self.open()
        expect(self.panels()).to_have_count(2)
        with self.page.expect_response(lambda response: response.url.endswith("/open")):
            self.onboard("018").click()
        expect(self.onboard("018")).to_be_enabled()
        expect(self.state_of("018")).to_have_text("Waiting for sign-in…")
        # One request to open this row's browser, then how far it has come; no record is read.
        self.assertEqual(self.rpa_asked()[len(OPENING):][:2], [("POST", f"{OPEN_ROW}/sample-018/open"), ("GET", PROGRESS)])
        self.assertEqual(set(self.rpa_asked()[len(OPENING):][1:]), {("GET", PROGRESS)})
        self.assertEqual(self.running, {"sample-018"})

    def test_a_server_that_cannot_be_reached_is_said_and_can_be_retried(self):
        self.page.route("**/api/v1/rpa-onboarding/connection", lambda route: route.abort())
        self.page.goto(f"{self.origin}/rpa-onboarding/")
        expect(self.page.get_by_role("heading", name="Cannot reach the API")).to_be_visible()
        self.page.unroute("**/api/v1/rpa-onboarding/connection")
        self.page.get_by_role("button", name="Retry").click()
        expect(self.page.get_by_test_id("rpa-key")).to_have_text(MASKED)

    def test_the_page_is_in_the_menu_for_administrators_and_operators_only(self):
        self.open()
        link = self.page.get_by_role("link", name="RPA onboarding", exact=True)
        expect(link).to_have_attribute("aria-current", "page")
        above = self.page.get_by_role("link", name="Account library", exact=True)
        self.assertGreater(self.box(link)["y"], self.box(above)["y"])
        self.role = "operator"
        self.open()
        expect(self.page.get_by_role("link", name="RPA onboarding", exact=True)).to_be_visible()
        self.role = "viewer"
        self.page.goto(f"{self.origin}/rpa-onboarding/")
        expect(self.page.get_by_role("alert").filter(has_text="Access denied")).to_be_visible()
        expect(self.page.get_by_role("link", name="RPA onboarding", exact=True)).to_have_count(0)

    # --- the connection ------------------------------------------------------------

    def test_the_connection_shows_the_address_and_a_masked_key_and_nothing_under_them(self):
        self.open()
        expect(self.page.get_by_test_id("rpa-url")).to_have_text(URL)
        expect(self.page.get_by_test_id("rpa-key")).to_have_text(MASKED)
        self.assertEqual(self.block().inner_text().split("\n"), ["ADDRESS AND KEY", URL, MASKED, "Refresh", "Change"])
        expect(self.page.get_by_test_id("rpa-refused")).to_have_count(0)
        self.assertNotIn(KEY, self.page.content())

    def test_a_typed_address_and_key_are_judged_before_anything_is_sent(self):
        self.open()
        self.block().get_by_role("button", name="Change").click()
        address, key = self.block().get_by_label("Platform address"), self.block().get_by_label("API key")
        expect(address).to_have_value(URL)
        expect(key).to_have_value("")
        expect(key).to_have_attribute("type", "password")
        self.block().get_by_role("button", name="Show").click()
        expect(key).to_have_attribute("type", "text")
        save, alert = self.block().get_by_role("button", name="Save and verify"), self.block().get_by_role("alert")

        save.click()
        expect(alert).to_have_text("Enter the API key.")
        key.fill("rpa_1a2b 3c4d")
        save.click()
        expect(alert).to_have_text("A key has no spaces or line breaks in it.")
        key.fill(SECOND)
        address.fill("http://rpa.example.test:18000")
        save.click()
        expect(alert).to_have_text("An RPA platform that is not on this computer must use HTTPS.")
        address.fill("not an address")
        save.click()
        expect(alert).to_have_text("The address should look like http://127.0.0.1:18000.")
        self.assertEqual([call for call in self.requests if call[0] != "GET"], [])

    def test_a_key_the_platform_accepts_takes_the_place_of_the_saved_one(self):
        self.open()
        self.change(f"  {SECOND} ", url="https://rpa.example.test/")
        expect(self.page.get_by_test_id("rpa-key")).to_have_text(SECOND_MASKED)
        expect(self.page.get_by_test_id("rpa-url")).to_have_text("https://rpa.example.test")
        # The address goes as the origin and the key without the space around it.
        saved = [call for call in self.requests if call[0] == "PUT"]
        self.assertEqual([call[1] for call in saved], ["/rpa-onboarding/connection"])
        self.assertEqual(json.loads(saved[0][2]), {"url": "https://rpa.example.test", "key": SECOND})
        # Another address is another platform: its systems are read right after.
        self.assertEqual(self.requests[-1][:2], ("GET", "/rpa-onboarding/systems"))
        self.assertNotIn(SECOND, self.page.content())
        # Opened again, the form starts from the address in use and an empty key.
        self.block().get_by_role("button", name="Change").click()
        expect(self.block().get_by_label("Platform address")).to_have_value("https://rpa.example.test")
        expect(self.block().get_by_label("API key")).to_have_value("")

    def test_the_platforms_initial_key_without_a_prefix_can_be_saved(self):
        initial = "5f2c9a71d3e84b06a1c7f09e2b4d6835c0e19a7b3d5f42681ace0b9d7f351c24"
        self.accepted[initial] = "initial"
        self.open()
        self.change(initial)
        expect(self.page.get_by_test_id("rpa-key")).to_have_text("5f2c9a71d3e8…1c24")

    def test_a_key_the_platform_refuses_leaves_the_saved_connection_as_it_was(self):
        self.open()
        self.change("rpa_unknown_key_0000")
        expect(self.block().get_by_role("alert")).to_have_text(
            "The RPA platform refused this key: it is invalid or was disabled. The saved connection was not changed."
        )
        # The form stays open with what was typed, to be corrected.
        expect(self.block().get_by_label("API key")).to_have_value("rpa_unknown_key_0000")
        self.block().get_by_label("API key").press("Escape")
        expect(self.page.get_by_test_id("rpa-key")).to_have_text(MASKED)
        self.assertEqual(self.saved["key"], KEY)

    def test_a_platform_that_cannot_be_reached_or_is_not_one_saves_nothing(self):
        self.open()
        self.failing = "down"
        self.change(SECOND)
        expect(self.block().get_by_role("alert")).to_have_text(
            "The RPA platform could not be reached at this address. The saved connection was not changed."
        )
        self.failing = "strange"
        self.block().get_by_role("button", name="Save and verify").click()
        expect(self.block().get_by_role("alert")).to_have_text(
            "This address did not answer like an RPA platform. The saved connection was not changed."
        )
        self.block().get_by_role("button", name="Cancel").click()
        expect(self.page.get_by_test_id("rpa-key")).to_have_text(MASKED)

    def test_with_nothing_saved_the_form_is_shown_and_the_rest_waits(self):
        self.saved = None
        self.open()
        expect(self.block().get_by_label("Platform address")).to_have_value(URL)
        expect(self.block().get_by_role("button", name="Cancel")).to_have_count(0)
        expect(self.page.get_by_test_id("rpa-url")).to_have_count(0)
        expect(self.empty()).to_contain_text("Once an address and a key are saved and verified")
        self.assertEqual(sorted(self.rpa_asked()), sorted([OPENING[0], OPENING[1], OPENING[3], OPENING[4]]), "nothing to read the systems with")
        # The profiles are this installation's own, so they are listed all the same.
        expect(self.page.locator("[data-testid=rpa-rows] tbody tr")).to_have_count(4)
        expect(self.row("018")).to_contain_text("Shown once the RPA platform is connected")
        expect(self.page.get_by_test_id("rpa-rows").get_by_role("button", name="Onboard", disabled=False)).to_have_count(0)

        self.change("rpa_unknown_key_0000")
        expect(self.block().get_by_role("alert")).to_have_text(
            "The RPA platform refused this key: it is invalid or was disabled. Nothing was saved."
        )
        self.block().get_by_label("API key").fill(KEY)
        self.block().get_by_label("API key").press("Enter")
        expect(self.page.get_by_test_id("rpa-key")).to_have_text(MASKED)
        # The systems are read as soon as there is a connection to read them with.
        expect(self.panels()).to_have_count(2)
        expect(self.onboard("018")).to_be_enabled()

    def test_refresh_asks_the_platform_and_writes_nothing_while_all_is_well(self):
        self.open()
        expect(self.panels()).to_have_count(2)
        self.refresh()
        # The key is checked, then the systems are read again; the profiles are read again as well.
        since = self.rpa_asked()[len(OPENING):]
        self.assertEqual(sorted(since), sorted([("POST", "/rpa-onboarding/connection/refresh"), ("GET", SYSTEMS), ("GET", SCOPE), ("GET", FIREFOX), ("GET", PROGRESS)]))
        self.assertLess(since.index(("POST", "/rpa-onboarding/connection/refresh")), since.index(("GET", SYSTEMS)))
        self.assertEqual(self.block().inner_text().split("\n"), ["ADDRESS AND KEY", URL, MASKED, "Refresh", "Change"])
        expect(self.panels()).to_have_count(2)

    def test_a_key_disabled_since_is_said_in_red_and_holds_the_page_back(self):
        self.open()
        del self.accepted[KEY]
        self.refresh()
        refused = self.page.get_by_test_id("rpa-refused")
        expect(refused).to_have_text("The key is invalid or was disabled. Change it to a valid one.")
        expect(refused).to_have_class(re.compile("text-danger"))
        # The masked key stays; there is no system to choose and no row can be onboarded.
        expect(self.page.get_by_test_id("rpa-key")).to_have_text(MASKED)
        expect(self.panels()).to_have_count(0)
        expect(self.empty()).to_have_text("Key invalid, systems cannot be read.")
        expect(self.row("018")).to_contain_text("Key invalid, systems unknown")
        expect(self.page.get_by_test_id("rpa-rows").get_by_role("button", name="Onboard", disabled=False)).to_have_count(0)
        self.assertIn(("POST", "/rpa-onboarding/connection/refresh"), self.rpa_asked(), "a refused key reads no systems")

        self.change(SECOND)
        expect(refused).to_have_count(0)
        expect(self.page.get_by_test_id("rpa-key")).to_have_text(SECOND_MASKED)
        expect(self.panels()).to_have_count(2)
        expect(self.pick("iwz")).to_be_enabled()
        expect(self.pick("iwz")).to_be_checked()

    def test_a_key_refused_while_the_systems_are_read_is_said_on_the_connection_too(self):
        del self.accepted[KEY]
        self.open()
        expect(self.page.get_by_test_id("rpa-refused")).to_be_visible()
        expect(self.empty()).to_have_text("Key invalid, systems cannot be read.")

    def test_a_refresh_that_cannot_be_answered_says_so_and_changes_nothing(self):
        self.open()
        self.failing = "down"
        self.block().get_by_role("button", name="Refresh").click()
        toast = self.page.get_by_role("status").filter(has_text="The connection was not refreshed")
        expect(toast).to_contain_text("The RPA platform could not be reached at this address.")
        expect(self.page.get_by_test_id("rpa-refused")).to_have_count(0)
        expect(self.page.get_by_test_id("rpa-key")).to_have_text(MASKED)
        # What was read before stays on the page.
        expect(self.panels()).to_have_count(2)
        expect(self.pick("iwz")).to_be_enabled()

    # --- the systems ---------------------------------------------------------------

    def test_the_platforms_systems_are_listed_one_panel_each_and_only_the_first_is_open(self):
        self.open()
        expect(self.panels()).to_have_count(2)
        self.assertEqual(self.open_systems(), ["iwz"])
        expect(self.toggle("iwz")).to_have_attribute("aria-expanded", "true")
        expect(self.toggle("oneday")).to_have_attribute("aria-expanded", "false")
        # A closed panel is its title row and nothing else.
        expect(self.system("oneday").get_by_test_id("rpa-system-body")).to_have_count(0)
        expect(self.toggle("oneday")).to_contain_text("1DayAPI")
        expect(self.system("oneday").get_by_test_id("rpa-system-counts")).to_have_text("Chosen scope: 4 to onboard · 0 onboarded")
        # Nothing is written beside the block's heading.
        expect(self.page.locator("#rpa-block-systems").locator("xpath=..")).to_have_text("3Systems to onboard to")

    def test_nothing_is_said_of_a_system_the_platform_has_open(self):
        self.open()
        for code in ("iwz", "oneday"):
            expect(self.system(code).get_by_test_id("rpa-system-state")).to_have_count(0)
        title = self.toggle("iwz").inner_text()
        self.assertNotIn("Open", title)
        self.assertNotIn("queue", title)
        self.assertEqual(title.split("\n"), ["ClaudeGateway", "Chosen scope: 3 to onboard · 1 onboarded"])

    def test_a_system_the_platform_has_not_open_says_so_and_cannot_be_ticked(self):
        self.systems[0]["open"] = False
        self.open()
        state = self.system("iwz").get_by_test_id("rpa-system-state")
        expect(state).to_have_text("Not open on the platform")
        expect(state).to_have_class(re.compile("text-danger"))
        expect(self.pick("iwz")).to_be_disabled()
        expect(self.pick("iwz")).to_have_css("appearance", "none")
        expect(self.pick("iwz")).to_have_css("background-color", "rgb(55, 57, 62)")
        expect(self.pick("iwz")).to_have_css("border-top-color", "rgb(86, 89, 95)")
        # Its tick is kept by the server, but it does not count while the platform has it closed.
        expect(self.pick("iwz")).not_to_be_checked()
        expect(self.page.get_by_test_id("rpa-counts")).to_have_text("Accounts in scope 4Systems to onboard to now 0")
        expect(self.row("018")).to_contain_text("No system chosen yet")
        # The panel that opens by itself is the first the platform has open.
        self.assertEqual(self.open_systems(), ["oneday"])
        # It can still be looked at; nowhere is there a way to open it from here.
        self.toggle("iwz").click()
        expect(self.system("iwz").get_by_test_id("rpa-system-fixed")).to_be_visible()
        expect(self.page.locator("main").get_by_role("button", name=re.compile("^(Open|Close|Start|Stop)"))).to_have_count(0)

        self.systems[0]["open"] = True
        self.refresh()
        expect(state).to_have_count(0)
        expect(self.pick("iwz")).to_be_checked()
        expect(self.pick("iwz")).not_to_have_css("appearance", "none")
        self.assertEqual(self.asked("PUT"), [], "the tick came back by itself")

    def test_a_system_the_platform_adds_appears_on_refresh_and_is_not_ticked(self):
        self.systems = [copy.deepcopy(GATEWAY)]
        self.open()
        expect(self.panels()).to_have_count(1)
        self.systems.append(system("crm", "CRM pool"))
        # Nothing reads the platform in between: the page shows what it read until Refresh.
        self.page.wait_for_timeout(600)
        expect(self.panels()).to_have_count(1)
        self.refresh()
        expect(self.panels()).to_have_count(2)
        expect(self.pick("crm")).not_to_be_checked()
        expect(self.pick("iwz")).to_be_checked()
        self.assertEqual(self.open_systems(), ["iwz"], "the panel that was open stays open")

    def test_a_platform_that_cannot_be_reached_lists_no_system_and_says_why(self):
        self.systems_problem = "rpa_unavailable"
        self.open()
        expect(self.panels()).to_have_count(0)
        expect(self.empty()).to_have_text("The RPA platform cannot be reached, so its systems cannot be read.")
        expect(self.empty()).to_have_class(re.compile("text-danger"))
        # The key was not refused, so the connection says nothing.
        expect(self.page.get_by_test_id("rpa-refused")).to_have_count(0)
        expect(self.row("018")).to_contain_text("The systems could not be read")
        expect(self.page.get_by_test_id("rpa-rows").get_by_role("button", name="Onboard", disabled=False)).to_have_count(0)

        self.systems_problem = None
        self.refresh()
        expect(self.panels()).to_have_count(2)
        expect(self.onboard("018")).to_be_enabled()

    def test_an_address_that_is_not_the_platform_lists_no_system_and_says_why(self):
        self.systems_problem = "rpa_response_invalid"
        self.open()
        expect(self.empty()).to_have_text("This address does not answer like an RPA platform, so its systems cannot be read.")

    def test_a_platform_without_a_system_to_onboard_to_says_so(self):
        self.systems = []
        self.open()
        expect(self.panels()).to_have_count(0)
        expect(self.empty()).to_have_text("The RPA platform has no system that accounts can be onboarded to yet.")
        expect(self.empty()).not_to_have_class(re.compile("text-danger"))
        expect(self.row("018")).to_contain_text("No system chosen yet")

    def test_a_system_with_a_parameter_the_page_cannot_show_cannot_be_ticked(self):
        self.systems.append(system("odd", "Odd one", params_supported=False))
        self.picked.add("odd")
        self.open()
        expect(self.pick("odd")).to_be_disabled()
        expect(self.pick("odd")).not_to_be_checked()
        self.toggle("odd").click()
        expect(self.system("odd").get_by_test_id("rpa-system-unsupported")).to_contain_text("asks for parameters this page cannot show yet")
        expect(self.system("odd").get_by_test_id("rpa-system-noparams")).to_have_count(0)

    def test_opening_one_panel_closes_the_other(self):
        self.open()
        self.toggle("oneday").click()
        self.assertEqual(self.open_systems(), ["oneday"])
        expect(self.system("iwz").get_by_test_id("rpa-system-body")).to_have_count(0)
        self.toggle("oneday").click()
        self.assertEqual(self.open_systems(), [])
        self.toggle("iwz").focus()
        self.page.keyboard.press("Enter")
        self.assertEqual(self.open_systems(), ["iwz"])

    def test_a_panel_holds_the_systems_parameters_and_nothing_else(self):
        self.open()
        body = self.system("iwz").get_by_test_id("rpa-system-body")
        expect(body.locator("h3")).to_have_text(["Parameters"])
        expect(body.get_by_test_id("rpa-system-noparams")).to_have_text("This system has no parameters to fill in.")
        fixed = body.get_by_test_id("rpa-system-fixed")
        for text in ["Fixed by the RPA platform, not changeable here:", "OAuth + Anthropic", "Outbound proxy", "Automatic", "General slow template", "default", "ClaudeGateway detects it"]:
            expect(fixed).to_contain_text(text)
        expect(body.locator("button, input, select, table")).to_have_count(0)
        expect(self.system("iwz").get_by_test_id("rpa-system-lacking")).to_have_count(0)
        # What the platform fixes is written by hand for ClaudeGateway; another system shows none.
        self.toggle("oneday").click()
        expect(self.system("oneday").get_by_test_id("rpa-system-fixed")).to_have_count(0)

    def test_a_system_is_chosen_with_its_checkbox_whatever_is_open(self):
        self.open()
        expect(self.pick("iwz")).to_be_checked()
        expect(self.pick("oneday")).not_to_be_checked()
        expect(self.pick("iwz")).to_have_accessible_name("Onboard to ClaudeGateway")
        self.assertLess(self.box(self.pick("iwz"))["x"], self.box(self.toggle("iwz"))["x"])
        counts = self.page.get_by_test_id("rpa-counts")
        expect(counts).to_have_text("Accounts in scope 4Systems to onboard to now 1ClaudeGateway onboarded 1")

        self.pick("oneday").check()
        self.assertEqual(self.open_systems(), ["iwz"])
        expect(counts).to_have_text("Accounts in scope 4Systems to onboard to now 2ClaudeGateway onboarded 11DayAPI onboarded 0")
        expect(self.row("018").locator("[data-system]")).to_have_count(2)

        self.pick("iwz").uncheck()
        self.assertEqual(self.open_systems(), ["iwz"])
        expect(self.row("019").locator("[data-system]")).to_have_count(1)
        expect(self.row("019").locator("[data-system=oneday]")).to_contain_text("Not onboarded yet")

        self.pick("oneday").uncheck()
        expect(counts).to_have_text("Accounts in scope 4Systems to onboard to now 0")
        expect(self.row("018")).to_contain_text("No system chosen yet")
        expect(self.page.get_by_test_id("rpa-rows").get_by_role("button", name="Onboard", disabled=False)).to_have_count(0)

    def test_what_is_ticked_is_kept_by_the_server_and_is_there_when_the_page_is_opened_again(self):
        self.open()
        # The page shows a tick at once; the server has it when its answer is back.
        with self.page.expect_response("**/rpa-onboarding/systems/oneday/picked"):
            self.pick("oneday").check()
        with self.page.expect_response("**/rpa-onboarding/systems/iwz/picked"):
            self.pick("iwz").uncheck()
        expect(self.pick("iwz")).not_to_be_checked()
        self.assertEqual(
            [(call[1], json.loads(call[2])) for call in self.requests if call[0] == "PUT"],
            [(f"{SYSTEMS}/oneday/picked", {"picked": True}), (f"{SYSTEMS}/iwz/picked", {"picked": False})],
        )
        self.assertEqual(self.picked, {"oneday"})
        self.open()
        expect(self.pick("oneday")).to_be_checked()
        expect(self.pick("iwz")).not_to_be_checked()

    def test_a_tick_that_could_not_be_saved_is_taken_back_and_said(self):
        self.open()
        self.saving_fails = True
        self.pick("oneday").click()
        expect(self.page.get_by_role("status").filter(has_text="The choice was not saved")).to_be_visible()
        expect(self.pick("oneday")).not_to_be_checked()
        expect(self.row("018").locator("[data-system]")).to_have_count(1)

    def test_two_parameters_share_the_row_between_them(self):
        long_name = "worker-07 | " + "a very long node name " * 12
        choices = [{"value": "worker-06", "label": "worker-06"}, {"value": "worker-07", "label": long_name.strip()}]
        groups = [
            {"value": "any", "label": "Any group", "node": "worker-06"},
            {"value": "other", "label": "Other group", "node": "worker-07"},
        ]
        self.systems = [system("oneday", "1DayAPI", params=[
            param("node", "Node", "select", required=True, options=choices),
            param("group", "Group", "select", options=groups),
        ])]
        self.page.set_viewport_size({"width": 1280, "height": 800})
        self.open()
        # The only system is the first one, and the first one's panel is open.
        body = self.system("oneday").get_by_test_id("rpa-system-body")
        expect(body.get_by_role("combobox")).to_have_count(2)
        node, group = self.box(body.get_by_label("Node")), self.box(body.get_by_label("Group"))
        whole = self.box(body)
        self.assertAlmostEqual(node["y"], group["y"], delta=1)
        # No empty third column to the right of the second field.
        self.assertGreater(group["x"] + group["width"], whole["x"] + whole["width"] - 24)
        self.assertAlmostEqual(node["width"], group["width"], delta=2)
        node_field, group_field = body.get_by_label("Node"), body.get_by_label("Group")
        expect_options(node_field, ["Choose…", "worker-06", long_name.strip()])
        choose_option(node_field, long_name.strip())
        expect(group_field).to_have_text("Other group")
        expect_options(group_field, ["Choose…", "Other group"])
        self.assertAlmostEqual(self.box(node_field)["width"], node["width"], delta=1)
        self.assertEqual(self.values["oneday"], {"node": "worker-07", "group": "other"})

    def test_a_systems_own_parameters_are_filled_in_and_kept(self):
        self.open()
        self.toggle("oneday").click()
        body = self.system("oneday").get_by_test_id("rpa-system-body")
        for role in ("combobox", "spinbutton", "textbox"):
            expect(body.get_by_role(role)).to_have_count(1)
        # The labels and the hint are the platform's own words.
        expect(body).to_contain_text("Leave empty for the platform default.")
        expect(self.system("oneday").get_by_test_id("rpa-system-lacking")).to_have_text("1 parameters not filled in")
        # A choice is saved as it is made.
        with self.page.expect_response("**/rpa-onboarding/systems/oneday/params"):
            choose_option(body.get_by_label("Exit node"), "worker-02")
        expect(self.system("oneday").get_by_test_id("rpa-system-lacking")).to_have_count(0)
        self.assertEqual(self.values, {"oneday": {"node": "worker-02"}})
        # A typed value is saved when its field is left, not on every key.
        body.get_by_label("Concurrency limit").fill("3")
        self.assertEqual(len(self.asked("PUT")), 1)
        with self.page.expect_response("**/rpa-onboarding/systems/oneday/params"):
            body.get_by_label("Notes").click()
        body.get_by_label("Notes").fill("first batch")
        with self.page.expect_response("**/rpa-onboarding/systems/oneday/params"):
            body.get_by_label("Notes").blur()
        self.assertEqual(self.values, {"oneday": {"node": "worker-02", "concurrency": "3", "note": "first batch"}})
        self.assertEqual(len(self.asked("PUT")), 3)

        self.toggle("iwz").click()
        expect(self.system("iwz").locator("[role=combobox], input:visible:not([type=checkbox])")).to_have_count(0)
        self.choose("英国住宅3")
        self.toggle("oneday").click()
        expect(body.get_by_label("Exit node")).to_have_text("worker-02")
        expect(body.get_by_label("Concurrency limit")).to_have_value("3")
        expect(body.get_by_label("Notes")).to_have_value("first batch")

    def test_what_is_filled_in_is_there_when_the_page_is_opened_again(self):
        self.values = {"oneday": {"node": "worker-01", "note": "kept"}}
        self.open()
        expect(self.system("oneday").get_by_test_id("rpa-system-lacking")).to_have_count(0)
        self.toggle("oneday").click()
        body = self.system("oneday").get_by_test_id("rpa-system-body")
        expect(body.get_by_label("Exit node")).to_have_text("worker-01")
        expect(body.get_by_label("Notes")).to_have_value("kept")

    def test_parameters_that_could_not_be_saved_are_said(self):
        self.open()
        self.toggle("oneday").click()
        self.saving_fails = True
        choose_option(self.system("oneday").get_by_label("Exit node"), "worker-01")
        expect(self.page.get_by_role("status").filter(has_text="The parameters were not saved")).to_be_visible()

    # --- the scope and its table ---------------------------------------------------

    def test_the_scope_field_and_menu_fill_the_card_content_width(self):
        self.open()
        scope = self.page.get_by_test_id("rpa-scope")
        expect(scope.get_by_role("combobox", name="Group", exact=True)).to_have_count(1)
        expect(self.page.locator("[data-testid^=rpa-system-] [role=combobox]")).to_have_count(0)
        select, table = self.box(self.page.get_by_test_id("rpa-group")), self.box(self.page.get_by_test_id("rpa-rows"))
        self.assertAlmostEqual(select["x"], table["x"], delta=1)
        self.assertAlmostEqual(select["width"], table["width"], delta=1)
        self.assertGreater(select["width"], 320)
        expect_options(self.group(), ["德国住宅9 · 4 accounts", "英国住宅3 · 2 accounts"])
        self.page.set_viewport_size({"width": 560, "height": 800})
        field = self.box(self.group())
        card = self.box(scope)
        self.assertAlmostEqual(field["x"] - card["x"], card["x"] + card["width"] - field["x"] - field["width"], delta=1)
        self.assertGreater(field["width"], card["width"] - 40)
        expect_options(self.group(), ["德国住宅9 · 4 accounts", "英国住宅3 · 2 accounts"])
        # The records button, then the auto-onboarding button on its right.
        expect(self.page.locator("#rpa-block-scope").locator("xpath=..")).to_have_text(
            "4Configuration scopeView onboarding recordsAuto onboarding"
        )

    def test_changing_the_scope_changes_the_table_and_every_systems_counts(self):
        self.open()
        self.choose("英国住宅3")
        expect(self.page.locator("[data-testid=rpa-rows] tbody tr")).to_have_count(2)
        expect(self.row("032")).to_be_visible()
        expect(self.page.locator("[data-testid=rpa-rows] tbody td:first-child")).to_have_text(["1", "2"])
        expect(self.system("iwz").get_by_test_id("rpa-system-counts")).to_have_text("Chosen scope: 1 to onboard · 1 onboarded")
        expect(self.system("oneday").get_by_test_id("rpa-system-counts")).to_have_text("Chosen scope: 2 to onboard · 0 onboarded")
        self.assertEqual(self.open_systems(), ["iwz"])

    def test_the_chosen_group_is_kept_by_the_server_and_is_there_when_the_page_is_opened_again(self):
        self.open()
        expect(self.group()).to_have_text("德国住宅9 · 4 accounts")
        self.choose("英国住宅3")
        self.assertEqual([(call[1], json.loads(call[2])) for call in self.requests if call[0] == "PUT"], [(SCOPE, {"group": "英国住宅3"})])
        self.assertEqual(self.scope, "英国住宅3")
        self.open()
        expect(self.group()).to_have_text("英国住宅3 · 2 accounts")
        expect(self.page.locator("[data-testid=rpa-rows] tbody tr")).to_have_count(2)
        expect(self.row("031")).to_be_visible()

    def test_while_a_groups_accounts_are_read_the_former_ones_are_not_shown_under_its_name(self):
        self.open()
        held = []
        self.page.route(f"**/api/v1{SCOPE}", lambda route: held.append(route) if route.request.method == "PUT" else route.fallback())
        choose_group(self.group(), "英国住宅3")
        expect(self.page.locator("[data-testid=rpa-rows] tbody tr")).to_have_text(["Loading…"])
        expect(self.group()).to_have_text("英国住宅3 · 2 accounts")
        self.page.unroute(f"**/api/v1{SCOPE}")
        self.scope = "英国住宅3"
        held[0].fulfill(json=self.scope_data())
        expect(self.page.locator("[data-testid=rpa-rows] tbody tr")).to_have_count(2)

    def test_a_group_that_could_not_be_chosen_is_said_and_the_former_one_stays(self):
        self.open()
        self.choosing_fails = True
        self.choose("英国住宅3")
        expect(self.page.get_by_role("status").filter(has_text="The group was not chosen")).to_be_visible()
        expect(self.group()).to_have_text("德国住宅9 · 4 accounts")
        expect(self.page.locator("[data-testid=rpa-rows] tbody tr")).to_have_count(4)

    def test_a_group_emptied_meanwhile_is_said_and_no_longer_offered(self):
        self.open()
        self.rows["英国住宅3"] = []
        self.choose("英国住宅3")
        expect(self.page.get_by_role("status").filter(has_text="The group was not chosen")).to_be_visible()
        expect_options(self.group(), ["德国住宅9 · 4 accounts"])
        expect(self.group()).to_have_text("德国住宅9 · 4 accounts")
        expect(self.row("018")).to_be_visible()

    def test_with_no_account_in_the_library_the_scope_says_so(self):
        self.rows = {}
        self.open()
        expect(self.group()).to_be_disabled()
        expect(self.group()).to_have_text("No accounts in the account library")
        expect(self.page.locator("[data-testid=rpa-rows] tbody tr")).to_have_text(["The account library has no accounts yet."])
        expect(self.system("iwz").get_by_test_id("rpa-system-counts")).to_have_text("Chosen scope: no accounts")

    def test_nothing_is_written_under_the_group(self):
        # The line that said only profiles in a group with an address are listed is gone: every account has both.
        self.open()
        expect(self.page.get_by_test_id("rpa-scope").get_by_text("Group", exact=True)).to_have_count(0)

    def test_accounts_changed_since_are_read_again_on_refresh(self):
        self.open()
        self.rows["德国住宅9"].insert(0, account("020", "nina.braun@example.test", "203.0.113.20"))
        self.rows["德国住宅9"][1]["onboarded"] = ["iwz", "oneday"]
        self.refresh()
        expect(self.page.locator("[data-testid=rpa-rows] tbody tr")).to_have_count(5)
        expect(self.group()).to_have_text("德国住宅9 · 5 accounts")
        expect(self.system("iwz").get_by_test_id("rpa-system-counts")).to_have_text("Chosen scope: 4 to onboard · 1 onboarded")

    def test_a_scope_that_cannot_be_read_is_said_and_can_be_retried(self):
        self.page.route(f"**/api/v1{SCOPE}", lambda route: route.abort())
        self.page.goto(f"{self.origin}/rpa-onboarding/")
        expect(self.page.get_by_role("heading", name="Cannot reach the API")).to_be_visible()
        self.page.unroute(f"**/api/v1{SCOPE}")
        self.page.get_by_role("button", name="Retry").click()
        expect(self.row("018")).to_be_visible()

    def test_the_table_numbers_rows_in_display_order_before_the_email(self):
        self.open()
        table = self.page.get_by_test_id("rpa-rows")
        expect(table.locator("thead th")).to_have_text(["No.", "Email", "Own exit", "Onboarding by system", "Actions"])
        expect(table.locator("tbody td:first-child")).to_have_text(["1", "2", "3", "4"])
        # An account is its address alone: no name stands over it.
        expect(self.row("019").locator("td").nth(1)).to_have_text("mia.keller@example.test")
        expect(self.row("019").get_by_test_id("rpa-exit")).to_have_text("203.0.113.19proxy assigned by the platform")
        expect(self.row("019").locator("[data-system=iwz]")).to_have_text("ClaudeGatewayAlready onboarded")
        expect(self.row("018").locator("[data-system=iwz]")).to_have_text("ClaudeGatewayNot onboarded yet")

    def test_a_proxy_that_failed_its_last_check_is_said_in_red_and_the_row_can_be_onboarded(self):
        self.open()
        down = self.row("016").get_by_test_id("rpa-exit").locator("[data-down]")
        # In place of where it came out; the other rows say nothing of the kind.
        expect(self.row("016").get_by_test_id("rpa-exit")).to_have_text("Proxy downproxy assigned by the platform")
        self.assertEqual(down.evaluate("item => getComputedStyle(item).color"), "rgb(242, 85, 90)")
        expect(self.page.locator("[data-testid=rpa-rows] [data-down]")).to_have_count(1)
        # Nothing is checked before onboarding: the button is as any other row's, and opens the browser.
        expect(self.onboard("016")).to_be_enabled()
        expect(self.onboard("016")).to_have_attribute("title", "Will onboard to: ClaudeGateway")
        with self.page.expect_response(lambda response: response.url.endswith("/open")):
            self.onboard("016").click()
        self.assertIn(("POST", f"{OPEN_ROW}/sample-016/open"), self.asked())
        expect(self.state_of("016")).to_have_text("Waiting for sign-in…", timeout=6000)

    def test_an_exit_never_learned_says_not_checked(self):
        self.rows["德国住宅9"][2]["exit_ip"] = None
        self.open()
        expect(self.row("017").get_by_test_id("rpa-exit")).to_have_text("Not checkedproxy assigned by the platform")

    def test_the_action_column_is_one_button_a_row_at_the_right_edge(self):
        self.open()
        table = self.box(self.page.get_by_test_id("rpa-rows"))
        heading = self.box(self.page.locator("[data-testid=rpa-rows] thead th").last.locator("span"))
        widths = set()
        for profile in ["019", "018", "017", "016"]:
            cell, button, line = self.row(profile).locator("td").last, self.box(self.onboard(profile)), self.box(self.row(profile))
            # Nothing under the button: why it is disabled is only its tooltip.
            expect(cell).to_have_text("Onboard")
            self.assertAlmostEqual(button["x"] + button["width"], table["x"] + table["width"], delta=1)
            self.assertAlmostEqual(button["y"] + button["height"] / 2, line["y"] + line["height"] / 2, delta=1)
            self.assertAlmostEqual(heading["x"] + heading["width"] / 2, button["x"] + button["width"] / 2, delta=1)
            widths.add(round(button["width"]))
        self.assertEqual(len(widths), 1)

    def test_a_row_can_be_onboarded_only_to_what_it_is_not_on_yet(self):
        self.open()
        expect(self.onboard("019")).to_be_disabled()
        expect(self.onboard("019")).to_have_attribute("title", "Already onboarded")
        expect(self.onboard("018")).to_be_enabled()
        expect(self.onboard("018")).to_have_attribute("title", "Will onboard to: ClaudeGateway")

        self.pick("oneday").check()
        # 1DayAPI still lacks its required parameter, and every row would go to it.
        for profile in ("019", "018", "017"):
            expect(self.onboard(profile)).to_be_disabled()
            expect(self.onboard(profile)).to_have_attribute("title", "Fill in the parameters of 1DayAPI first")
        expect(self.page.get_by_test_id("rpa-rows")).not_to_contain_text("Fill in the parameters")

        self.toggle("oneday").click()
        choose_option(self.system("oneday").get_by_label("Exit node"), "worker-01")
        expect(self.onboard("017")).to_have_attribute("title", "Will onboard to: ClaudeGateway, 1DayAPI")
        expect(self.onboard("019")).to_have_attribute("title", "Will onboard to: 1DayAPI")

    def test_a_failed_row_offers_retry_and_it_waits_for_new(self):
        self.rows["德国住宅9"][1]["last_results"] = {"iwz": "failed"}
        self.open()
        button = self.row("018").get_by_role("button")
        expect(button).to_have_text("Retry")
        with self.page.expect_response(lambda response: response.url.endswith("/retry")):
            button.click()
        self.assertIn(("POST", f"{OPEN_ROW}/sample-018/retry"), self.asked())
        expect(self.state_of("018")).to_have_text("Waiting for claude.ai/new to load…", timeout=6000)
        expect(button).to_be_disabled()
        # The page never loaded: the row says so, and the button is Retry again.
        self.progress = {"sample-018": {"iwz": at("failed", "rpa_page_not_ready")}}
        expect(self.state_of("018")).to_have_text("The page did not load claude.ai/new.", timeout=6000)
        expect(button).to_be_enabled()
        expect(button).to_have_text("Retry")

    def test_onboard_opens_the_rows_browser_and_its_button_waits_meanwhile(self):
        self.open()
        held = []
        self.page.route(f"**/api/v1{OPEN_ROW}/sample-018/open", lambda route: held.append(route))
        self.onboard("018").click()
        waiting = self.row("018").get_by_role("button")
        expect(waiting).to_have_text("Opening…")
        expect(waiting).to_be_disabled()
        expect(waiting).to_have_attribute("title", "Opening this account’s browser")
        # The button is as wide as before, and its words fit in it.
        self.assertAlmostEqual(self.box(waiting)["width"], self.box(self.onboard("017"))["width"], delta=1)
        self.assertTrue(waiting.evaluate("item => item.scrollWidth <= item.clientWidth"))
        # Only this row waits.
        expect(self.onboard("017")).to_be_enabled()
        self.page.unroute(f"**/api/v1{OPEN_ROW}/sample-018/open")
        held[0].fallback()

        expect(self.onboard("018")).to_be_enabled()
        expect(self.onboard("018")).to_have_attribute("title", "Will onboard to: ClaudeGateway")
        # Nothing is recorded or onboarded: the row now waits for its browser to be signed in.
        expect(self.row("018").locator("[data-system=iwz]")).to_have_text("ClaudeGatewayWaiting for sign-in…")
        expect(self.page.get_by_role("dialog")).to_have_count(0)
        expect(self.page.get_by_role("status").filter(has_text="Could not launch browser")).to_have_count(0)

    def test_two_rows_can_be_opened_at_once(self):
        self.open()
        held = []
        self.page.route(f"**/api/v1{OPEN_ROW}/*/open", lambda route: held.append(route))
        self.onboard("018").click()
        self.onboard("017").click()
        expect(self.page.locator("[data-testid=rpa-rows] button[data-opening]")).to_have_count(2)
        self.page.unroute(f"**/api/v1{OPEN_ROW}/*/open")
        for route in held:
            route.fallback()
        expect(self.page.locator("[data-testid=rpa-rows] button[data-opening]")).to_have_count(0)
        self.assertEqual(self.running, {"sample-018", "sample-017"})

    def test_a_browser_that_does_not_start_is_said_as_on_the_profiles_page(self):
        self.open()
        self.launch_problem = (500, "rpa_browser_failed", "The browser needs setup. Open Settings and click Install browser before launching a profile.")
        with self.page.expect_response(lambda response: response.url.endswith("/open")):
            self.onboard("018").click()
        toast = self.page.get_by_role("status").filter(has_text="Could not launch browser")
        expect(toast).to_contain_text("The browser needs setup.")
        expect(self.onboard("018")).to_be_enabled()
        # It can be pressed again once what stood in the way is gone.
        self.launch_problem = None
        with self.page.expect_response(lambda response: response.url.endswith("/open")):
            self.onboard("018").click()
        self.assertEqual(self.running, {"sample-018"})

    # --- how far a row has come ------------------------------------------------------

    def test_a_row_says_how_far_it_has_come_as_its_browser_is_signed_in(self):
        self.open()
        expect(self.state_of("018")).to_have_text("Not onboarded yet")
        with self.page.expect_response(lambda response: response.url.endswith("/open")):
            self.onboard("018").click()
        said = self.state_of("018")
        expect(said).to_have_text("Waiting for sign-in…")
        # The server goes on by itself; the page learns of it by asking.
        for state, text in [("applying", "Getting the authorize link…"), ("queued", "Queued…")]:
            self.progress["sample-018"]["iwz"] = at(state, order_no="IWZ-ACC-20261130-000001")
            expect(said).to_have_text(text, timeout=6000)
        self.progress["sample-018"]["iwz"] = at("opened", order_no="IWZ-ACC-20261130-000001")
        expect(said).to_have_text("Authorize link opened", timeout=6000)
        self.assertEqual(said.evaluate("item => getComputedStyle(item).color"), "rgb(63, 185, 80)")
        # Neither the order number nor anything of the link is on the page.
        self.assertNotIn("IWZ-ACC", self.page.locator("main").inner_text())
        # The other rows stand as they did, and this one can be pressed again.
        expect(self.state_of("017")).to_have_text("Not onboarded yet")
        expect(self.onboard("018")).to_be_enabled()
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=f"{SHOTS}/progress.png")

    def test_progress_is_no_longer_asked_for_once_nothing_is_on_its_way(self):
        self.open()
        with self.page.expect_response(lambda response: response.url.endswith("/open")):
            self.onboard("018").click()
        expect(self.state_of("018")).to_have_text("Waiting for sign-in…")
        # A link that is open is still on its way: its code is to be handed over.
        self.progress["sample-018"]["iwz"] = at("opened")
        expect(self.state_of("018")).to_have_text("Authorize link opened", timeout=6000)
        asked = len([call for call in self.asked() if call == ("GET", PROGRESS)])
        self.page.wait_for_timeout(2600)
        self.assertGreater(len([call for call in self.asked() if call == ("GET", PROGRESS)]), asked)
        # With a result, whichever it is, nothing follows by itself.
        self.progress["sample-018"]["iwz"] = at("unknown", message="创建超时，结果未知")
        expect(self.state_of("018")).to_have_text("Result unknown, to be verified", timeout=6000)
        asked = len([call for call in self.asked() if call == ("GET", PROGRESS)])
        self.page.wait_for_timeout(2600)
        self.assertEqual(len([call for call in self.asked() if call == ("GET", PROGRESS)]), asked)

    def test_a_row_goes_on_from_its_link_to_its_account_being_created(self):
        self.open()
        with self.page.expect_response(lambda response: response.url.endswith("/open")):
            self.onboard("018").click()
        said = self.state_of("018")
        for state, text in [("opened", "Authorize link opened"), ("awaiting_copy", "Waiting for Copy code…"), ("submitting", "Submitting the code…")]:
            self.progress["sample-018"]["iwz"] = at(state, order_no="IWZ-ACC-20261130-000001")
            expect(said).to_have_text(text, timeout=6000)
        # The account is created: the server has the row onboarded, and a record of it.
        self.progress["sample-018"]["iwz"] = at("onboarded", order_no="IWZ-ACC-20261130-000001")
        self.rows["德国住宅9"][1]["onboarded"] = ["iwz"]
        self.records.append({
            "id": 256, "at": "2026-11-30T09:00:00Z", "profile_id": "sample-018", "profile_name": "",
            "email": "jonas.weber@example.test", "system": "iwz", "system_name": "ClaudeGateway",
            "order_no": "IWZ-ACC-20261130-000001", "result": "done",
        })
        expect(said).to_have_text("Already onboarded", timeout=6000)
        self.assertEqual(said.evaluate("item => getComputedStyle(item).color"), "rgb(63, 185, 80)")
        # The scope is read again by itself: the counts move, and the row has nothing left to onboard.
        expect(self.system("iwz").get_by_test_id("rpa-system-counts")).to_have_text("Chosen scope: 2 to onboard · 2 onboarded", timeout=6000)
        expect(self.onboard("018")).to_be_disabled()
        expect(self.onboard("018")).to_have_attribute("title", "Already onboarded")
        # The record is in the drawer when it is opened.
        self.page.get_by_role("button", name="View onboarding records").click()
        first = self.page.get_by_role("dialog", name="Onboarding records").locator("tbody tr").first
        expect(first.get_by_test_id("rpa-record-account")).to_have_text("jonas.weber@example.test")
        expect(first.get_by_test_id("rpa-record-order")).to_have_text("IWZ-ACC-20261130-000001")
        expect(first).to_contain_text("Onboarded")

    def test_a_browser_closed_with_its_result_is_read_into_the_scope(self):
        self.open()
        with self.page.expect_response(lambda response: response.url.endswith("/open")):
            self.onboard("018").click()
        # A watched row first, as when the browser is open and waiting.
        self.progress["sample-018"] = {"iwz": at("waiting")}
        expect(self.state_of("018")).to_have_text("Waiting for sign-in…", timeout=6000)
        # The server closes the browser as soon as it has a result: the row leaves progress.
        self.progress = {}
        self.rows["德国住宅9"][1]["onboarded"] = ["iwz"]
        expect(self.state_of("018")).to_have_text("Already onboarded", timeout=6000)
        expect(self.onboard("018")).to_be_disabled()

    def test_an_account_that_was_not_created_says_what_the_system_said(self):
        self.progress = {"sample-018": {"iwz": at("failed", "rpa_create_failed", "该账号已存在")},
                         "sample-017": {"iwz": at("unknown", message="创建超时，结果未知")},
                         "sample-016": {"iwz": at("failed", "rpa_code_not_found")}}
        self.open()
        # The system's own reason, as it gave it, in red.
        expect(self.state_of("018")).to_have_text("该账号已存在")
        self.assertEqual(self.state_of("018").evaluate("item => getComputedStyle(item).color"), "rgb(242, 85, 90)")
        # To be verified in the system itself: a warning, and the row can be onboarded again.
        expect(self.state_of("017")).to_have_text("Result unknown, to be verified")
        self.assertEqual(self.state_of("017").evaluate("item => getComputedStyle(item).color"), "rgb(216, 161, 58)")
        expect(self.onboard("017")).to_be_enabled()
        expect(self.onboard("018")).to_be_enabled()
        expect(self.state_of("016")).to_have_text("The page shows no code for this link.")

    def test_a_system_that_failed_says_why_in_red(self):
        self.progress = {"sample-018": {"iwz": at("failed", "rpa_platform_refused", "SESSION_NOT_READY: 会话未启动")},
                         "sample-017": {"iwz": at("failed", "rpa_queue_timeout")},
                         "sample-016": {"iwz": at("failed", "something_new")}}
        self.open()
        # The platform's own words as it gave them; this app's words for its own codes.
        expect(self.state_of("018")).to_have_text("SESSION_NOT_READY: 会话未启动")
        expect(self.state_of("017")).to_have_text("Still queued after 10 minutes.")
        expect(self.state_of("016")).to_have_text("The authorize link was not opened.")
        self.assertEqual(self.state_of("018").evaluate("item => getComputedStyle(item).color"), "rgb(242, 85, 90)")
        # Pressing Onboard again is how it is gone through again.
        expect(self.onboard("018")).to_be_enabled()
        # A long reason wraps inside its column.
        self.progress["sample-018"]["iwz"] = at("failed", "rpa_platform_refused", "FLOW_STEP_FAILED: " + "生成授权链接失败，" * 12)
        self.refresh()
        expect(self.state_of("018")).to_contain_text("FLOW_STEP_FAILED")
        self.assertTrue(self.page.locator("main").evaluate("item => item.scrollWidth <= item.clientWidth"))

    def test_a_row_already_on_its_way_says_so_when_the_page_is_opened(self):
        self.progress = {"sample-017": {"iwz": at("queued")}}
        self.open()
        expect(self.state_of("017")).to_have_text("Queued…")
        self.progress["sample-017"]["iwz"] = at("opened")
        expect(self.state_of("017")).to_have_text("Authorize link opened", timeout=6000)

    def test_an_account_that_is_onboarded_says_that_whatever_its_progress(self):
        self.progress = {"sample-019": {"iwz": at("opened")}}
        self.open()
        expect(self.state_of("019")).to_have_text("Already onboarded")

    def test_each_chosen_system_has_its_own_line_of_progress(self):
        self.open()
        self.pick("oneday").check()
        self.toggle("oneday").click()
        choose_option(self.system("oneday").get_by_label("Exit node"), "worker-01")
        self.progress = {"sample-018": {"iwz": at("opened"), "oneday": at("fetching")}}
        self.refresh()
        expect(self.state_of("018", "iwz")).to_have_text("Authorize link opened")
        expect(self.state_of("018", "oneday")).to_have_text("Getting the authorize link…")

    # --- the Firefox button --------------------------------------------------------

    def test_the_firefox_button_is_at_the_right_of_the_automation_heading(self):
        self.open()
        expect(self.fx()).to_have_text("Firefox")
        heading, panel = self.box(self.page.locator("#rpa-block-automation")), self.box(self.automation_block())
        spot = self.box(self.fx())
        rightmost = self.box(self.page.get_by_test_id("rpa-auto-start"))
        self.assertAlmostEqual(spot["x"] + spot["width"], panel["x"] + panel["width"], delta=1)
        self.assertAlmostEqual(spot["y"] + spot["height"] / 2, heading["y"] + heading["height"] / 2, delta=6)
        self.assertLess(spot["y"] + spot["height"], panel["y"] + 1)
        # The same right edge as the rightmost control below it, the auto-onboarding button.
        self.assertAlmostEqual(spot["x"] + spot["width"], rightmost["x"] + rightmost["width"], delta=1)
        self.assertAlmostEqual(spot["height"], rightmost["height"], delta=1)
        # Nothing is written beside the heading but the button, and nothing under the button.
        expect(self.page.locator("#rpa-block-automation").locator("xpath=..")).to_have_text("1AutomationFirefox")
        expect(self.page.locator("#rpa-block-connection").locator("xpath=..")).to_have_text("2RPA platform connection")
        expect(self.fx()).to_have_attribute("title", "Open the built-in Firefox browser")
        expect(self.fx()).to_have_attribute("aria-pressed", "false")
        expect(self.page.get_by_test_id("rpa-firefox-dot")).to_have_count(0)
        self.assertNotIn("built-in", self.page.locator("main").inner_text())

    def test_the_firefox_button_opens_the_browser_and_then_closes_it(self):
        self.open()
        held = []
        self.page.route(f"**/api/v1{FIREFOX}/open", lambda route: held.append(route))
        self.fx().click()
        expect(self.fx()).to_have_text("Opening…")
        expect(self.fx()).to_be_disabled()
        expect(self.fx()).to_have_attribute("title", "Opening the built-in Firefox browser")
        self.page.unroute(f"**/api/v1{FIREFOX}/open")
        self.firefox = "open"
        held[0].fulfill(json={"state": "open"})

        expect(self.fx()).to_have_text("Close Firefox")
        expect(self.fx()).to_be_enabled()
        expect(self.fx()).to_have_attribute("aria-pressed", "true")
        expect(self.fx()).to_have_attribute("title", "The built-in Firefox browser is open; press to close it")
        dot = self.page.get_by_test_id("rpa-firefox-dot")
        self.assertEqual(dot.evaluate("item => getComputedStyle(item).backgroundColor"), "rgb(63, 185, 80)")
        # Still at the right edge, though wider now.
        spot, panel = self.box(self.fx()), self.box(self.block())
        self.assertAlmostEqual(spot["x"] + spot["width"], panel["x"] + panel["width"], delta=1)
        # The rest of the page works as before while it is open.
        expect(self.onboard("018")).to_be_enabled()
        expect(self.block().get_by_role("button", name="Refresh")).to_be_enabled()
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=f"{SHOTS}/firefox-open.png")

        self.page.route(f"**/api/v1{FIREFOX}/close", lambda route: held.append(route))
        self.fx().click()
        expect(self.fx()).to_have_text("Closing…")
        expect(self.fx()).to_be_disabled()
        self.page.unroute(f"**/api/v1{FIREFOX}/close")
        self.firefox = "closed"
        held[1].fulfill(json={"state": "closed"})
        expect(self.fx()).to_have_text("Firefox")
        expect(self.fx()).to_be_enabled()
        expect(self.page.get_by_test_id("rpa-firefox-dot")).to_have_count(0)
        # One request to open and one to close; both were held here, before the stand-in.
        self.assertEqual(
            [(route.request.method, route.request.url.split("/api/v1", 1)[1]) for route in held],
            [("POST", f"{FIREFOX}/open"), ("POST", f"{FIREFOX}/close")],
        )

    def test_a_browser_someone_else_opened_is_shown_open_and_can_be_closed(self):
        self.firefox = "open"
        self.open()
        expect(self.fx()).to_have_text("Close Firefox")
        self.press_fx("close")
        expect(self.fx()).to_have_text("Firefox")
        self.assertEqual(self.firefox, "closed")

    def test_a_window_closed_by_hand_puts_the_button_back(self):
        self.open()
        self.press_fx("open")
        expect(self.fx()).to_have_text("Close Firefox")
        # Its window is closed in the browser itself; the page learns of it by asking.
        self.firefox = "closed"
        expect(self.fx()).to_have_text("Firefox", timeout=8000)
        # Closed, it is no longer asked about.
        asked = len([call for call in self.asked() if call == ("GET", FIREFOX)])
        self.page.wait_for_timeout(3600)
        self.assertEqual(len([call for call in self.asked() if call == ("GET", FIREFOX)]), asked)

    def test_a_browser_that_is_not_installed_is_said_and_the_button_goes_back(self):
        self.open()
        self.firefox_problem = "rpa_firefox_not_installed"
        self.press_fx("open")
        toast = self.page.get_by_role("status").filter(has_text="Firefox did not open")
        expect(toast).to_contain_text("The built-in browser is not installed yet. Install it in Settings first.")
        expect(self.fx()).to_have_text("Firefox")
        expect(self.fx()).to_be_enabled()
        self.firefox_problem = "rpa_firefox_failed"
        self.press_fx("open")
        expect(self.page.get_by_role("status").filter(has_text="The built-in browser could not be started.")).to_be_visible()
        expect(self.fx()).to_have_text("Firefox")

    def test_a_browser_that_could_not_be_closed_is_said_and_stays_open(self):
        self.firefox = "open"
        self.open()
        expect(self.fx()).to_have_text("Close Firefox")
        self.firefox_problem = "rpa_firefox_not_closed"
        self.press_fx("close")
        toast = self.page.get_by_role("status").filter(has_text="Firefox was not closed")
        expect(toast).to_contain_text("The built-in browser could not be closed. Close its window by hand.")
        expect(self.fx()).to_have_text("Close Firefox")
        expect(self.fx()).to_be_enabled()

    def test_the_firefox_button_works_whatever_the_connection_is(self):
        self.saved = None
        self.open()
        self.press_fx("open")
        expect(self.fx()).to_have_text("Close Firefox")
        self.press_fx("close")
        self.saved = {"url": URL, "key": "rpa_unknown_key_0000"}
        self.open()
        expect(self.empty()).to_contain_text("Key invalid")
        self.press_fx("open")
        expect(self.fx()).to_have_text("Close Firefox")

    # --- the records ---------------------------------------------------------------

    def test_the_auto_button_is_at_the_right_of_the_scope_heading(self):
        self.open()
        records = self.page.get_by_role("button", name="View onboarding records")
        auto = self.page.get_by_test_id("rpa-auto-start")
        heading, panel = self.box(self.page.locator("#rpa-block-scope")), self.box(self.page.get_by_test_id("rpa-scope"))
        spot, before = self.box(auto), self.box(records)
        self.assertAlmostEqual(spot["x"] + spot["width"], panel["x"] + panel["width"], delta=1)
        self.assertAlmostEqual(spot["y"] + spot["height"] / 2, heading["y"] + heading["height"] / 2, delta=6)
        self.assertLess(spot["y"] + spot["height"], panel["y"] + 1)
        # Auto onboarding is to the right of the records button.
        self.assertGreater(spot["x"], before["x"] + before["width"] - 1)
        # The records themselves are not on the page.
        expect(self.page.locator("main table")).to_have_count(1)

    def test_the_records_open_in_a_drawer_on_the_right_and_close_three_ways(self):
        self.open()
        button = self.page.get_by_role("button", name="View onboarding records")
        button.click()
        drawer = self.page.get_by_role("dialog", name="Onboarding records")
        expect(drawer).to_be_focused()
        spot, size = self.box(drawer), self.page.viewport_size
        self.assertAlmostEqual(spot["x"] + spot["width"], size["width"], delta=1)
        self.assertAlmostEqual(spot["width"], 720, delta=1)
        self.assertAlmostEqual(spot["y"], 0, delta=1)
        self.assertAlmostEqual(spot["height"], size["height"], delta=1)
        expect(drawer.locator("thead th")).to_have_text(["Time", "Account", "System / order", "Result", "Reason"])
        expect(self.page.get_by_test_id("rpa-records-total")).to_have_text("255 in all, newest first. Every system and every scope is here.")
        first = drawer.locator("tbody tr").first
        # A record of an account is its address, with nothing over it.
        expect(first.get_by_test_id("rpa-record-account")).to_have_text("jonas.weber@example.test")
        # A record names its system as the platform calls it.
        expect(first).to_contain_text("ClaudeGateway")
        expect(first.get_by_test_id("rpa-record-order")).to_have_text("IWZ-ACC-20261129-000123")
        for result in ["Onboarded", "Creation failed", "Result unknown, to be verified"]:
            expect(drawer.locator("tbody")).to_contain_text(result)
        # The platform's own reason for a failure or an unknown result is kept.
        expect(drawer.get_by_test_id("rpa-record-reason").first).to_have_text("")
        expect(drawer.locator("tbody")).to_contain_text("该账号已存在")
        expect(drawer.locator("tbody")).to_contain_text("创建超时，结果未知")

        drawer.get_by_role("button", name="Close").click()
        expect(drawer).to_have_count(0)
        expect(button).to_be_focused()
        button.click()
        self.page.keyboard.press("Escape")
        expect(drawer).to_have_count(0)
        button.click()
        self.page.mouse.click(spot["x"] + 200, 300)
        expect(drawer).to_be_visible()
        self.page.mouse.click(120, 400)
        expect(drawer).to_have_count(0)

    def test_a_hundred_records_at_a_time_with_a_button_under_the_last_one(self):
        self.open()
        button = self.page.get_by_role("button", name="View onboarding records")
        button.click()
        drawer = self.page.get_by_role("dialog", name="Onboarding records")
        rows, area = drawer.locator("tbody tr"), self.page.get_by_test_id("rpa-records-scroll")
        expect(rows).to_have_count(100)
        more = drawer.get_by_role("button", name="Show 100 more (155 left)")
        self.assertGreater(self.box(more)["y"], self.box(area)["y"] + self.box(area)["height"])
        self.assertTrue(area.evaluate("item => item.scrollHeight > item.clientHeight"))

        area.evaluate("item => { item.scrollTop = item.scrollHeight }")
        expect(more).to_be_in_viewport()
        # The table's heading stays while the records scroll under it.
        self.assertAlmostEqual(self.box(drawer.locator("thead th").first)["y"], self.box(area)["y"], delta=1)
        hundredth, at = rows.nth(99).inner_text(), area.evaluate("item => item.scrollTop")
        more.click()
        expect(rows).to_have_count(200)
        self.assertEqual(rows.nth(99).inner_text(), hundredth)
        self.assertAlmostEqual(area.evaluate("item => item.scrollTop"), at, delta=2)
        area.evaluate("item => { item.scrollTop = item.scrollHeight }")
        drawer.get_by_role("button", name="Show 55 more (55 left)").click()
        expect(rows).to_have_count(255)
        expect(self.page.get_by_test_id("rpa-records-foot")).to_have_text("All 255 shown")
        expect(drawer.get_by_role("button", name="Show")).to_have_count(0)
        # Every record but the oldest has an order number, and no two share one.
        orders = drawer.get_by_test_id("rpa-record-order").all_inner_texts()
        self.assertEqual(len(set(orders)), 254)
        expect(rows.last.get_by_test_id("rpa-record-order")).to_have_count(0)
        expect(rows.last).to_contain_text("Creation failed")
        # Each page was asked for once, from where the one before ended.
        self.assertEqual(
            [call[1] for call in self.requests if call[1].startswith(RECORDS)],
            [f"{RECORDS}?limit=100", f"{RECORDS}?limit=100&before=156", f"{RECORDS}?limit=100&before=56"],
        )

        # Opened again, it starts from the newest hundred.
        self.page.keyboard.press("Escape")
        button.click()
        expect(rows).to_have_count(100)
        self.assertEqual(area.evaluate("item => item.scrollTop"), 0)

    def test_with_nothing_onboarded_yet_the_drawer_says_there_are_no_records(self):
        self.records = []
        self.open()
        self.page.get_by_role("button", name="View onboarding records").click()
        drawer = self.page.get_by_role("dialog", name="Onboarding records")
        expect(drawer.locator("tbody tr")).to_have_text(["No records yet."])
        expect(self.page.get_by_test_id("rpa-records-total")).to_have_text("Every system and every scope is here.")
        expect(self.page.get_by_test_id("rpa-records-foot")).to_have_count(0)

    def test_fewer_than_a_hundred_records_have_no_button_under_them(self):
        self.records = self.records[:7]
        self.open()
        self.page.get_by_role("button", name="View onboarding records").click()
        drawer = self.page.get_by_role("dialog", name="Onboarding records")
        expect(drawer.locator("tbody tr")).to_have_count(7)
        expect(self.page.get_by_test_id("rpa-records-total")).to_have_text("7 in all, newest first. Every system and every scope is here.")
        expect(self.page.get_by_test_id("rpa-records-foot")).to_have_count(0)

    def test_a_record_of_a_deleted_account_is_still_there(self):
        self.records.append({
            "id": 256, "at": "2026-11-30T09:00:00Z", "profile_id": "deleted-account", "profile_name": "",
            "email": "deleted@example.test", "system": "iwz", "system_name": "ClaudeGateway", "order_no": "IWZ-9", "result": "done",
        })
        self.open()
        self.page.get_by_role("button", name="View onboarding records").click()
        first = self.page.get_by_role("dialog", name="Onboarding records").locator("tbody tr").first
        expect(first.get_by_test_id("rpa-record-account")).to_have_text("deleted@example.test")

    def test_a_record_reads_as_things_were_called_when_it_happened(self):
        # From before the account library: neither the profile nor the system is there any more,
        # and the record still says what the profile was called, over its address.
        self.records.append({
            "id": 256, "at": "2026-11-30T09:00:00Z", "profile_id": "gone", "profile_name": "Former profile",
            "email": "former@example.test", "system": "crm", "system_name": "CRM pool", "order_no": "CRM-7", "result": "done",
        })
        self.open()
        self.page.get_by_role("button", name="View onboarding records").click()
        first = self.page.get_by_role("dialog", name="Onboarding records").locator("tbody tr").first
        expect(first.get_by_test_id("rpa-record-account")).to_have_text("Former profileformer@example.test")
        expect(first).to_contain_text("CRM pool")

    def test_one_onboarded_while_the_drawer_is_open_does_not_move_what_is_shown(self):
        self.open()
        self.page.get_by_role("button", name="View onboarding records").click()
        drawer = self.page.get_by_role("dialog", name="Onboarding records")
        rows = drawer.locator("tbody tr")
        expect(rows).to_have_count(100)
        self.records.append({**self.records[-1], "id": 256, "order_no": "IWZ-ACC-20261130-000001"})
        drawer.get_by_role("button", name="Show 100 more (155 left)").click()
        expect(rows).to_have_count(200)
        self.assertEqual(len(set(drawer.get_by_test_id("rpa-record-order").all_inner_texts())), 200)
        expect(drawer).not_to_contain_text("IWZ-ACC-20261130-000001")
        # The count is of when the drawer was opened; the new one is there on the next opening.
        expect(self.page.get_by_test_id("rpa-records-total")).to_contain_text("255 in all")
        self.page.keyboard.press("Escape")
        self.page.get_by_role("button", name="View onboarding records").click()
        expect(rows.first).to_contain_text("IWZ-ACC-20261130-000001")
        expect(self.page.get_by_test_id("rpa-records-total")).to_contain_text("256 in all")

    def test_records_that_cannot_be_read_are_said_and_can_be_read_again(self):
        self.open()
        self.records_fail = True
        self.page.get_by_role("button", name="View onboarding records").click()
        drawer = self.page.get_by_role("dialog", name="Onboarding records")
        expect(drawer.get_by_role("alert")).to_contain_text("The records could not be read.")
        expect(drawer).not_to_contain_text("No records yet.")
        self.records_fail = False
        drawer.get_by_role("button", name="Retry").click()
        expect(drawer.locator("tbody tr")).to_have_count(100)
        expect(drawer.get_by_role("alert")).to_have_count(0)

        # A later page that cannot be read leaves what is shown, and its button asks again.
        self.records_fail = True
        more = drawer.get_by_role("button", name="Show 100 more (155 left)")
        more.click()
        expect(self.page.get_by_test_id("rpa-records-foot").get_by_role("alert")).to_have_text("The records could not be read.")
        expect(drawer.locator("tbody tr")).to_have_count(100)
        self.records_fail = False
        more.click()
        expect(drawer.locator("tbody tr")).to_have_count(200)
        expect(drawer.get_by_role("alert")).to_have_count(0)

    # --- widths and languages ------------------------------------------------------

    def test_narrow_windows_have_no_sideways_scrolling(self):
        self.open()
        self.pick("oneday").check()
        # The rail beside the page is 196 wide at every width, so 375 leaves the page 179:
        # the narrowest the other pages are held to as well.
        for width in (768, 375):
            self.page.set_viewport_size({"width": width, "height": 800})
            main = self.page.locator("main")
            self.assertTrue(main.evaluate("item => item.scrollWidth <= item.clientWidth"), width)
            button = self.box(self.onboard("018"))
            table = self.box(self.page.get_by_test_id("rpa-rows"))
            self.assertAlmostEqual(button["x"] + button["width"], table["x"] + table["width"], delta=1)
            email = self.row("018").get_by_test_id("rpa-email")
            self.assertTrue(email.evaluate("cell => cell.clientWidth > 0 && cell.scrollWidth <= cell.clientWidth"), width)
            # The exit column gives way on a narrow window.
            self.assertEqual(self.row("018").get_by_test_id("rpa-exit").is_visible(), width >= 640)
            self.page.get_by_role("button", name="View onboarding records").click()
            drawer = self.box(self.page.get_by_role("dialog", name="Onboarding records"))
            self.assertGreaterEqual(drawer["x"], 0)
            self.assertLessEqual(drawer["x"] + drawer["width"], width + 1)
            self.assertTrue(self.page.get_by_test_id("rpa-records-scroll").evaluate("item => item.scrollWidth <= item.clientWidth"), width)
            self.page.keyboard.press("Escape")

    def test_the_page_in_chinese(self):
        self.context.add_init_script("try { localStorage.setItem('camoufox-pm.ui-language', 'zh-CN') } catch {}")
        # Tall enough for the whole page: the work area scrolls inside the window, not the window itself.
        self.page.set_viewport_size({"width": 1280, "height": 1240})
        self.open()
        expect(self.page.get_by_role("link", name="RPA 上号", exact=True)).to_be_visible()
        expect(self.page.locator("main h2")).to_have_text(["自动化", "RPA 平台连接", "接入系统", "配置范围"])
        expect(self.automation_block()).to_contain_text("总开关")
        expect(self.automation_block()).to_contain_text("拟人程度")
        expect(self.automation_block().get_by_role("button", name="保存密码")).to_be_visible()
        expect(self.system("iwz").get_by_test_id("rpa-system-state")).to_have_count(0)
        expect(self.system("iwz").get_by_test_id("rpa-system-counts")).to_have_text("所选范围：待上号 3 · 已上号 1")
        expect(self.page.locator("[data-testid=rpa-rows] thead th")).to_have_text(["序号", "邮箱", "原出口", "各系统的上号情况", "操作"])
        expect_options(self.group(), ["德国住宅9 · 4 个账号", "英国住宅3 · 2 个账号"])
        expect(self.page.get_by_test_id("rpa-counts")).to_contain_text("账号 4")
        expect(self.row("016").get_by_test_id("rpa-exit")).to_contain_text("代理不通")
        expect(self.row("019").get_by_test_id("rpa-exit")).to_contain_text("接入代理由平台分配")
        expect(self.row("018").get_by_role("button", name="上号")).to_have_attribute("title", "将上：ClaudeGateway")
        expect(self.fx()).to_have_text("Firefox")
        expect(self.fx()).to_have_attribute("title", "打开内置的 Firefox 浏览器")
        held = []
        self.page.route(f"**/api/v1{OPEN_ROW}/sample-018/open", lambda route: held.append(route))
        self.row("018").get_by_role("button", name="上号").click()
        waiting = self.row("018").get_by_role("button")
        expect(waiting).to_have_text("正在打开…")
        expect(waiting).to_have_attribute("title", "正在打开这个账号的浏览器")
        self.assertTrue(waiting.evaluate("item => item.scrollWidth <= item.clientWidth"))
        self.page.unroute(f"**/api/v1{OPEN_ROW}/sample-018/open")
        held[0].fallback()
        expect(self.row("018").get_by_role("button", name="上号")).to_be_enabled()
        expect(self.state_of("018")).to_have_text("等待登录…")
        self.progress["sample-018"]["iwz"] = at("opened")
        expect(self.state_of("018")).to_have_text("授权链接已打开", timeout=6000)
        for state, text in [("awaiting_copy", "等待复制授权码…"), ("submitting", "正在提交授权码…"), ("unknown", "结果未知，待核对")]:
            self.progress["sample-018"]["iwz"] = at(state)
            expect(self.state_of("018")).to_have_text(text, timeout=6000)
        self.progress = {"sample-017": {"iwz": at("failed", "rpa_queue_timeout")}}
        self.block().get_by_role("button", name="刷新").click()
        expect(self.state_of("017")).to_have_text("排队超过 10 分钟。")
        self.progress = {}
        self.block().get_by_role("button", name="刷新").click()
        expect(self.state_of("017")).to_have_text("未上号")
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=f"{SHOTS}/page.png", full_page=True)
        self.pick("oneday").check()
        self.toggle("oneday").click()
        expect(self.system("oneday").get_by_test_id("rpa-system-lacking")).to_have_text("参数未填 1 项")
        if SHOTS:
            self.page.screenshot(path=f"{SHOTS}/second-system.png", full_page=True)
        self.press_fx("open")
        expect(self.fx()).to_have_text("关闭 Firefox")
        expect(self.fx()).to_have_attribute("title", "内置的 Firefox 浏览器开着，点一下关闭")
        self.press_fx("close")
        expect(self.fx()).to_have_text("Firefox")
        self.page.get_by_role("button", name="查看操作记录").click()
        drawer = self.page.get_by_role("dialog", name="操作记录")
        expect(self.page.get_by_test_id("rpa-records-total")).to_have_text("共 255 条，新的在前。所有系统、所有范围的都在这里。")
        expect(drawer.get_by_role("button", name="再显示 100 条（还有 155 条）")).to_have_count(1)
        # The drawer does not let the page show through once it has faded in.
        self.page.wait_for_timeout(300)
        self.assertEqual(drawer.evaluate("item => getComputedStyle(item).backgroundColor"), "rgb(18, 19, 22)")
        self.assertEqual(self.page.get_by_test_id("rpa-records-backdrop").evaluate("item => getComputedStyle(item).opacity"), "1")
        if SHOTS:
            self.page.screenshot(path=f"{SHOTS}/records.png")


if __name__ == "__main__":
    suite = unittest.TestSuite(
        RpaOnboardingUI(name) for name in RpaOnboardingUI.__dict__ if name.startswith("test_")
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
