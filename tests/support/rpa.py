"""A stand-in for the RPA platform, as far as this app asks it anything.

It answers over HTTP, in place of the network, so what the app really sends is
what is checked: the address, the `X-API-Key` header, and nothing else. It
answers as the real platform does where the app tells answers apart: a key it
does not know, or one that was disabled, gets 401; a platform started without
an initial key checks no key and marks none as the caller's.

It also has the platform's systems as the platform itself reports them, over
four reads: its plugins with their flows, the systems configured in its system
management, its standing sessions, and what a flow asks for. To begin with it
is the platform as it is today: ClaudeGateway (`iwz`), which has the two
onboarding flows and asks for nothing, and the demo system, which has neither.
"""

from typing import Any

import httpx

from camoufox_pm.core.rpa_onboarding import platform

URL = "http://127.0.0.1:18000"
KEY = "rpa_1a2b3c4d_abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG"
SECOND = "rpa_9z8y7x6w_ZYXWVUTSRQPONMLKJIHGFEDCBA9876543210zyxwvut"
# As `openssl rand -hex 32` would give: the platform's initial key has no prefix.
INITIAL = "5f2c9a71d3e84b06a1c7f09e2b4d6835c0e19a7b3d5f42681ace0b9d7f351c24"


class Platform:
    def __init__(self) -> None:
        # The initial key has no id; the others are the keys made on the platform.
        self.keys: dict[str, dict[str, Any]] = {
            INITIAL: {"key_id": None, "name": "initial", "source": "environment"},
            KEY: {"key_id": "1a2b3c4d", "name": "Desk one", "source": "database"},
            SECOND: {"key_id": "9z8y7x6w", "name": "Desk two", "source": "database"},
        }
        self.disabled: set[str] = set()
        # False for a platform started without an initial key: it checks no key.
        self.auth_required = True
        self.down = False
        # Set to an httpx.Response to answer with it whatever is asked.
        self.answer: httpx.Response | None = None
        # Every request the app made: (method, url, the key it carried).
        self.asked: list[tuple[str, str, str | None]] = []
        # The plugins found on the platform: {code: {version: [flows]}}.
        self.plugins: dict[str, dict[str, list[str]]] = {
            "demo": {"v1": ["browser_title", "ticket_open", "ticket_close"]},
            "iwz": {"v1": ["get_auth_link", "submit_auth_code"]},
        }
        # What its system management holds, by code.
        self.configured: dict[str, dict[str, Any]] = {
            "demo": configured("Demo"),
            "iwz": configured("ClaudeGateway"),
        }
        # Its standing sessions: {code: (status, version)}. One a system at most.
        self.sessions: dict[str, tuple[str, str]] = {"iwz": ("ready", "v1")}
        # What `get_auth_link` asks for, by code; a system not named here declares nothing.
        self.schemas: dict[str, Any] = {"iwz": EMPTY_SCHEMA}
        # Set to a path to answer that one with 503, as when what it depends on is down.
        self.unavailable: str | None = None

    def add_system(
        self, code: str, name: str, schema: Any = None, session: str | None = "ready", **entry: Any
    ) -> None:
        """Another system that has the two onboarding flows, as the platform would report it."""
        self.plugins[code] = {"v1": ["get_auth_link", "submit_auth_code"]}
        self.configured[code] = configured(name, **entry)
        self.schemas[code] = schema
        if session is not None:
            self.sessions[code] = (session, "v1")

    def paths(self) -> list[str]:
        """The paths the app asked for, in order."""
        return [httpx.URL(url).path for _method, url, _key in self.asked]

    def handle(self, request: httpx.Request) -> httpx.Response:
        presented = request.headers.get(platform.KEY_HEADER)
        self.asked.append((request.method, str(request.url), presented))
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if self.answer is not None:
            return self.answer
        if request.method != "GET":
            return httpx.Response(405, json={"detail": "Method Not Allowed"})
        caller = None
        if self.auth_required:
            if presented not in self.keys or presented in self.disabled:
                return httpx.Response(
                    401,
                    json={
                        "status": "failed",
                        "trace_id": "t",
                        "error": {
                            "code": "UNAUTHENTICATED",
                            "message": "需要在请求头 X-API-Key 里带有效的密钥",
                        },
                    },
                )
            caller = self.keys[presented]
        path = request.url.path
        if path == self.unavailable:
            return httpx.Response(
                503,
                json={"status": "failed", "trace_id": "t", "error": {"code": "X", "message": "x"}},
            )
        if path == "/api/admin/api-keys":
            listed = [
                {**entry, "enabled": key not in self.disabled, "current": entry is caller}
                for key, entry in self.keys.items()
                if self.auth_required or entry["source"] == "database"
            ]
            return httpx.Response(200, json={"auth_required": self.auth_required, "keys": listed})
        if path == "/api/systems":
            return httpx.Response(
                200,
                json={
                    "systems": [
                        {
                            "system": code,
                            "versions": [
                                {"version": version, "flows": flows}
                                for version, flows in versions.items()
                            ],
                        }
                        for code, versions in self.plugins.items()
                    ]
                },
            )
        if path == "/api/admin/systems":
            return httpx.Response(
                200,
                json={
                    "systems": [{"code": code, **entry} for code, entry in self.configured.items()]
                },
            )
        if path == "/api/sessions":
            return httpx.Response(
                200,
                json={
                    "sessions": [
                        {
                            "session_id": f"s-{code}",
                            "system": code,
                            "version": version,
                            "status": status,
                            "queued": 0,
                            "error": None,
                        }
                        for code, (status, version) in self.sessions.items()
                    ]
                },
            )
        parts = path.split("/")
        # /api/systems/{code}/versions/{version}/flows/{business}
        if len(parts) == 8 and parts[:3] == ["", "api", "systems"] and parts[4] == "versions":
            code, version, business = parts[3], parts[5], parts[7]
            if business not in self.plugins.get(code, {}).get(version, []):
                return httpx.Response(
                    404,
                    json={
                        "status": "failed",
                        "trace_id": "t",
                        "error": {"code": "PLUGIN_NOT_FOUND", "message": "未找到业务"},
                    },
                )
            return httpx.Response(
                200,
                json={
                    "system": code,
                    "version": version,
                    "business": business,
                    "in_session": True,
                    "supports_dry_run": False,
                    "item_key": None,
                    "input_schema": self.schemas.get(code),
                },
            )
        return httpx.Response(404, json={"detail": "Not Found"})


# What pydantic makes of a flow that takes no parameters, as ClaudeGateway's does.
EMPTY_SCHEMA = {"additionalProperties": False, "properties": {}, "title": "Input", "type": "object"}


def configured(name: str, **entry: Any) -> dict[str, Any]:
    """A system as the platform's system management reports it, without its code."""
    return {
        "name": name,
        "base_url": "https://system.example.test",
        "username": "operator",
        "password_set": True,
        "remark": "",
        "enabled": True,
        "plugin_found": True,
        "session_supported": True,
        **entry,
    }


def install(monkeypatch) -> Platform:
    """Put a stand-in where the network would be, for this app's requests to the RPA platform."""
    stand_in = Platform()
    monkeypatch.setattr(platform, "transport", httpx.MockTransport(stand_in.handle))
    return stand_in
