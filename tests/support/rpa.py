"""A stand-in for the RPA platform, as far as this app asks it anything.

It answers over HTTP, in place of the network, so what the app really sends is
what is checked: the address, the `X-API-Key` header, and nothing else. It
answers as the real platform does where the app tells answers apart: a key it
does not know, or one that was disabled, gets 401; a platform started without
an initial key checks no key and marks none as the caller's.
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

    def handle(self, request: httpx.Request) -> httpx.Response:
        presented = request.headers.get(platform.KEY_HEADER)
        self.asked.append((request.method, str(request.url), presented))
        if self.down:
            raise httpx.ConnectError("connection refused", request=request)
        if self.answer is not None:
            return self.answer
        if request.url.path != "/api/admin/api-keys" or request.method != "GET":
            return httpx.Response(404, json={"detail": "Not Found"})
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
        listed = [
            {**entry, "enabled": key not in self.disabled, "current": entry is caller}
            for key, entry in self.keys.items()
            if self.auth_required or entry["source"] == "database"
        ]
        return httpx.Response(200, json={"auth_required": self.auth_required, "keys": listed})


def install(monkeypatch) -> Platform:
    """Put a stand-in where the network would be, for this app's requests to the RPA platform."""
    stand_in = Platform()
    monkeypatch.setattr(platform, "transport", httpx.MockTransport(stand_in.handle))
    return stand_in
