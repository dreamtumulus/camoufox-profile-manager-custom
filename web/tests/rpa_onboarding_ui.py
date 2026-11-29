"""RPA onboarding: the connection to the platform, and the rest of the page ahead of its function.

.venv/bin/python web/tests/rpa_onboarding_ui.py
Uses the same local server and isolated Chromium fixture as stage_one_ui.

The connection and the systems are real, so their routes are stood in for
here: a key the stand-in knows is accepted and anything else is refused as the
server would, and the systems are whatever the stand-in platform has. It
starts with two, so that what the page does with several can be seen: the one
the platform has today, which asks for nothing, and one that asks for
parameters. The profiles and the records are still sample data that the page
carries itself. What is checked is the page: its three blocks, the address and
key, choosing and opening systems, their parameters, the scope and its table,
and the records drawer.

Set RPA_ONBOARDING_SHOTS to a directory to have pictures of the page saved there.
"""

import copy
import json
import os
import re
import unittest
from pathlib import Path

from playwright.sync_api import expect
from stage_one_ui import DesktopUI

SHOTS = os.environ.get("RPA_ONBOARDING_SHOTS")
NOT_CONNECTED = "Not connected yet"
URL = "http://127.0.0.1:18000"
KEY = "rpa_1a2b3c4d_abcdefghijklmnopqrstuvwxyz0123456789ABWx9z"
SECOND = "rpa_9z8y7x6w_ZYXWVUTSRQPONMLKJIHGFEDCBA9876543210zyAb12"
MASKED, SECOND_MASKED = "rpa_1a2b3c4d…Wx9z", "rpa_9z8y7x6w…Ab12"
SYSTEMS = "/rpa-onboarding/systems"


def system(code, name, **values):
    """A system as the server reports it, without what this installation keeps for it."""
    return {"code": code, "name": name, "version": "v1", "open": True, "params": [],
            "params_supported": True, **values}


def param(key, label, kind="text", **values):
    return {"key": key, "label": label, "type": kind, "required": False, "options": None, "hint": None, **values}


