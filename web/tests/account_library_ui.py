"""The account library: the list folded by group, deleting, and the form that adds accounts.

.venv/bin/python web/tests/account_library_ui.py
Uses the same local server and isolated Chromium fixture as stage_one_ui.

The server is stood in for by `Library` below, which keeps accounts and
submissions the way the real one reports them. A proxy answers by its host:
one beginning `10.` never answers and is asked three rounds, one beginning
`172.` passes on its second round, any other passes at once; `library.down`
takes a host down. Each time the page asks how a submission stands, one more
round has gone by, or two more accounts have been added.

The rules themselves are the server's and are tested there
(tests/unit/test_account_library.py, tests/integration/test_api_account_library.py).
What is checked here is the page: what it sends, and how it shows what comes back.

Set ACCOUNT_LIBRARY_SHOTS to a directory to have pictures of the page saved there.
"""

import json
import os
import re
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from select_field import choose_group, choose_option, expect_options
from playwright.sync_api import expect
from stage_one_ui import DesktopUI

SHOTS = os.environ.get("ACCOUNT_LIBRARY_SHOTS")
US, JAPAN = "美国01", "日本01"
EMAILS = [
    "emma.w@example.test", "noah.k@example.test", "ava.lee@example.test", "mia.jones@example.test",
    "liam.c@example.test", "emma.w@example.test", "olivia.r@example", "sophia.t@example.test",
]
# The first passes, the second never answers, the third passes on its second round, the fourth cannot be read.
PROXIES = ["socks5://u81:pw81@192.0.2.31:1080", "http://u82:pw82@10.0.3.9:8000", "172.16.5.52:8000", "ftp://192.0.2.42:21"]
DEFAULTS = {"os": "windows", "source": "fpgen", "languages": "en-US, en", "timezone": "", "webrtc": "replace"}
JAPANESE = {"os": "macos", "source": "preset", "languages": "ja-JP, ja", "timezone": "", "webrtc": "none"}
TIMED_OUT = "The proxy did not answer in time."
PROXY = re.compile(r"(?:(https?|socks5)://)?(?:([^:@/]+):([^@/]+)@)?([0-9.]+:\d+)")


def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()


