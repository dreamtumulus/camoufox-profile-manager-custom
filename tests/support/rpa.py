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
        # The orders it has issued, in order: {number: {"system", "kind", "status"}}.
        self.orders: dict[str, dict[str, str]] = {}
        # How many more times each system answers "queued" before it hands a link out.
        self.queued: dict[str, int] = {}
        # Set to (status, code, message) to have that refused: taking an order, or a link.
        self.refuse_order: tuple[int, str, str] | None = None
        self.refuse_link: tuple[int, str, str] | None = None
        # The links it handed out, by order number, and the bodies it was sent for them.
        self.links: dict[str, str] = {}
        # Hand out Claude Code's short link (`…/oauth/authorize?z-…`), which names no state.
        self.short_links = False
        self.link_requests: list[dict[str, Any]] = []
        # Handing a code over: what comes of it ("succeeded", "failed", "unknown"), or
        # (status, code, message) to refuse; `committed` leaves the order handed to the
        # system when it is refused, as when a page fails after Create was pressed.
        self.creates = "succeeded"
        self.refuse_code: tuple[int, str, str] | None = None
        self.committed = False
        # The bodies it was sent with a code, in order.
        self.code_requests: list[dict[str, Any]] = []
        # The onboarding logs it was handed, by id; False for a platform that has no
        # such route yet. Set `refuse_client_log` to (status, code, message) to refuse.
        self.client_logs: dict[str, dict[str, Any]] = {}
        self.takes_client_logs = True
        self.refuse_client_log: tuple[int, str, str] | None = None
        # Every upload as it came: the id, and the request itself for its headers.
        self.client_log_requests: list[tuple[str, httpx.Request]] = []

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
        if request.method == "POST":
            return self.act(request, path)
        if request.method == "PUT" and path.startswith("/api/client-logs/"):
            return self.take_client_log(request, path.rsplit("/", 1)[1])
        if request.method != "GET":
            return httpx.Response(405, json={"detail": "Method Not Allowed"})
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
        if path.startswith("/api/orders/"):
            number = path.rsplit("/", 1)[1]
            if number not in self.orders:
                return refusal(404, "ORDER_NOT_FOUND", "没有这个单号")
            return httpx.Response(200, json={"order_no": number, **self.orders[number]})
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
                    # The two onboarding flows belong to an order; the guide says how to take one.
                    "order": {
                        "kind": "account",
                        "display_name": "新建账号",
                        "apply": {"system": code, "kind": "account"},
                        "steps": ["get_auth_link", "submit_auth_code"],
                    }
                    if business in ("get_auth_link", "submit_auth_code")
                    else None,
                },
            )
        return httpx.Response(404, json={"detail": "Not Found"})

    def take_client_log(self, request: httpx.Request, log_id: str) -> httpx.Response:
        """An onboarding's log handed over: kept the first time, refused as there the second."""
        import json

        self.client_log_requests.append((log_id, request))
        if not self.takes_client_logs:
            # As the platform answered before it had the route.
            return httpx.Response(404, json={"detail": "Not Found"})
        if "content-length" not in request.headers:
            return refusal(413, "REQUEST_TOO_LARGE", "请求体过大")
        if self.refuse_client_log is not None:
            return refusal(*self.refuse_client_log)
        if log_id in self.client_logs:
            return refusal(409, "CLIENT_LOG_EXISTS", "这个编号已经有一份日志")
        body = json.loads(request.content)
        self.client_logs[log_id] = body
        return httpx.Response(
            201,
            json={
                "log_id": log_id,
                "date": "20261204",
                "received_at": "2026-12-04T09:00:00+08:00",
                "uploaded_by": self.keys.get(request.headers.get(platform.KEY_HEADER), {}).get(
                    "name"
                ),
                "lines": len(body["lines"]),
                "size": len(request.content),
            },
        )

    def code_for(self, number: str) -> str:
        """The code the sign-in site would show for an order's link: it ends with the link's state."""
        return f"3sAbCdEf0VWFVxg_{number[-6:]}#{state_of(number)}"

    def act(self, request: httpx.Request, path: str) -> httpx.Response:
        """The requests that change something: taking an order number, and asking for a link."""
        import json

        body = json.loads(request.content or b"{}")
        if path == "/api/orders":
            if self.refuse_order is not None:
                return refusal(*self.refuse_order)
            code = body.get("system")
            if set(body) != {"system", "kind"} or code not in self.configured:
                return refusal(422, "FLOW_INPUT_INVALID", "请求体不合格")
            number = f"{code.upper()}-ACC-20261130-{len(self.orders) + 1:06d}"
            self.orders[number] = {"system": code, "kind": body["kind"], "status": "issued"}
            return httpx.Response(201, json={"order_no": number, **self.orders[number]})
        parts = path.split("/")
        # /api/systems/{code}/versions/{version}/flows/get_auth_link/execute
        if len(parts) == 9 and parts[7:] == ["get_auth_link", "execute"]:
            code = parts[3]
            self.link_requests.append(body)
            if set(body) - {"params", "mode", "dry_run", "order_no"}:
                return refusal(422, "FLOW_INPUT_INVALID", "最外层有不认识的字段")
            if self.sessions.get(code, ("", ""))[0] not in ("ready", "busy", "recovering"):
                return refusal(409, "SESSION_NOT_READY", "会话未启动")
            order = self.orders.get(body.get("order_no"))
            if order is None:
                return refusal(404, "ORDER_NOT_FOUND", "没有这个单号")
            if order["system"] != code:
                return refusal(409, "ORDER_MISMATCH", "单号是别的系统的")
            if self.refuse_link is not None:
                return refusal(*self.refuse_link)
            number = body["order_no"]
            order["status"] = "processing"
            if self.queued.get(code, 0) > 0:
                self.queued[code] -= 1
                result: dict[str, Any] = {"order_no": number, "status": "queued"}
            else:
                self.links[number] = (
                    f"https://claude.ai/oauth/authorize?z-{number[-6:]:0>43}"
                    if self.short_links
                    else f"https://claude.ai/oauth/authorize?code=true&state={state_of(number)}"
                )
                result = {"order_no": number, "auth_link": self.links[number]}
            return httpx.Response(
                200,
                json={
                    "system": code,
                    "version": parts[5],
                    "business": "get_auth_link",
                    "dry_run": False,
                    "result": result,
                    "task_id": None,
                },
            )
        # /api/systems/{code}/versions/{version}/flows/submit_auth_code/execute
        if len(parts) == 9 and parts[7:] == ["submit_auth_code", "execute"]:
            code = parts[3]
            self.code_requests.append(body)
            order = self.orders.get(body.get("order_no"))
            if order is None:
                return refusal(404, "ORDER_NOT_FOUND", "没有这个单号")
            number = body["order_no"]
            if order["status"] in ("succeeded", "failed", "unknown"):
                # An order that has its result: answered with it, and nothing is done.
                result = {"order_no": number, "status": order["status"]}
            else:
                if self.refuse_code is not None:
                    if self.committed:
                        order["status"] = "maybe_committed"
                    return refusal(*self.refuse_code)
                if (body.get("params") or {}).get("code_state") != self.code_for(number):
                    return refusal(409, "BUSINESS_REJECTED", "授权码与当前授权链接不匹配")
                order["status"] = self.creates
                result = {"order_no": number, "status": self.creates}
                if self.creates == "failed":
                    result["reason"] = "该账号已存在"
                elif self.creates == "unknown":
                    result["reason"] = "创建超时，结果未知"
            return httpx.Response(
                200,
                json={
                    "system": code,
                    "version": parts[5],
                    "business": "submit_auth_code",
                    "dry_run": False,
                    "result": result,
                    "task_id": None,
                },
            )
        return httpx.Response(404, json={"detail": "Not Found"})


# What pydantic makes of a flow that takes no parameters, as ClaudeGateway's does.
EMPTY_SCHEMA = {"additionalProperties": False, "properties": {}, "title": "Input", "type": "object"}


def state_of(number: str) -> str:
    """The `state` of the link handed out for an order, which its code ends with."""
    return f"9da1e{number[-6:]}c004"


def refusal(status: int, code: str, message: str) -> httpx.Response:
    """The platform saying no, in its own shape."""
    return httpx.Response(
        status,
        json={"status": "failed", "trace_id": "t", "error": {"code": code, "message": message}},
    )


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