GATEWAY = system("iwz", "ClaudeGateway")
ONEDAY = system("oneday", "1DayAPI", params=[
    param("node", "Exit node", "select", required=True, options=["worker-01", "worker-02"]),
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
            return super().route(route)
        self.requests.append((request.method, path, request.post_data))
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
        return self.system(code).locator("button[aria-expanded]")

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

    def asked(self, method=None):
        return [call[:2] for call in self.requests if method is None or call[0] == method]

    def change(self, key, url=None):
        """Open the form, type an address and a key, and save."""
        if self.page.get_by_test_id("rpa-url").count():
            self.block().get_by_role("button", name="Change").click()
        if url is not None:
            self.block().get_by_label("Platform address").fill(url)
        self.block().get_by_label("API key").fill(key)
        self.block().get_by_role("button", name="Save and verify").click()

    # --- the page as a whole -------------------------------------------------------

    def test_three_blocks_in_order_and_no_title(self):
        self.open()
        expect(self.page.locator("main h2")).to_have_text(["RPA platform connection", "Systems to onboard to", "Configuration scope"])
        tops = [self.box(self.page.locator("main h2").nth(index))["y"] for index in range(3)]
        self.assertEqual(tops, sorted(tops))
        # The title is there for a screen reader only, and nothing introduces the page.
        heading = self.page.locator("main h1")
        expect(heading).to_have_text("RPA onboarding")
        self.assertLessEqual(self.box(heading)["width"], 1)
        expect(self.page.locator("main header")).to_have_count(0)
        note = self.page.get_by_test_id("rpa-sample-note")
        expect(note).to_contain_text("The connection and the systems are the RPA platform’s own.")
        expect(note).to_contain_text("profiles and records below are still sample data")

    def test_nothing_of_the_old_way_of_working_is_on_the_page(self):
        self.open()
        text = self.page.locator("main").inner_text()
        for word in ["Run", "Stop", "authorize link", "Authorization code", "Finish authorizing", "Close browser", "Submit"]:
            self.assertNotIn(word, text)
        expect(self.page.locator("main textarea")).to_have_count(0)
        expect(self.page.get_by_role("dialog")).to_have_count(0)

    def test_onboarding_and_the_records_reach_no_route_yet(self):
        self.open()
        self.onboard("018").click()
        self.page.get_by_role("button", name="View onboarding records").click()
        self.page.get_by_test_id("rpa-group").select_option("uk3")
        # Opening the page read the connection and the systems, once each, and nothing since.
        self.assertEqual(self.asked(), [("GET", "/rpa-onboarding/connection"), ("GET", SYSTEMS)])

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
        below = self.page.get_by_role("link", name="Auto onboarding", exact=True)
        self.assertGreater(self.box(link)["y"], self.box(below)["y"])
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
        self.assertEqual(self.asked(), [("GET", "/rpa-onboarding/connection")], "nothing to read the systems with")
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
        self.refresh()
        # The key is checked, then the systems are read again.
        self.assertEqual(self.asked()[-2:], [("POST", "/rpa-onboarding/connection/refresh"), ("GET", SYSTEMS)])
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
        self.assertEqual(self.asked()[-1], ("POST", "/rpa-onboarding/connection/refresh"), "a refused key reads no systems")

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
        expect(self.page.locator("#rpa-block-systems").locator("xpath=..")).to_have_text("2Systems to onboard to")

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
        # Its tick is kept by the server, but it does not count while the platform has it closed.
        expect(self.pick("iwz")).not_to_be_checked()
        expect(self.page.get_by_test_id("rpa-counts")).to_have_text("Profiles in scope 4Systems to onboard to now 0")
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
        expect(counts).to_have_text("Profiles in scope 4Systems to onboard to now 1ClaudeGateway onboarded 1")

        self.pick("oneday").check()
        self.assertEqual(self.open_systems(), ["iwz"])
        expect(counts).to_have_text("Profiles in scope 4Systems to onboard to now 2ClaudeGateway onboarded 11DayAPI onboarded 0")
        expect(self.row("018").locator("[data-system]")).to_have_count(2)

        self.pick("iwz").uncheck()
        self.assertEqual(self.open_systems(), ["iwz"])
        expect(self.row("019").locator("[data-system]")).to_have_count(1)
        expect(self.row("019").locator("[data-system=oneday]")).to_contain_text("Not onboarded yet")

        self.pick("oneday").uncheck()
        expect(counts).to_have_text("Profiles in scope 4Systems to onboard to now 0")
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

    def test_a_systems_own_parameters_are_filled_in_and_kept(self):
        self.open()
        self.toggle("oneday").click()
        body = self.system("oneday").get_by_test_id("rpa-system-body")
        expect(body.locator("select, input")).to_have_count(3)
        # The labels and the hint are the platform's own words.
        expect(body).to_contain_text("Leave empty for the platform default.")
        expect(self.system("oneday").get_by_test_id("rpa-system-lacking")).to_have_text("1 parameters not filled in")
        # A choice is saved as it is made.
        with self.page.expect_response("**/rpa-onboarding/systems/oneday/params"):
            body.get_by_label("Exit node").select_option("worker-02")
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
        expect(self.system("iwz").locator("select, input:not([type=checkbox])")).to_have_count(0)
        self.page.get_by_test_id("rpa-group").select_option("uk3")
        self.toggle("oneday").click()
        expect(body.get_by_label("Exit node")).to_have_value("worker-02")
        expect(body.get_by_label("Concurrency limit")).to_have_value("3")
        expect(body.get_by_label("Notes")).to_have_value("first batch")

    def test_what_is_filled_in_is_there_when_the_page_is_opened_again(self):
        self.values = {"oneday": {"node": "worker-01", "note": "kept"}}
        self.open()
        expect(self.system("oneday").get_by_test_id("rpa-system-lacking")).to_have_count(0)
        self.toggle("oneday").click()
        body = self.system("oneday").get_by_test_id("rpa-system-body")
        expect(body.get_by_label("Exit node")).to_have_value("worker-01")
        expect(body.get_by_label("Notes")).to_have_value("kept")

    def test_parameters_that_could_not_be_saved_are_said(self):
        self.open()
        self.toggle("oneday").click()
        self.saving_fails = True
        self.system("oneday").get_by_label("Exit node").select_option("worker-01")
        expect(self.page.get_by_role("status").filter(has_text="The parameters were not saved")).to_be_visible()

    # --- the scope and its table ---------------------------------------------------

    def test_one_scope_for_every_system_as_wide_as_its_table(self):
        self.open()
        scope = self.page.get_by_test_id("rpa-scope")
        expect(scope.locator("select")).to_have_count(1)
        expect(self.page.locator("[data-testid^=rpa-system-] select")).to_have_count(0)
        select, table = self.box(self.page.get_by_test_id("rpa-group")), self.box(self.page.get_by_test_id("rpa-rows"))
        self.assertAlmostEqual(select["x"], table["x"], delta=1)
        self.assertAlmostEqual(select["width"], table["width"], delta=1)
        expect(self.page.get_by_test_id("rpa-group").locator("option")).to_have_text(["德国住宅9 · 4 profiles", "英国住宅3 · 2 profiles"])
        # Nothing is written beside the heading but the button that opens the records.
        expect(self.page.locator("#rpa-block-scope").locator("xpath=..")).to_have_text("3Configuration scopeView onboarding records")

    def test_changing_the_scope_changes_the_table_and_every_systems_counts(self):
        self.open()
        self.page.get_by_test_id("rpa-group").select_option("uk3")
        expect(self.page.locator("[data-testid=rpa-rows] tbody tr")).to_have_count(2)
        expect(self.row("032")).to_be_visible()
        expect(self.system("iwz").get_by_test_id("rpa-system-counts")).to_have_text("Chosen scope: 1 to onboard · 1 onboarded")
        expect(self.system("oneday").get_by_test_id("rpa-system-counts")).to_have_text("Chosen scope: 2 to onboard · 0 onboarded")
        self.assertEqual(self.open_systems(), ["iwz"])

    def test_the_table_has_four_columns_and_each_row_says_where_it_stands(self):
        self.open()
        expect(self.page.locator("[data-testid=rpa-rows] thead th")).to_have_text(["Profile / email", "Own exit", "Onboarding by system", "Actions"])
        expect(self.row("019").locator("td").first).to_have_text("德国住宅9-019mia.keller@example.test")
        expect(self.row("019").get_by_test_id("rpa-exit")).to_have_text("203.0.113.19proxy assigned by the platform")
        expect(self.row("016").get_by_test_id("rpa-exit")).to_have_text("Not checkedproxy assigned by the platform")
        expect(self.row("019").locator("[data-system=iwz]")).to_have_text("ClaudeGatewayAlready onboarded")
        expect(self.row("018").locator("[data-system=iwz]")).to_have_text("ClaudeGatewayNot onboarded yet")

    def test_the_action_column_is_one_button_a_row_at_the_right_edge(self):
        self.open()
        table = self.box(self.page.get_by_test_id("rpa-rows"))
        select = self.box(self.page.get_by_test_id("rpa-group"))
        heading = self.box(self.page.locator("[data-testid=rpa-rows] thead th").last.locator("span"))
        widths = set()
        for profile in ["019", "018", "017", "016"]:
            cell, button, line = self.row(profile).locator("td").last, self.box(self.onboard(profile)), self.box(self.row(profile))
            # Nothing under the button: why it is disabled is only its tooltip.
            expect(cell).to_have_text("Onboard")
            self.assertAlmostEqual(button["x"] + button["width"], table["x"] + table["width"], delta=1)
            self.assertAlmostEqual(button["x"] + button["width"], select["x"] + select["width"], delta=1)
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
        self.system("oneday").get_by_label("Exit node").select_option("worker-01")
        expect(self.onboard("017")).to_have_attribute("title", "Will onboard to: ClaudeGateway, 1DayAPI")
        expect(self.onboard("019")).to_have_attribute("title", "Will onboard to: 1DayAPI")

    def test_onboarding_is_not_connected_yet_and_changes_nothing(self):
        self.open()
        self.onboard("018").click()
        expect(self.page.get_by_role("status").filter(has_text=NOT_CONNECTED)).to_be_visible()
        expect(self.row("018").locator("[data-system=iwz]")).to_contain_text("Not onboarded yet")
        expect(self.page.get_by_role("dialog")).to_have_count(0)

    # --- the records ---------------------------------------------------------------

    def test_the_records_button_is_at_the_right_of_the_scope_heading(self):
        self.open()
        button = self.page.get_by_role("button", name="View onboarding records")
        heading, panel = self.box(self.page.locator("#rpa-block-scope")), self.box(self.page.get_by_test_id("rpa-scope"))
        spot = self.box(button)
        self.assertAlmostEqual(spot["x"] + spot["width"], panel["x"] + panel["width"], delta=1)
        self.assertAlmostEqual(spot["y"] + spot["height"] / 2, heading["y"] + heading["height"] / 2, delta=6)
        self.assertLess(spot["y"] + spot["height"], panel["y"] + 1)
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
        expect(drawer.locator("thead th")).to_have_text(["Time", "Profile", "System / order", "Result"])
        expect(self.page.get_by_test_id("rpa-records-total")).to_have_text("255 in all, newest first. Every system and every scope is here.")
        first = drawer.locator("tbody tr").first
        expect(first).to_contain_text("德国住宅9-018")
        # A record names its system as the platform calls it.
        expect(first).to_contain_text("ClaudeGateway")
        expect(first.get_by_test_id("rpa-record-order")).to_have_text("IWZ-ACC-20261129-000123")
        for result in ["Onboarded", "Creation failed", "Result unknown, to be verified"]:
            expect(drawer.locator("tbody")).to_contain_text(result)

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
        orders = drawer.get_by_test_id("rpa-record-order").all_inner_texts()
        self.assertEqual(len(set(orders)), 255)

        # Opened again, it starts from the newest hundred.
        self.page.keyboard.press("Escape")
        button.click()
        expect(rows).to_have_count(100)
        self.assertEqual(area.evaluate("item => item.scrollTop"), 0)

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
        expect(self.page.locator("main h2")).to_have_text(["RPA 平台连接", "接入系统", "配置范围"])
        expect(self.system("iwz").get_by_test_id("rpa-system-state")).to_have_count(0)
        expect(self.system("iwz").get_by_test_id("rpa-system-counts")).to_have_text("所选范围：待上号 3 · 已上号 1")
        expect(self.page.locator("[data-testid=rpa-rows] thead th")).to_have_text(["配置 / 邮箱", "原出口", "各系统的上号情况", "操作"])
        expect(self.row("019").get_by_test_id("rpa-exit")).to_contain_text("接入代理由平台分配")
        expect(self.row("018").get_by_role("button", name="上号")).to_have_attribute("title", "将上：ClaudeGateway")
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=f"{SHOTS}/page.png", full_page=True)
        self.pick("oneday").check()
        self.toggle("oneday").click()
        expect(self.system("oneday").get_by_test_id("rpa-system-lacking")).to_have_text("参数未填 1 项")
        if SHOTS:
            self.page.screenshot(path=f"{SHOTS}/second-system.png", full_page=True)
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