class Library:
    """The server, as far as the page can tell."""

    def __init__(self):
        first = "socks5://u1:pw1@192.0.2.8:1080"
        second = "http://u2:pw2@198.51.100.17:8000"
        tokyo = "socks5://u3:pw3@203.0.113.2:1080"
        self.accounts = []
        self.checks = {}
        self.down = set()
        # A request answered with an error instead: "POST /checks" → (status, code).
        self.refuse = {}
        # Emails no fingerprint can be made for.
        self.unmakeable = set()
        self.seed(JAPAN, "yui.tanaka@example.test", tokyo, 1, 88, 5, JAPANESE, "JP", preset_id="macos:91", busy=True)
        self.seed(JAPAN, "mia.jones@example.test", tokyo, 1, 88, 5, JAPANESE, "JP", preset_id="macos:102")
        self.seed(US, "mia.jones@example.test", first, 1, 162, 2, DEFAULTS, "US")
        self.seed(US, "leo.park@example.test", second, 2, 410, 2, DEFAULTS, "US")
        self.seed(US, "zoe.h@example.test", first, 1, 162, 2, DEFAULTS, "US", cores=4, memory_gb=None)

    def seed(self, group, email, full, order, latency, days, options, country, **extra):
        scheme, _user, _password, server = PROXY.fullmatch(full).groups()
        seq = len(self.accounts) + 1
        self.accounts.append({
            "id": f"account-{seq}", "seq": seq, "group": group, "email": email, "proxy": f"{scheme}://{server}",
            "proxy_order": order, "_full": full,
            "check": {"ok": True, "ip": server.split(":")[0], "country": country, "latency_ms": latency, "error": None, "checked_at": ago(days)},
            "options": options, "preset_id": None, "cores": 8, "memory_gb": 16, "browser_major": 158,
            "added_at": ago(days), "busy": False, **extra,
        })

    def of(self, group):
        return [account for account in self.accounts if account["group"] == group]

    def own(self, group):
        """The group's proxies in their order: (place, full address, an account that uses it)."""
        seen = {}
        for account in self.of(group):
            seen.setdefault(account["_full"], (account["proxy_order"], account["_full"], account))
        return sorted(seen.values(), key=lambda item: item[0])

    # --- a submission ------------------------------------------------------------

    def start(self, body):
        group = body["group"].strip()
        own = self.own(group)
        lines = [line.strip() for line in body["proxies"].splitlines() if line.strip()]
        proxies, first, start = [], {}, 0
        if lines:
            for n, raw in enumerate(lines, 1):
                read = PROXY.fullmatch(raw)
                display = re.sub(r"//([^:@/]+):[^@/]+@", r"//\1:••••@", raw)
                if not read:
                    proxies.append({"n": n, "display": display, "address": None, "problem": {"kind": "format", "line": None}, "state": "bad"})
                    continue
                scheme, user, password, server = read.groups()
                full = f"{scheme or 'http'}://{f'{user}:{password}@' if user else ''}{server}"
                proxy = {"n": n, "display": re.sub(r"//([^:@/]+):[^@/]+@", r"//\1:••••@", full), "address": f"{scheme or 'http'}://{server}", "problem": None, "state": "checking", "_full": full}
                if full in first:
                    proxy.update(problem={"kind": "repeated", "line": first[full]}, state="bad")
                first.setdefault(full, n)
                proxies.append(proxy)
        else:
            for n, (_order, full, account) in enumerate(own, 1):
                proxies.append({"n": n, "display": re.sub(r"//([^:@/]+):[^@/]+@", r"//\1:••••@", full), "address": account["proxy"], "problem": None, "state": "checking", "_full": full})
            last = self.of(group)[-1]["_full"]
            start = ([full for _order, full, _account in own].index(last) + 1) % len(own)
        for proxy in proxies:
            proxy.update(round=1, check=None)
        check = {
            "id": f"check-{len(self.checks) + 1}", "group": group, "stage": "checking", "pasted": bool(lines), "rounds": 3,
            "fresh_after": None, "proxies": proxies, "_lines": [line.strip() for line in body["emails"].splitlines() if line.strip()],
            "_start": start, "_options": body["options"], "_emails": None,
        }
        self.checks[check["id"]] = check
        return check

    def later(self, check):
        """One more round has gone by, or two more accounts have been added."""
        if check["stage"] == "checking":
            for proxy in check["proxies"]:
                if proxy["state"] != "checking":
                    continue
                host = proxy["address"].split("//")[1].split(":")[0]
                dead = host.startswith("10.") or host in self.down
                slow = host.startswith("172.") and proxy["round"] == 1
                if (dead or slow) and proxy["round"] < 3:
                    proxy["round"] += 1
                    continue
                known = next((account for account in self.of(check["group"]) if account["_full"] == proxy["_full"]), None)
                if dead:
                    proxy.update(state="bad", check={"ok": False, "ip": None, "country": None, "latency_ms": None, "error": TIMED_OUT})
                else:
                    seen = known["check"] if known else {"ip": host, "country": "US", "latency_ms": 120}
                    proxy.update(state="ok", check={"ok": True, "ip": seen["ip"], "country": seen["country"], "latency_ms": seen["latency_ms"], "error": None})
                # What a check finds is the proxy's: the accounts that use it say it at once.
                for account in self.of(check["group"]):
                    if account["_full"] == proxy["_full"]:
                        account["check"] = {**account["check"], "ok": not dead, "error": TIMED_OUT if dead else None}
            if all(proxy["state"] != "checking" for proxy in check["proxies"]):
                check["stage"] = "checked"
        elif check["stage"] == "adding":
            waiting = [email for email in check["_emails"] if email["state"] == "adding"]
            for email in waiting[:2]:
                if email["email"] in self.unmakeable:
                    email.update(problem={"kind": "fingerprint", "line": None}, proxy=None, state="waiting")
                else:
                    self.add_one(check, email)
            if len(waiting) <= 2:
                check["stage"] = "done"

    def emails(self, check):
        if check["_emails"] is not None:
            return check["_emails"]
        held = {account["email"].lower() for account in self.of(check["group"])}
        passed = [proxy["n"] for proxy in check["proxies"][check["_start"]:] + check["proxies"][:check["_start"]] if proxy["state"] == "ok"]
        first, emails, turn = {}, [], 0
        for n, email in enumerate(check["_lines"], 1):
            problem = None
            if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
                problem = {"kind": "invalid", "line": None}
            elif email.lower() in held:
                problem = {"kind": "in_group", "line": None}
            elif email.lower() in first:
                problem = {"kind": "repeated", "line": first[email.lower()]}
            elif check["stage"] != "checking" and not passed:
                problem = {"kind": "no_proxy", "line": None}
            given = None
            if problem is None:
                first[email.lower()] = n
                if check["stage"] != "checking":
                    given = passed[turn % len(passed)]
                    turn += 1
            emails.append({"n": n, "email": email, "problem": problem, "proxy": given, "state": "waiting"})
        return emails

    def add(self, check):
        check["_emails"] = self.emails(check)
        for email in check["_emails"]:
            if email["problem"] is None:
                email["state"] = "adding"
        check["fresh_after"] = max((account["seq"] for account in self.accounts), default=0)
        check["stage"] = "adding"

    def add_one(self, check, email):
        proxy = next(proxy for proxy in check["proxies"] if proxy["n"] == email["proxy"])
        places = {full: order for order, full, _account in self.own(check["group"])}
        order = places.get(proxy["_full"], max(places.values(), default=0) + 1)
        seq = max((account["seq"] for account in self.accounts), default=0) + 1
        self.accounts.append({
            "id": f"account-{seq}", "seq": seq, "group": check["group"], "email": email["email"], "proxy": proxy["address"],
            "proxy_order": order, "_full": proxy["_full"], "check": {**proxy["check"], "checked_at": ago(0)},
            "options": check["_options"], "preset_id": None, "cores": 4, "memory_gb": 8, "browser_major": 158,
            "added_at": ago(0), "busy": False,
        })
        email["state"] = "added"

    def shown(self, check):
        given = {}
        emails = self.emails(check)
        for email in emails:
            if email["proxy"] is not None and email["problem"] is None:
                given[email["proxy"]] = given.get(email["proxy"], 0) + 1
        return {
            **{key: value for key, value in check.items() if not key.startswith("_")},
            "proxies": [{**{key: value for key, value in proxy.items() if not key.startswith("_")}, "given": given.get(proxy["n"], 0)} for proxy in check["proxies"]],
            "emails": emails,
        }

    # --- answering -----------------------------------------------------------------

    def answer(self, method, path, body):
        """(status, json) for one request under /account-library."""
        refused = self.refuse.pop(f"{method} {path}", None)
        if refused:
            status, code = refused
            return status, {"error": {"code": code, "message": code, "details": None}, "detail": code}
        missing = (404, {"error": {"code": "account_check_not_found", "message": "gone", "details": None}, "detail": "gone"})
        if (method, path) == ("GET", ""):
            return 200, {"accounts": [{key: value for key, value in account.items() if not key.startswith("_")} for account in self.accounts]}
        if (method, path) == ("POST", "/checks"):
            return 200, self.shown(self.start(body))
        if (method, path) == ("POST", "/delete"):
            free = [account["id"] for account in self.accounts if account["id"] in body["ids"] and not account["busy"]]
            self.accounts = [account for account in self.accounts if account["id"] not in free]
            return 200, {"deleted": free, "skipped": [{"id": item, "reason": "busy"} for item in body["ids"] if item not in free]}
        check = self.checks.get(path.split("/")[2]) if path.startswith("/checks/") else None
        if check is None:
            return (204, None) if method == "DELETE" else missing
        if method == "DELETE":
            del self.checks[check["id"]]
            return 204, None
        if method == "POST" and path.endswith("/add"):
            self.add(check)
        elif method == "GET":
            self.later(check)
        return 200, self.shown(check)


