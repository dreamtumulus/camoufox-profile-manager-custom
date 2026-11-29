"""RPA onboarding: the page, ahead of its function.

.venv/bin/python web/tests/rpa_onboarding_ui.py
Uses the same local server and isolated Chromium fixture as stage_one_ui.

The page shows sample data and reaches no route of its own yet, so nothing is
stood in for here beyond the session. What is checked is the page itself: its
three blocks, choosing and opening systems, their parameters, the scope and
its table, and the records drawer.

Set RPA_ONBOARDING_SHOTS to a directory to have pictures of the page saved there.
"""

import os
import unittest
from pathlib import Path

from playwright.sync_api import expect
from stage_one_ui import DesktopUI

SHOTS = os.environ.get("RPA_ONBOARDING_SHOTS")
NOT_CONNECTED = "Not connected yet"


class RpaOnboardingUI(DesktopUI):
    def setUp(self):
        super().setUp()
        self.role = "administrator"

    def route(self, route):
        path = route.request.url.split("/api/v1", 1)[1]
        if path == "/auth/session":
            return route.fulfill(json={
                "user_auth_enabled": self.role != "administrator", "authenticated": True,
                "username": None if self.role == "administrator" else "member", "role": self.role,
                "actor_kind": "anonymous_local" if self.role == "administrator" else "session",
                "can_manage_access": self.role == "administrator",
            })
        return super().route(route)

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

    def api_calls(self):
        return [call for call in self.calls if "rpa" in call[1]]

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
        expect(self.page.get_by_test_id("rpa-sample-note")).to_contain_text("Sample data")

    def test_nothing_of_the_old_way_of_working_is_on_the_page(self):
        self.open()
        text = self.page.locator("main").inner_text()
        for word in ["Run", "Stop", "authorize link", "Authorization code", "Finish authorizing", "Close browser", "Submit"]:
            self.assertNotIn(word, text)
        expect(self.page.locator("main textarea")).to_have_count(0)
        expect(self.page.get_by_role("dialog")).to_have_count(0)

    def test_the_page_calls_no_route_of_its_own(self):
        self.open()
        self.pick("oneday").check()
        self.onboard("018").click()
        self.page.get_by_role("button", name="View onboarding records").click()
        self.assertEqual(self.api_calls(), [])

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
        block = self.page.get_by_test_id("rpa-connection")
        expect(self.page.get_by_test_id("rpa-url")).to_have_text("http://127.0.0.1:18000")
        expect(self.page.get_by_test_id("rpa-key")).to_have_text("rpa_1a2b3c4d…Wx9z")
        self.assertEqual(block.inner_text().split("\n"), ["ADDRESS AND KEY", "http://127.0.0.1:18000", "rpa_1a2b3c4d…Wx9z", "Refresh", "Change"])
        expect(self.page.get_by_test_id("rpa-refused")).to_have_count(0)

    def test_a_typed_address_and_key_are_judged_before_anything_is_sent(self):
        self.open()
        block = self.page.get_by_test_id("rpa-connection")
        block.get_by_role("button", name="Change").click()
        address, key = block.get_by_label("Platform address"), block.get_by_label("API key")
        expect(address).to_have_value("http://127.0.0.1:18000")
        expect(key).to_have_value("")
        expect(key).to_have_attribute("type", "password")
        block.get_by_role("button", name="Show").click()
        expect(key).to_have_attribute("type", "text")
        save = block.get_by_role("button", name="Save and verify")

        save.click()
        expect(block.get_by_role("alert")).to_have_text("Enter the API key.")
        key.fill("abc")
        save.click()
        expect(block.get_by_role("alert")).to_have_text("An RPA platform key starts with rpa_.")
        key.fill("rpa_11112222_only-for-this-test")
        address.fill("http://rpa.example.test:18000")
        save.click()
        expect(block.get_by_role("alert")).to_have_text("An RPA platform that is not on this computer must use HTTPS.")
        address.fill("not an address")
        save.click()
        expect(block.get_by_role("alert")).to_have_text("The address should look like http://127.0.0.1:18000.")

    def test_saving_is_not_connected_yet_and_leaves_the_connection_as_it_was(self):
        self.open()
        block = self.page.get_by_test_id("rpa-connection")
        block.get_by_role("button", name="Change").click()
        block.get_by_label("API key").fill("rpa_11112222_only-for-this-test")
        block.get_by_label("API key").press("Enter")
        expect(block.get_by_role("alert")).to_have_text("Not connected yet: the address and key were not saved.")
        block.get_by_label("API key").press("Escape")
        expect(self.page.get_by_test_id("rpa-key")).to_have_text("rpa_1a2b3c4d…Wx9z")
        self.assertNotIn("only-for-this-test", self.page.content())

    def test_refresh_says_it_is_not_connected_yet(self):
        self.open()
        self.page.get_by_test_id("rpa-connection").get_by_role("button", name="Refresh").click()
        expect(self.page.get_by_role("status").filter(has_text=NOT_CONNECTED)).to_be_visible()

    # --- the systems ---------------------------------------------------------------

    def test_one_panel_a_system_and_only_the_first_is_open(self):
        self.open()
        expect(self.page.locator("[data-testid^=rpa-system-][data-open]")).to_have_count(2)
        self.assertEqual(self.open_systems(), ["iwz"])
        expect(self.toggle("iwz")).to_have_attribute("aria-expanded", "true")
        expect(self.toggle("oneday")).to_have_attribute("aria-expanded", "false")
        # A closed panel is its title row and nothing else.
        expect(self.system("oneday").get_by_test_id("rpa-system-body")).to_have_count(0)
        expect(self.toggle("oneday")).to_contain_text("1DayAPI")
        expect(self.system("oneday").get_by_test_id("rpa-system-state")).to_have_text("Open on the platform · queue 0")
        expect(self.system("oneday").get_by_test_id("rpa-system-counts")).to_have_text("Chosen scope: 3 to onboard · 1 onboarded")
        # Nothing is written beside the block's heading.
        expect(self.page.locator("#rpa-block-systems").locator("xpath=..")).to_have_text("2Systems to onboard to")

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
        expect(counts).to_have_text("Profiles in scope 4Systems to onboard to now 2ClaudeGateway onboarded 11DayAPI onboarded 1")
        expect(self.row("018").locator("[data-system]")).to_have_count(2)

        self.pick("iwz").uncheck()
        self.assertEqual(self.open_systems(), ["iwz"])
        expect(self.row("018").locator("[data-system]")).to_have_count(1)
        expect(self.row("018").locator("[data-system=oneday]")).to_contain_text("Already onboarded")

        self.pick("oneday").uncheck()
        expect(counts).to_have_text("Profiles in scope 4Systems to onboard to now 0")
        expect(self.row("018")).to_contain_text("No system chosen yet")
        expect(self.page.get_by_test_id("rpa-rows").get_by_role("button", name="Onboard", disabled=False)).to_have_count(0)

    def test_a_systems_own_parameters_are_filled_in_and_kept(self):
        self.open()
        self.toggle("oneday").click()
        body = self.system("oneday").get_by_test_id("rpa-system-body")
        expect(body.locator("select, input")).to_have_count(3)
        expect(self.system("oneday").get_by_test_id("rpa-system-lacking")).to_have_text("1 parameters not filled in")
        body.get_by_label("Exit node").select_option("worker-02")
        expect(self.system("oneday").get_by_test_id("rpa-system-lacking")).to_have_count(0)
        body.get_by_label("Concurrency limit").fill("3")
        body.get_by_label("Notes").fill("first batch")

        self.toggle("iwz").click()
        expect(self.system("iwz").locator("select, input:not([type=checkbox])")).to_have_count(0)
        self.page.get_by_test_id("rpa-group").select_option("uk3")
        self.toggle("oneday").click()
        expect(body.get_by_label("Exit node")).to_have_value("worker-02")
        expect(body.get_by_label("Concurrency limit")).to_have_value("3")
        expect(body.get_by_label("Notes")).to_have_value("first batch")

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
        # 1DayAPI still lacks its required parameter: only rows that go to it wait for it.
        expect(self.onboard("017")).to_be_disabled()
        expect(self.onboard("017")).to_have_attribute("title", "Fill in the parameters of 1DayAPI first")
        expect(self.onboard("018")).to_be_enabled()
        expect(self.onboard("018")).to_have_attribute("title", "Will onboard to: ClaudeGateway")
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
        expect(first).to_contain_text("1DayAPI")
        expect(first.get_by_test_id("rpa-record-order")).to_have_text("ODA-ACC-20261129-000007")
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
        expect(self.system("iwz").get_by_test_id("rpa-system-state")).to_have_text("平台已开启 · 排队 0")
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