class AccountLibraryUI(DesktopUI):
    def setUp(self):
        super().setUp()
        self.role = "administrator"
        # False for an instance with user accounts whose visitor has not signed in yet.
        self.signed_in = True
        self.library = Library()

    def session(self):
        if not self.signed_in:
            return {"user_auth_enabled": True, "authenticated": False, "username": None}
        return {
            "user_auth_enabled": self.role != "administrator", "authenticated": True,
            "username": None if self.role == "administrator" else "member", "role": self.role,
            "actor_kind": "anonymous_local" if self.role == "administrator" else "session",
            "can_manage_access": self.role == "administrator",
        }

    def route(self, route):
        request = route.request
        path = request.url.split("/api/v1", 1)[1]
        if path == "/auth/session":
            return route.fulfill(json=self.session())
        if path == "/auth/login":
            self.signed_in = True
            return route.fulfill(json={**self.session(), "user_auth_enabled": True, "username": "member"})
        if path.startswith("/account-library"):
            body = json.loads(request.post_data) if request.post_data else None
            self.calls.append((request.method, path, body))
            status, answer = self.library.answer(request.method, path.removeprefix("/account-library"), body)
            if answer is None:
                return route.fulfill(status=status)
            return route.fulfill(status=status, json=answer)
        return super().route(route)

    def asked(self, method, path=None):
        """The requests about accounts the page made with this method (and this path)."""
        return [(called, body) for verb, called, body in self.calls if verb == method and called.startswith("/account-library") and path in (None, called)]

    # --- helpers -------------------------------------------------------------------

    def open(self):
        self.page.goto(f"{self.origin}/account-library/")
        expect(self.page.get_by_test_id("accounts-table")).to_be_visible()

    def shot(self, name):
        if SHOTS:
            Path(SHOTS).mkdir(parents=True, exist_ok=True)
            self.page.screenshot(path=str(Path(SHOTS) / f"{name}.png"), full_page=True)

    def rows(self):
        return self.page.locator("[data-testid=accounts-rows] tr[data-row]")

    def row(self, email):
        return self.rows().filter(has_text=email)

    def group(self, name):
        return self.page.locator(f"[data-testid=accounts-rows] tr[data-group='{name}']")

    def start_adding(self):
        self.page.get_by_test_id("accounts-add").click()
        expect(self.page.get_by_test_id("accounts-add-form")).to_be_visible()

    def fill(self, group=None, emails=None, proxies=None):
        if group is not None:
            self.page.get_by_label("Group", exact=True).fill(group)
        if emails is not None:
            self.page.get_by_label("Email", exact=True).fill("\n".join(emails))
        if proxies is not None:
            self.page.get_by_label("Proxy", exact=True).fill("\n".join(proxies))

    def check(self):
        self.page.get_by_test_id("accounts-check").click()

    def checked(self):
        """Wait until every proxy has its result."""
        # The preview first: before the server has answered there is no row at all, checking or not.
        expect(self.page.get_by_test_id("accounts-preview")).to_be_visible()
        expect(self.page.locator("[data-testid=accounts-preview-proxies] tr[data-state=checking]")).to_have_count(0)

    def proxy(self, number):
        return self.page.locator(f"[data-testid=accounts-preview-proxies] tr[data-proxy='{number}']")

    def email(self, number):
        return self.page.locator(f"[data-testid=accounts-preview-emails] tr[data-email='{number}']")

    def given(self, *numbers):
        """Which proxy each of these emails got, as the preview names it."""
        return [self.email(number).get_by_test_id("email-proxy").inner_text().split()[0] for number in numbers]

    def add(self):
        self.page.get_by_test_id("accounts-confirm").click()
        expect(self.page.get_by_test_id("accounts-done")).to_be_enabled()
        self.page.get_by_test_id("accounts-done").click()
        expect(self.page.get_by_test_id("accounts-table")).to_be_visible()

    def options(self):
        return [
            self.page.locator("#al-os").inner_text(),
            self.page.locator("#al-source").inner_text(),
            self.page.locator("#al-languages").input_value(),
            self.page.locator("#al-webrtc").inner_text(),
        ]

    # --- the menu ------------------------------------------------------------------

    def menu(self):
        return self.page.locator("aside nav a").all_inner_texts()

    def test_the_menu_is_the_account_library_and_rpa_onboarding(self):
        self.open()
        self.assertEqual(self.menu(), ["Account library", "RPA onboarding"])
        link = self.page.get_by_role("link", name="Account library", exact=True)
        expect(link).to_have_attribute("aria-current", "page")
        # Profiles, the proxy library and groups are out of the menu and still
        # at their addresses; so are Templates, which stage_two_ui.py opens, and
        # Settings, which stage_one_ui.py opens. The
        # stand-in server those pages are tested with keeps its proxies where
        # this one keeps its accounts.
        self.library = []
        for address, heading in (("/", "Profiles"), ("/proxies/", "Proxy library"), ("/groups/", "Groups")):
            self.page.goto(f"{self.origin}{address}")
            expect(self.page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
            self.assertEqual(self.menu(), ["Account library", "RPA onboarding"])
            expect(self.page.locator("aside nav a[aria-current]")).to_have_count(0)

    def test_an_operator_has_the_page_as_an_administrator_does_and_a_viewer_does_not(self):
        self.role = "operator"
        self.open()
        self.assertEqual(self.menu(), ["Account library", "RPA onboarding"])
        expect(self.page.get_by_test_id("accounts-add")).to_be_enabled()
        self.page.get_by_role("button", name="Expand all").click()
        expect(self.rows()).to_have_count(5)
        self.row("leo.park").get_by_role("button", name="Delete").click()
        self.page.get_by_role("dialog").get_by_role("button", name="Delete").click()
        expect(self.rows()).to_have_count(4)

        self.role = "viewer"
        self.page.goto(f"{self.origin}/account-library/")
        expect(self.page.get_by_role("alert").filter(has_text="Access denied")).to_be_visible()
        self.assertEqual(self.menu(), [])

    def sign_in(self, address):
        self.signed_in = False
        self.page.goto(f"{self.origin}{address}")
        self.page.get_by_label("Username", exact=True).fill("member")
        self.page.get_by_label("Password", exact=True).fill("a-password")
        self.page.get_by_role("button", name="Sign in", exact=True).click()

    def test_a_sign_in_on_the_bare_address_leads_to_the_account_library(self):
        for role in ("administrator", "operator"):
            self.role = role
            self.sign_in("/")
            expect(self.page.get_by_test_id("accounts-table")).to_be_visible()
            self.assertTrue(self.page.url.endswith("/account-library/"), self.page.url)
        # Profiles is still at the bare address for whoever is signed in already.
        self.page.goto(f"{self.origin}/")
        expect(self.page.get_by_role("heading", name="Profiles", exact=True)).to_be_visible()

    def test_a_sign_in_on_a_page_that_was_asked_for_stays_there(self):
        self.sign_in("/groups/")
        expect(self.page.get_by_role("heading", name="Groups", exact=True)).to_be_visible()
        self.assertTrue(self.page.url.endswith("/groups/"), self.page.url)
        # A page that is not this account's is no place to leave it.
        self.role = "operator"
        self.sign_in("/settings/")
        expect(self.page.get_by_test_id("accounts-table")).to_be_visible()
        self.assertTrue(self.page.url.endswith("/account-library/"), self.page.url)

    # --- the list ------------------------------------------------------------------

    def test_filter_menu_fits_its_field_and_supports_keyboard_selection(self):
        self.open()
        trigger = self.page.get_by_role("combobox", name="Filter by group", exact=True)
        expect(self.page.get_by_text("Filter by group", exact=True)).to_have_count(0)
        self.assertAlmostEqual(trigger.bounding_box()["width"], 320, delta=1)
        trigger.press("Enter")
        self.page.keyboard.press("ArrowDown")
        self.page.keyboard.press("Enter")
        expect(trigger).to_have_text(f"{US} · 3")
        expect(self.rows()).to_have_count(3)
        self.page.set_viewport_size({"width": 375, "height": 800})
        self.assertLess(trigger.bounding_box()["width"], 320)
        expect_options(trigger, ["All groups · 5", f"{US} · 3", f"{JAPAN} · 2"])
        expect(trigger).to_have_text(f"{US} · 3")

    def test_the_list_is_folded_by_group_and_has_no_run(self):
        self.open()
        expect(self.page.locator("[data-testid=accounts-table] thead th")).to_have_text(["", "Email", "Proxy", "Fingerprint", "Time added", ""])
        expect(self.page.locator("[data-testid=accounts-rows] tr[data-group]")).to_have_count(2)
        expect(self.rows()).to_have_count(0)
        expect(self.group(US).get_by_test_id("group-count")).to_have_text("3 accounts")
        expect(self.group(US)).to_contain_text("Last added 2d ago")
        expect_options(self.page.get_by_test_id("accounts-filter"), ["All groups · 5", f"{US} · 3", f"{JAPAN} · 2"])
        expect(self.page.locator("main").get_by_role("button", name="Run")).to_have_count(0)
        self.shot("1-list")

        self.group(US).click()
        expect(self.rows()).to_have_count(3)
        expect(self.group(US).locator("button[aria-expanded]")).to_have_attribute("aria-expanded", "true")
        expect(self.row("leo.park").get_by_test_id("account-proxy")).to_have_text("http://198.51.100.17:8000")
        expect(self.row("leo.park").get_by_test_id("account-check")).to_have_text("198.51.100.17 · US · 410 ms")
        expect(self.row("leo.park").get_by_test_id("account-fingerprint")).to_have_attribute("title", "8 cores · 16 GB · Firefox 158")
        # A generated fingerprint may not say its memory.
        expect(self.row("zoe.h").get_by_test_id("account-fingerprint")).to_have_attribute("title", "4 cores · Firefox 158")
        # The whole line toggles, not only the name.
        self.group(US).get_by_text("Last added").click()
        expect(self.rows()).to_have_count(0)

        self.page.get_by_role("button", name="Expand all").click()
        expect(self.rows()).to_have_count(5)
        expect(self.row("yui.tanaka").get_by_test_id("account-fingerprint")).to_contain_text("Real device preset · 91")
        self.shot("2-expanded")
        self.page.get_by_role("button", name="Collapse all").click()
        expect(self.rows()).to_have_count(0)

        # A group that is alone on screen is open by itself, and folds when it is pressed.
        choose_group(self.page.get_by_test_id("accounts-filter"), US)
        expect(self.rows()).to_have_count(3)
        expect(self.page.get_by_role("button", name="Expand all")).to_have_count(0)
        expect(self.group(US).locator("button[aria-expanded]")).to_have_attribute("aria-expanded", "true")
        self.assertEqual(self.group(US).evaluate("row => getComputedStyle(row).cursor"), "pointer")
        self.group(US).click()
        expect(self.rows()).to_have_count(0)
        expect(self.group(US).locator("button[aria-expanded]")).to_have_attribute("aria-expanded", "false")
        expect(self.group(US).get_by_test_id("group-count")).to_have_text("3 accounts")
        # The whole line opens it again, and the button on it folds it for the keyboard.
        self.group(US).get_by_text("Last added").click()
        expect(self.rows()).to_have_count(3)
        self.group(US).locator("button[aria-expanded]").press("Enter")
        expect(self.rows()).to_have_count(0)
        # Its checkbox selects its accounts without opening it.
        self.group(US).get_by_role("checkbox").check()
        expect(self.rows()).to_have_count(0)
        expect(self.page.get_by_test_id("accounts-delete-selected")).to_have_text("Delete 3")
        # Filtered to again, it is open again; back among the others it is closed like them.
        choose_group(self.page.get_by_test_id("accounts-filter"), JAPAN)
        expect(self.rows()).to_have_count(2)
        choose_group(self.page.get_by_test_id("accounts-filter"), US)
        expect(self.rows()).to_have_count(3)
        self.group(US).click()
        choose_group(self.page.get_by_test_id("accounts-filter"), "All groups")
        expect(self.rows()).to_have_count(0)
        choose_group(self.page.get_by_test_id("accounts-filter"), US)
        expect(self.rows()).to_have_count(3)

    def test_the_list_says_so_when_it_cannot_be_read_and_can_be_asked_for_again(self):
        self.library.refuse["GET "] = (500, "internal_error")
        self.page.goto(f"{self.origin}/account-library/")
        waiting = self.page.get_by_test_id("accounts-loading")
        expect(waiting.get_by_role("alert")).to_contain_text("Could not load accounts")
        expect(self.page.get_by_test_id("accounts-table")).to_have_count(0)
        waiting.get_by_role("button", name="Retry").click()
        expect(self.page.get_by_test_id("accounts-table")).to_be_visible()
        expect(self.page.locator("[data-testid=accounts-rows] tr[data-group]")).to_have_count(2)

    # --- deleting ------------------------------------------------------------------

    def test_a_row_is_deleted_after_a_confirmation_and_a_row_in_use_cannot_be(self):
        self.open()
        self.page.get_by_role("button", name="Expand all").click()
        busy = self.row("yui.tanaka")
        expect(busy.get_by_test_id("account-busy")).to_have_text("Onboarding now")
        expect(busy.get_by_role("checkbox")).to_be_disabled()
        expect(busy.get_by_role("button", name="Delete")).to_be_disabled()
        expect(self.page.get_by_test_id("accounts-delete-selected")).to_have_count(0)

        self.row("leo.park").get_by_role("button", name="Delete").click()
        dialog = self.page.get_by_role("dialog")
        expect(dialog).to_have_attribute("aria-label", "Delete leo.park@example.test?")
        expect(dialog).to_contain_text("The browser data is deleted too and cannot be recovered.")
        self.shot("3-confirm")
        dialog.get_by_role("button", name="Cancel").click()
        expect(self.rows()).to_have_count(5)
        self.assertEqual(self.asked("POST", "/account-library/delete"), [])
        self.row("leo.park").get_by_role("button", name="Delete").click()
        self.page.get_by_role("dialog").get_by_role("button", name="Delete").click()
        expect(self.row("leo.park")).to_have_count(0)
        expect(self.group(US).get_by_test_id("group-count")).to_have_text("2 accounts")
        self.assertEqual(self.asked("POST", "/account-library/delete"), [("/account-library/delete", {"ids": ["account-4"]})])

    def test_a_row_that_could_not_be_deleted_stays_and_the_page_says_so(self):
        self.open()
        self.page.get_by_role("button", name="Expand all").click()
        self.library.refuse["POST /delete"] = (500, "internal_error")
        self.row("leo.park").get_by_role("button", name="Delete").click()
        self.page.get_by_role("dialog").get_by_role("button", name="Delete").click()
        expect(self.page.get_by_test_id("accounts-problem")).to_have_text("Could not delete. Try again.")
        expect(self.rows()).to_have_count(5)
        # Trying again clears it.
        self.row("leo.park").get_by_role("button", name="Delete").click()
        self.page.get_by_role("dialog").get_by_role("button", name="Delete").click()
        expect(self.row("leo.park")).to_have_count(0)
        expect(self.page.get_by_test_id("accounts-problem")).to_have_count(0)

    def test_several_rows_are_deleted_at_once_and_an_emptied_group_is_gone(self):
        self.open()
        self.page.get_by_role("button", name="Expand all").click()
        everything = self.page.get_by_test_id("accounts-select-all")
        us = self.group(US).get_by_role("checkbox")
        japan = self.group(JAPAN).get_by_role("checkbox")

        self.row("zoe.h").get_by_role("checkbox").check()
        self.assertTrue(us.evaluate("item => item.indeterminate"))
        self.assertTrue(everything.evaluate("item => item.indeterminate"))
        expect(self.page.get_by_test_id("accounts-delete-selected")).to_have_text("Delete 1")
        us.check()
        expect(self.page.get_by_test_id("accounts-delete-selected")).to_have_text("Delete 3")
        # The one row of the other group that can be selected: the group then counts as all selected.
        self.group(JAPAN).locator("xpath=following-sibling::tr[1]").get_by_role("checkbox").check()
        expect(japan).to_be_checked()
        us.uncheck()
        expect(self.page.get_by_test_id("accounts-delete-selected")).to_have_text("Delete 1")
        everything.check()
        # Select all leaves out the row in use.
        expect(self.page.get_by_test_id("accounts-delete-selected")).to_have_text("Delete 4")
        self.shot("4-selected")

        choose_group(self.page.get_by_test_id("accounts-filter"), US)
        expect(self.page.get_by_test_id("accounts-delete-selected")).to_have_count(0)
        self.page.get_by_test_id("accounts-select-all").check()
        self.page.get_by_test_id("accounts-delete-selected").click()
        expect(self.page.get_by_role("dialog")).to_have_attribute("aria-label", "Delete 3 accounts?")
        self.page.get_by_role("dialog").get_by_role("button", name="Delete").click()
        # The group is gone, and with it the filter that was on it.
        expect(self.page.get_by_test_id("accounts-filter")).to_have_text("All groups · 2")
        expect_options(self.page.get_by_test_id("accounts-filter"), ["All groups · 2", f"{JAPAN} · 2"])
        expect(self.rows()).to_have_count(2)
        expect(self.page.get_by_test_id("accounts-delete-selected")).to_have_count(0)
        (_path, sent), = self.asked("POST", "/account-library/delete")
        self.assertEqual(sorted(sent["ids"]), ["account-3", "account-4", "account-5"])

    # --- the form ------------------------------------------------------------------

    def test_the_form_has_the_group_the_emails_the_proxies_and_five_options(self):
        self.open()
        choose_group(self.page.get_by_test_id("accounts-filter"), US)
        self.start_adding()
        expect(self.page.locator("[data-testid=accounts-inputs] label")).to_have_text(
            ["Group", "Email", "Proxy", "OS", "Fingerprint source", "Accept languages", "Timezone", "WebRTC"]
        )
        # The group the list was on is filled in.
        expect(self.page.get_by_label("Group", exact=True)).to_have_value(US)
        self.assertEqual(self.options(), ["Windows", "fpgen automatic generation", "en-US, en", "Replace"])
        expect(self.page.locator("#al-timezone")).to_have_attribute("placeholder", "Follows the proxy")
        expect_options(self.page.locator("#al-webrtc"), ["Replace", "Disable", "Real", "Forward"])
        expect(self.page.get_by_test_id("accounts-check")).to_be_disabled()
        self.fill(emails=EMAILS, proxies=PROXIES)
        expect(self.page.get_by_test_id("accounts-email-count")).to_have_text("8 / 100")
        expect(self.page.get_by_test_id("accounts-proxy-count")).to_have_text("4 / 100")
        expect(self.page.get_by_test_id("accounts-check")).to_be_enabled()
        self.fill(emails=[f"e{number}@example.test" for number in range(101)])
        expect(self.page.get_by_test_id("accounts-check")).to_be_disabled()
        # The form takes the width of the window: no empty strip is left on its right.
        self.page.set_viewport_size({"width": 1600, "height": 900})
        main = self.page.locator("main").bounding_box()
        for label in ("Group", "Email", "Proxy"):
            control = self.page.get_by_label(label, exact=True)
            field = (control.locator("..") if label == "Group" else control).bounding_box()
            self.assertLess(main["x"] + main["width"] - (field["x"] + field["width"]), 40, label)
        self.page.get_by_test_id("accounts-back").click()
        expect(self.page.get_by_test_id("accounts-table")).to_be_visible()
        # Nothing was checked, so there is nothing for the server to forget.
        self.assertEqual(self.asked("POST"), [])
        self.assertEqual(self.asked("DELETE"), [])

    def test_group_suggestions_support_existing_and_new_names(self):
        self.open()
        self.start_adding()
        group = self.page.get_by_role("combobox", name="Group", exact=True)
        arrow = self.page.get_by_role("button", name="Show groups")
        arrow.click()
        menu = self.page.get_by_role("listbox")
        expect(menu.get_by_role("option")).to_have_count(2)
        field, popup = group.locator("..").bounding_box(), menu.locator("..").bounding_box()
        self.assertAlmostEqual(field["x"], popup["x"], delta=1)
        self.assertAlmostEqual(field["width"], popup["width"], delta=1)
        menu.get_by_role("option", name=US).click()
        expect(group).to_have_value(US)
        expect(group).to_be_focused()
        arrow.click()
        expect(menu.get_by_role("option")).to_have_count(2)
        group.fill("日本")
        expect(menu.get_by_role("option")).to_have_text([JAPAN])
        group.press("ArrowDown")
        group.press("Enter")
        expect(group).to_have_value(JAPAN)
        expect(self.page.locator("#al-os")).to_have_text("macOS")
        group.fill("新分组")
        expect(self.page.get_by_text("No matches", exact=True)).to_be_visible()
        group.press("Escape")
        expect(group).to_have_value("新分组")
        expect(group).to_be_focused()
        group.fill("")
        expect(group).to_have_value("")

    def test_an_existing_group_brings_its_options_and_may_leave_the_proxies_empty(self):
        self.open()
        self.start_adding()
        proxies = self.page.get_by_label("Proxy", exact=True)
        self.fill(group="new", emails=["a@example.test"])
        expect(self.page.get_by_test_id("accounts-check")).to_be_disabled()
        self.assertIn("socks5://", proxies.get_attribute("placeholder"))
        self.fill(group=JAPAN)
        expect(self.page.get_by_test_id("accounts-check")).to_be_enabled()
        expect(proxies).to_have_attribute("placeholder", "Leave empty to use the group’s 1 proxies")
        self.assertEqual(self.options(), ["macOS", "Real device preset", "ja-JP, ja", "Disable"])
        self.shot("5-existing-group")
        self.fill(group=f"{JAPAN}2")
        self.assertEqual(self.options(), ["Windows", "fpgen automatic generation", "en-US, en", "Replace"])
        expect(self.page.get_by_test_id("accounts-check")).to_be_disabled()
        # An option changed by hand stays when the name is changed to a new one.
        self.fill(group=JAPAN)
        choose_option(self.page.locator("#al-os"), "Linux")
        self.fill(group=f"{JAPAN}2")
        expect(self.page.locator("#al-os")).to_have_text("Linux")

    # --- checking and adding -------------------------------------------------------

    def test_checking_retries_what_fails_and_adding_follows_the_preview(self):
        self.open()
        self.start_adding()
        self.fill(group=US, emails=EMAILS, proxies=PROXIES)
        self.check()
        # The whole form is locked while its preview is shown.
        for label in ("Group", "Email", "Proxy", "OS"):
            expect(self.page.get_by_label(label, exact=True)).to_be_disabled()
        expect(self.page.get_by_test_id("accounts-confirm")).to_be_disabled()
        expect(self.page.get_by_test_id("accounts-confirm")).to_have_text("Add")
        # A proxy that fails is tried three times; one that passed, or cannot be read, is not tried again.
        expect(self.proxy(2)).to_contain_text("Retry 2/3")
        expect(self.proxy(3)).to_contain_text("Retry 2/3")
        expect(self.proxy(1)).to_contain_text("192.0.2.31")
        expect(self.proxy(4)).to_contain_text("Wrong format")
        expect(self.proxy(2)).to_contain_text("Retry 3/3")
        self.shot("6-retrying")
        self.checked()
        expect(self.proxy(2)).to_contain_text(TIMED_OUT)
        expect(self.proxy(3)).to_contain_text("172.16.5.52")
        expect(self.proxy(1).locator("td").last).to_have_text("3")
        expect(self.proxy(3).locator("td").last).to_have_text("2")
        expect(self.proxy(2).locator("td").last).to_have_text("—")
        self.assertEqual(self.given(1, 2, 3, 5, 8), ["#1", "#3", "#1", "#3", "#1"])
        expect(self.email(4).get_by_test_id("email-result")).to_have_text("Already in this group")
        expect(self.email(6).get_by_test_id("email-result")).to_have_text("Same as line 1")
        expect(self.email(7).get_by_test_id("email-result")).to_have_text("Not an email address")
        expect(self.email(1).get_by_test_id("email-result")).to_have_text("Will be added")
        expect(self.page.get_by_test_id("accounts-summary")).to_have_text("Proxies passed 2 / 4Will be added 5Not added 3")
        expect(self.page.get_by_test_id("accounts-confirm")).to_have_text("Add 5")
        # Passwords are masked in the preview.
        preview = self.page.get_by_test_id("accounts-preview")
        expect(self.proxy(1)).to_contain_text("socks5://u81:••••@192.0.2.31:1080")
        self.assertNotIn("pw8", preview.inner_html())
        self.shot("7-preview")

        self.page.get_by_test_id("accounts-confirm").click()
        expect(self.email(8).get_by_test_id("email-result")).to_have_text("Generating fingerprint")
        expect(self.page.get_by_test_id("accounts-done")).to_be_disabled()
        expect(self.page.get_by_test_id("accounts-done")).to_be_enabled()
        expect(self.email(8).get_by_test_id("email-result")).to_have_text("Added")
        expect(self.page.get_by_test_id("accounts-summary")).to_have_text("Proxies passed 2 / 4Added 5Not added 3")
        self.page.get_by_test_id("accounts-done").click()
        expect(self.page.get_by_test_id("accounts-filter")).to_have_text(f"{US} · 8")
        expect(self.rows()).to_have_count(8)
        expect(self.page.locator("[data-testid=accounts-rows] tr[data-fresh=true]")).to_have_count(5)
        # The newest is on top.
        expect(self.rows().first).to_contain_text("sophia.t@example.test")
        self.shot("8-added")
        # The mark is for once: it is gone when something else is done.
        choose_group(self.page.get_by_test_id("accounts-filter"), "All groups")
        expect(self.page.locator("[data-testid=accounts-rows] tr[data-fresh=true]")).to_have_count(0)

    def test_the_server_is_sent_what_was_typed_and_asked_for_the_rest(self):
        self.open()
        self.start_adding()
        self.fill(group="  g ", emails=["a@example.test", "", "b@example.test"], proxies=["192.0.2.50:8000"])
        choose_option(self.page.locator("#al-os"), "macOS")
        choose_option(self.page.locator("#al-source"), "Real device preset")
        self.page.locator("#al-timezone").fill("Asia/Tokyo")
        self.check()
        self.checked()
        self.add()
        chosen = {"os": "macos", "source": "preset", "languages": "en-US, en", "timezone": "Asia/Tokyo", "webrtc": "replace"}
        # The lists go as they were typed: reading them is the server's.
        self.assertEqual(self.asked("POST", "/account-library/checks"), [
            ("/account-library/checks", {"group": "g", "emails": "a@example.test\n\nb@example.test", "proxies": "192.0.2.50:8000", "options": chosen}),
        ])
        self.assertEqual(self.asked("POST", "/account-library/checks/check-1/add"), [("/account-library/checks/check-1/add", None)])
        # A submission that added its accounts is not thrown away.
        self.assertEqual(self.asked("DELETE"), [])
        expect(self.rows()).to_have_count(2)
        self.assertEqual([account["options"] for account in self.library.of("g")], [chosen, chosen])

    def test_nothing_is_added_when_no_proxy_passes_and_the_form_can_be_changed_again(self):
        self.open()
        self.start_adding()
        # The same email as in another group is no obstacle.
        self.fill(group="美国02", emails=["mia.jones@example.test", "x@example.test"], proxies=["socks5://u:p@10.0.3.1:1080", "http://10.0.3.9:8000"])
        self.check()
        self.checked()
        expect(self.page.get_by_test_id("accounts-confirm")).to_be_disabled()
        expect(self.email(1).get_by_test_id("email-result")).to_have_text("No proxy passed")
        expect(self.page.get_by_test_id("accounts-summary")).to_have_text("Proxies passed 0 / 2Will be added 0Not added 2")
        self.shot("9-no-proxy")
        self.page.get_by_test_id("accounts-edit").click()
        expect(self.page.get_by_label("Email", exact=True)).to_be_enabled()
        expect(self.page.get_by_label("Group", exact=True)).to_have_value("美国02")
        expect(self.page.get_by_test_id("accounts-preview")).to_have_count(0)
        # Going back throws the submission away.
        self.assertEqual(self.asked("DELETE"), [("/account-library/checks/check-1", None)])
        self.page.get_by_role("button", name="Cancel").click()
        expect_options(self.page.get_by_test_id("accounts-filter"), ["All groups · 5", f"{US} · 3", f"{JAPAN} · 2"])
        self.assertEqual(len(self.asked("DELETE")), 1)

    def test_left_empty_the_groups_proxies_go_on_where_they_stopped(self):
        self.open()
        self.start_adding()
        # The group's last account is on its first proxy: the next gets the second.
        self.fill(group=US, emails=["ethan.b@example.test", "chloe.m@example.test", "lucas.w@example.test", "zoe.h@example.test", "harper.d@example.test"])
        self.check()
        self.checked()
        expect(self.page.locator("[data-testid=accounts-preview-proxies] tbody tr")).to_have_count(2)
        expect(self.proxy(1)).to_contain_text("192.0.2.8 · US · 162 ms")
        expect(self.proxy(1)).to_contain_text("socks5://u1:••••@192.0.2.8:1080")
        self.assertEqual(self.given(1, 2, 3, 5), ["#2", "#1", "#2", "#1"])
        expect(self.email(4).get_by_test_id("email-result")).to_have_text("Already in this group")
        self.shot("10-left-empty")
        self.add()
        expect(self.rows()).to_have_count(7)
        self.assertEqual(self.asked("POST", "/account-library/checks")[0][1]["proxies"], "")

        # Pasted into the same group: only the pasted ones, from the first.
        self.start_adding()
        self.fill(emails=EMAILS, proxies=PROXIES)
        self.check()
        self.checked()
        expect(self.page.locator("[data-testid=accounts-preview-proxies] tbody tr")).to_have_count(4)
        self.assertEqual(self.given(1, 2, 3, 5, 8), ["#1", "#3", "#1", "#3", "#1"])
        self.add()

        # Left empty again: all four, the new after the old, going on after the third.
        self.start_adding()
        expect(self.page.get_by_label("Proxy", exact=True)).to_have_attribute("placeholder", "Leave empty to use the group’s 4 proxies")
        self.fill(emails=[f"p{number}@example.test" for number in range(1, 6)])
        self.check()
        self.checked()
        for number, address in enumerate(["192.0.2.8", "198.51.100.17", "192.0.2.31", "172.16.5.52"], start=1):
            expect(self.proxy(number)).to_contain_text(address)
        self.assertEqual(self.given(1, 2, 3, 4, 5), ["#4", "#1", "#2", "#3", "#4"])
        self.shot("11-all-proxies")

    def test_a_proxy_that_fails_a_later_check_shows_on_the_rows_that_use_it(self):
        self.open()
        self.start_adding()
        self.fill(group="g", emails=["a@example.test", "b@example.test"], proxies=["http://100.64.0.1:8000", "192.0.2.50:8000"])
        self.check()
        self.checked()
        self.add()
        expect(self.page.get_by_test_id("group-failing")).to_have_count(0)

        self.library.down.add("100.64.0.1")
        self.start_adding()
        self.fill(emails=["c@example.test", "d@example.test"])
        self.check()
        self.checked()
        expect(self.proxy(1)).to_contain_text(TIMED_OUT)
        # The proxy that failed sits out: both go to the other.
        self.assertEqual(self.given(1, 2), ["#2", "#2"])
        self.shot("12-old-proxy-down")
        # Nothing is added, and the row that uses the proxy says so all the same.
        self.page.get_by_test_id("accounts-edit").click()
        self.page.get_by_role("button", name="Cancel").click()
        expect(self.rows()).to_have_count(2)
        expect(self.page.get_by_test_id("group-failing")).to_have_text("Proxy down: 1")
        expect(self.row("a@example.test").get_by_test_id("account-check")).to_have_text(TIMED_OUT)
        expect(self.row("b@example.test").get_by_test_id("account-check")).to_have_attribute("data-ok", "true")
        self.shot("13-list-proxy-down")

    def test_an_email_no_fingerprint_could_be_made_for_is_said_to_be_left_out(self):
        self.library.unmakeable.add("b@example.test")
        self.open()
        self.start_adding()
        self.fill(group="g", emails=["a@example.test", "b@example.test", "c@example.test"], proxies=["192.0.2.50:8000"])
        self.check()
        self.checked()
        expect(self.page.get_by_test_id("accounts-confirm")).to_have_text("Add 3")
        self.page.get_by_test_id("accounts-confirm").click()
        expect(self.page.get_by_test_id("accounts-done")).to_be_enabled()
        expect(self.email(2).get_by_test_id("email-result")).to_have_text("Could not generate a fingerprint")
        expect(self.email(2).get_by_test_id("email-proxy")).to_have_text("—")
        expect(self.email(3).get_by_test_id("email-result")).to_have_text("Added")
        expect(self.page.get_by_test_id("accounts-summary")).to_have_text("Proxies passed 1 / 1Added 2Not added 1")
        self.page.get_by_test_id("accounts-done").click()
        expect(self.rows()).to_have_count(2)

    def test_a_refused_check_leaves_the_form_as_it_was_and_says_why(self):
        self.open()
        self.start_adding()
        self.fill(group="g", emails=["a@example.test"], proxies=["192.0.2.50:8000"])
        problem = self.page.get_by_test_id("accounts-error")
        for (status, code), text in {
            (409, "account_browser_missing"): "The browser is not installed yet: Settings → Browser setup.",
            (422, "account_options_invalid"): "Check the languages and the timezone.",
            (500, "internal_error"): "The request failed. Try again.",
        }.items():
            self.library.refuse["POST /checks"] = (status, code)
            self.check()
            expect(problem).to_have_text(text)
            expect(self.page.get_by_test_id("accounts-preview")).to_have_count(0)
            expect(self.page.get_by_label("Email", exact=True)).to_have_value("a@example.test")
        self.check()
        self.checked()
        expect(problem).to_have_count(0)

    def test_a_check_the_server_no_longer_has_goes_back_to_what_was_typed(self):
        self.open()
        self.start_adding()
        self.fill(group="g", emails=["a@example.test"], proxies=["10.0.3.9:8000"])
        self.check()
        expect(self.page.get_by_test_id("accounts-preview")).to_be_visible()
        # As after the app was restarted.
        self.library.checks.clear()
        expect(self.page.get_by_test_id("accounts-error")).to_have_text("This check was not kept. Check the proxies again.")
        expect(self.page.get_by_test_id("accounts-preview")).to_have_count(0)
        expect(self.page.get_by_label("Email", exact=True)).to_be_enabled()
        expect(self.page.get_by_label("Proxy", exact=True)).to_have_value("10.0.3.9:8000")

    # --- the rest ------------------------------------------------------------------

    def test_narrow_windows_have_no_sideways_scrolling(self):
        self.open()
        self.page.get_by_role("button", name="Expand all").click()
        # Where the fingerprint column first shows, the time still stands on one line.
        self.page.set_viewport_size({"width": 1024, "height": 800})
        time = self.row("leo.park").locator("td").nth(4)
        expect(time).to_have_text("2d ago")
        self.assertLess(time.bounding_box()["height"], 60)
        self.assertEqual(time.evaluate("item => item.scrollWidth <= item.clientWidth"), True)
        for width in (768, 375):
            self.page.set_viewport_size({"width": width, "height": 800})
            main = self.page.locator("main")
            self.assertTrue(main.evaluate("item => item.scrollWidth <= item.clientWidth"), width)
            expect(self.row("leo.park").get_by_role("button", name="Delete")).to_be_visible()
        self.start_adding()
        self.fill(group=US, emails=EMAILS, proxies=PROXIES)
        self.check()
        self.checked()
        for width in (768, 375):
            self.page.set_viewport_size({"width": width, "height": 800})
            self.assertTrue(self.page.locator("main").evaluate("item => item.scrollWidth <= item.clientWidth"), width)
        self.shot("14-narrow")

    def test_the_page_in_chinese(self):
        self.context.add_init_script("try { localStorage.setItem('camoufox-pm.ui-language', 'zh-CN') } catch {}")
        self.open()
        expect(self.page.get_by_role("link", name="账号库", exact=True)).to_be_visible()
        expect(self.page.locator("main h1")).to_have_text("账号库")
        expect(self.page.locator("[data-testid=accounts-table] thead th")).to_have_text(["", "邮箱", "代理", "指纹", "添加时间", ""])
        expect(self.group(US)).to_contain_text("3 个")
        expect(self.group(US)).to_contain_text("最近添加 2 天前")
        self.page.get_by_role("button", name="全部展开").click()
        expect(self.row("yui.tanaka").get_by_test_id("account-busy")).to_have_text("上号中")
        expect(self.row("yui.tanaka").get_by_test_id("account-fingerprint")).to_contain_text("真实设备预设 · 91")
        expect(self.row("leo.park").get_by_test_id("account-fingerprint")).to_have_attribute("title", "8 核 · 16 GB · Firefox 158")
        self.shot("15-chinese-list")
        self.row("leo.park").get_by_role("button", name="删除").click()
        expect(self.page.get_by_role("dialog")).to_have_attribute("aria-label", "删除 leo.park@example.test？")
        expect(self.page.get_by_role("dialog")).to_contain_text("浏览器数据一起删除，不能恢复。")
        self.page.get_by_role("dialog").get_by_role("button", name="取消").click()

        self.page.get_by_test_id("accounts-add").click()
        expect(self.page.locator("[data-testid=accounts-inputs] label")).to_have_text(["分组", "邮箱", "代理", "系统", "指纹来源", "语言", "时区", "WebRTC"])
        expect_options(self.page.locator("#al-webrtc"), ["替换", "禁用", "真实", "转发"])
        self.page.get_by_label("分组", exact=True).fill(US)
        expect(self.page.get_by_label("代理", exact=True)).to_have_attribute("placeholder", "留空用分组原有的 2 个代理")
        self.page.get_by_label("邮箱", exact=True).fill("\n".join(EMAILS))
        self.page.get_by_label("代理", exact=True).fill("\n".join(PROXIES))
        self.library.refuse["POST /checks"] = (409, "account_browser_missing")
        self.page.get_by_role("button", name="检测代理").click()
        expect(self.page.get_by_test_id("accounts-error")).to_have_text("浏览器还没有安装：设置 → 浏览器安装。")
        self.page.get_by_role("button", name="检测代理").click()
        expect(self.proxy(2)).to_contain_text("重试 2/3")
        self.checked()
        expect(self.proxy(2)).to_contain_text("代理未在规定时间内响应。")
        expect(self.proxy(4)).to_contain_text("格式不对")
        expect(self.email(4).get_by_test_id("email-result")).to_have_text("本分组已有")
        expect(self.email(6).get_by_test_id("email-result")).to_have_text("与第 1 行重复")
        expect(self.email(7).get_by_test_id("email-result")).to_have_text("邮箱格式不对")
        expect(self.page.get_by_test_id("accounts-summary")).to_have_text("代理可用 2 / 4将添加 5不添加 3")
        expect(self.page.get_by_test_id("accounts-confirm")).to_have_text("添加 5 个")
        expect(self.page.get_by_role("button", name="返回修改")).to_be_visible()
        self.shot("16-chinese-preview")


if __name__ == "__main__":
    suite = unittest.TestSuite(
        AccountLibraryUI(name) for name in AccountLibraryUI.__dict__ if name.startswith("test_")
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(not result.wasSuccessful())
