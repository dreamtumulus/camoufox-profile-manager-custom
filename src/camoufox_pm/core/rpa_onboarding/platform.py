"""The RPA platform as this app reaches it: whether it accepts a key, and its systems.

The platform takes a key in the `X-API-Key` header and nowhere else. Its keys
have no roles, so the one question asked here, the list of its keys, is also
how the key learns its own name: the entry marked `current` is the key the
request was made with. A platform that was started without an initial key
does not check keys at all; it then says so, and no entry is current.
"""

import asyncio
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from ..onboarding import OnboardingError
from . import trail

KEY_HEADER = "X-API-Key"
#: Where the platform's own compose files publish it; offered until an address is saved.
DEFAULT_URL = "http://127.0.0.1:18000"
KEY_MAX_LENGTH = 512
_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

#: None for the real network. A test puts a stand-in here.
transport: httpx.AsyncBaseTransport | None = None


class KeyRefused(OnboardingError):
    """The platform does not accept the key: wrong, or disabled since.

    Answered as 409 rather than 401: in this app 401 and 403 mean its own
    sign-in, and the web UI acts on them.
    """

    def __init__(self) -> None:
        super().__init__(
            "The RPA platform refused the key: it is invalid or was disabled.",
            409,
            "rpa_key_refused",
        )


def clean_address(value: str) -> str:
    """The platform's origin as it is kept, or a refusal that says what is wrong with it.

    Only the origin: the routes are this app's to add. A platform that is not
    on this computer must be reached over TLS, since the key goes with every
    request and the platform itself speaks plain HTTP.
    """
    address = value.strip()
    invalid = OnboardingError(
        "The address should look like http://127.0.0.1:18000.", 422, "rpa_url_invalid"
    )
    try:
        parts = urlsplit(address)
        host, _port = parts.hostname, parts.port  # A port that is not a number is refused here.
    except ValueError as exc:
        raise invalid from exc
    if parts.scheme not in {"http", "https"} or not host or parts.username or parts.password:
        raise invalid
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise invalid
    if parts.scheme == "http" and host not in _LOCAL_HOSTS:
        raise OnboardingError(
            "An RPA platform that is not on this computer must use HTTPS.",
            422,
            "rpa_https_required",
        )
    return f"{parts.scheme}://{parts.netloc}"


def clean_key(value: str) -> str:
    """The key as it is sent. Its form is the platform's to judge; only what no key can be is refused here."""
    key = value.strip()
    if not key:
        raise OnboardingError("Enter the API key.", 422, "rpa_key_missing")
    if len(key) > KEY_MAX_LENGTH or any(char.isspace() or not char.isprintable() for char in key):
        raise OnboardingError("A key has no spaces or line breaks in it.", 422, "rpa_key_malformed")
    return key


def _not_a_platform() -> OnboardingError:
    return OnboardingError(
        "This address did not answer like an RPA platform.", 502, "rpa_response_invalid"
    )


def _client() -> httpx.AsyncClient:
    """A redirect is not followed: the key is for the address that was saved, not for wherever it points."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(15, connect=5), transport=transport, follow_redirects=False
    )


async def _read(client: httpx.AsyncClient, url: str, key: str, path: str) -> dict[str, Any]:
    """One read of the platform, answered with a JSON object or not taken for an answer at all."""
    start = trail.started()
    try:
        response = await client.get(
            f"{url}{path}", headers={KEY_HEADER: key, "Accept": "application/json"}
        )
    except httpx.HTTPError as exc:
        _unreached("GET", url, path, start, exc)
        raise OnboardingError(
            f"The RPA platform could not be reached: {type(exc).__name__}", 503, "rpa_unavailable"
        ) from exc
    _answered("GET", url, path, start, response.status_code)
    if response.status_code == 401:
        raise KeyRefused()
    if response.status_code == 503:
        # Its own way of saying that something it depends on is down just now.
        raise OnboardingError("The RPA platform cannot answer just now.", 503, "rpa_unavailable")
    if response.status_code != 200:
        raise _not_a_platform()
    try:
        body = response.json()
    except ValueError as exc:
        raise _not_a_platform() from exc
    if not isinstance(body, dict):
        raise _not_a_platform()
    return body


def _listed(body: dict[str, Any], name: str) -> list[dict[str, Any]]:
    """The list the platform keeps under `name`, of objects only."""
    items = body.get(name)
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise _not_a_platform()
    return items


async def read_identity(url: str, key: str) -> dict[str, Any]:
    """Ask the platform whether it accepts the key, and what it calls it.

    `key_name` is None when the platform does not check keys, or does not say
    which entry is this one.
    """
    async with _client() as client:
        body = await _read(client, url, key, "/api/admin/api-keys")
    keys = _listed(body, "keys")
    if not isinstance(body.get("auth_required"), bool):
        raise _not_a_platform()
    name = next((entry.get("name") for entry in keys if entry.get("current") is True), None)
    return {
        "key_name": name if isinstance(name, str) else None,
        "auth_required": body["auth_required"],
    }


# --- the systems accounts can be onboarded to ---------------------------------

#: The two flows that make a system one accounts can be onboarded to. The
#: platform has no mark for that, so the names are this app's convention.
LINK_FLOW = "get_auth_link"
CODE_FLOW = "submit_auth_code"
#: A session in one of these states takes calls: the platform has the system open.
_OPEN = {"ready", "busy", "recovering"}


def _version_with_both(summary: dict[str, Any]) -> str | None:
    """The version of a system that has both flows, or None when none has."""
    for version in summary.get("versions") or []:
        flows = version.get("flows") if isinstance(version, dict) else None
        if isinstance(flows, list) and LINK_FLOW in flows and CODE_FLOW in flows:
            name = version.get("version")
            if isinstance(name, str) and name:
                return name
    return None


def _one_type(schema: dict[str, Any]) -> dict[str, Any]:
    """The schema of a field that may also be left out: `X | None` is `X`."""
    choices = schema.get("anyOf")
    if isinstance(choices, list):
        real = [item for item in choices if isinstance(item, dict) and item.get("type") != "null"]
        if len(real) == 1:
            return {**schema, **real[0]}
    return schema


def _options(raw: Any) -> list[dict[str, Any]] | None:
    """Live choices from the platform, as value/label objects; None when unusable."""
    if not isinstance(raw, list):
        return None
    found: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, str):
            item = {"value": item, "label": item}
        if not isinstance(item, dict):
            continue
        value, label = item.get("value"), item.get("label")
        if not isinstance(value, str) or not isinstance(label, str):
            continue
        found.append({key: entry for key, entry in item.items() if isinstance(entry, str)})
    return found or None


def params_of(schema: Any, live: Any = None) -> tuple[list[dict[str, Any]], bool]:
    """The parameters a flow asks for, as fields a form can show, and whether all could be.

    Text, numbers, fixed enums, and live choices from the platform can be shown.
    Anything else (an object, a list, a yes-or-no, a secret) cannot yet: the
    second value is then False, and the system is not to be onboarded to with
    parameters missing.
    """
    if schema is None:
        return [], True
    if not isinstance(schema, dict) or not isinstance(schema.get("properties", {}), dict):
        return [], False
    named = schema.get("required")
    required: list[Any] = named if isinstance(named, list) else []
    choices = live if isinstance(live, dict) else {}
    fields, supported = [], True
    for key, raw in schema.get("properties", {}).items():
        field = _one_type(raw) if isinstance(raw, dict) else {}
        enum = field.get("enum")
        options = _options(choices.get(key))
        if options is not None:
            kind = "select"
        elif isinstance(enum, list) and enum and all(isinstance(item, str) for item in enum):
            kind = "select"
            options = [{"value": item, "label": item} for item in enum]
        elif field.get("type") == "string":
            kind, options = "text", None
        elif field.get("type") in {"integer", "number"}:
            kind, options = "number", None
        else:
            supported = False
            continue
        if field.get("secret") is True:
            # What is filled in is kept as typed; a secret has no place there.
            supported = False
            continue
        title, hint = field.get("title"), field.get("description")
        fields.append(
            {
                "key": key,
                "label": title if isinstance(title, str) and title else key,
                "type": kind,
                "required": key in required,
                "options": options,
                "hint": hint if isinstance(hint, str) and hint else None,
                "placeholder": (
                    field["placeholder"]
                    if isinstance(field.get("placeholder"), str) and field["placeholder"]
                    else None
                ),
            }
        )
    return fields, supported


async def read_systems(url: str, key: str) -> list[dict[str, Any]]:
    """The platform's systems that accounts can be onboarded to, as it has them now.

    A system is listed when it has both flows, is configured and enabled in
    the platform's system management with its plugin found, and keeps a
    standing session. `open` says whether the platform has it open: its session
    takes calls, for the version that has the flows. Opening and closing one is
    done on the platform, never from here.
    """
    async with _client() as client:
        plugins, configured, sessions = await asyncio.gather(
            _read(client, url, key, "/api/systems"),
            _read(client, url, key, "/api/admin/systems"),
            _read(client, url, key, "/api/sessions"),
        )
        versions = {
            item.get("system"): _version_with_both(item) for item in _listed(plugins, "systems")
        }
        running = {
            item.get("system"): item.get("version")
            for item in _listed(sessions, "sessions")
            if item.get("status") in _OPEN
        }
        found: list[dict[str, Any]] = []
        for entry in _listed(configured, "systems"):
            code, version = entry.get("code"), versions.get(entry.get("code"))
            usable = (
                entry.get("enabled") is True
                and entry.get("plugin_found") is True
                and entry.get("session_supported") is True
            )
            if not isinstance(code, str) or version is None or not usable:
                continue
            name = entry.get("name")
            found.append(
                {
                    "code": code,
                    "name": name if isinstance(name, str) and name.strip() else code,
                    "version": version,
                    "open": running.get(code) == version,
                }
            )
        details = await asyncio.gather(
            *(
                _read(
                    client,
                    url,
                    key,
                    f"/api/systems/{quote(item['code'], safe='')}/versions/"
                    f"{quote(item['version'], safe='')}/flows/{LINK_FLOW}",
                )
                for item in found
            )
        )
    for item, detail in zip(found, details, strict=True):
        item["params"], item["params_supported"] = params_of(
            detail.get("input_schema"), detail.get("options")
        )
        item["order_apply"] = _order_apply(detail.get("order"))
    return found


# --- onboarding: an order number, and the authorize link ----------------------

#: How long one call for a link may take: the platform lets a call wait two
#: minutes for its turn in the system's session, and the flow itself tries for
#: a link three times, half a minute each.
LINK_TIMEOUT = 300.0


class PlatformRefused(OnboardingError):
    """The platform answered, and would not: with its own code and its own words."""

    def __init__(self, code: str, message: str, status: int):
        super().__init__(message or code, 409, "rpa_platform_refused")
        self.platform_code = code
        self.platform_status = status


def _order_apply(order: Any) -> dict[str, str] | None:
    """What to send for an order number, as the flow's own guide gives it; None when it needs none."""
    apply = order.get("apply") if isinstance(order, dict) else None
    if not isinstance(apply, dict) or not apply:
        return None
    if not all(isinstance(k, str) and isinstance(v, str) for k, v in apply.items()):
        return None
    return dict(apply)


def params_for(system: dict[str, Any], values: dict[str, str]) -> dict[str, Any] | None:
    """What is filled in for a system, as its link flow takes it; None while it cannot be onboarded to.

    Empty values are left out, and a number is sent as one. None when a
    required parameter is empty, a number is not one, or the flow asks for
    something no form here can show.
    """
    if not system.get("params_supported", False):
        return None
    params: dict[str, Any] = {}
    for field in system.get("params") or []:
        value = str(values.get(field["key"], "")).strip()
        if not value:
            if field.get("required"):
                return None
            continue
        if field.get("type") == "number":
            try:
                params[field["key"]] = int(value) if value.lstrip("-").isdigit() else float(value)
            except ValueError:
                return None
        else:
            params[field["key"]] = value
    return params


async def _send(
    client: httpx.AsyncClient, url: str, key: str, path: str, body: dict[str, Any]
) -> dict[str, Any]:
    """One request that changes something on the platform, answered with a JSON object.

    Unlike a read, this asks the platform to do something, so an answer of its
    own that says no is kept as it is: `PlatformRefused`, with its code.
    """
    start = trail.started()
    try:
        response = await client.post(
            f"{url}{path}", json=body, headers={KEY_HEADER: key, "Accept": "application/json"}
        )
    except httpx.HTTPError as exc:
        _unreached("POST", url, path, start, exc)
        raise OnboardingError(
            f"The RPA platform could not be reached: {type(exc).__name__}", 503, "rpa_unavailable"
        ) from exc
    if response.status_code == 401:
        _answered("POST", url, path, start, 401)
        raise KeyRefused()
    try:
        answer = response.json()
    except ValueError as exc:
        _answered("POST", url, path, start, response.status_code, reason="not_json")
        raise _not_a_platform() from exc
    if not isinstance(answer, dict):
        _answered("POST", url, path, start, response.status_code, reason="not_an_object")
        raise _not_a_platform()
    if response.status_code in (200, 201, 202):
        _answered("POST", url, path, start, response.status_code)
        return answer
    error = answer.get("error")
    if isinstance(error, dict) and isinstance(error.get("code"), str) and error["code"]:
        message = error.get("message")
        _answered(
            "POST",
            url,
            path,
            start,
            response.status_code,
            platform_code=error["code"],
            platform_message=message if isinstance(message, str) else None,
        )
        raise PlatformRefused(
            error["code"], message if isinstance(message, str) else "", response.status_code
        )
    _answered("POST", url, path, start, response.status_code, reason="no_error_code")
    raise _not_a_platform()


def _answered(method: str, url: str, path: str, start: float, status: int, **fields: Any) -> None:
    """A request the platform answered, on the onboarding trail: never its body."""
    trail.log(
        None,
        "platform",
        "answered",
        method=method,
        url=f"{url}{path}",
        http_status=status,
        ms=trail.ms_since(start),
        **fields,
    )


def _unreached(method: str, url: str, path: str, start: float, exc: BaseException) -> None:
    trail.error(
        None,
        "platform",
        "unreached",
        exc,
        method=method,
        url=f"{url}{path}",
        ms=trail.ms_since(start),
    )


async def apply_order(url: str, key: str, apply: dict[str, str]) -> str:
    """Ask the platform for an order number, and return it."""
    async with _client() as client:
        answer = await _send(client, url, key, "/api/orders", apply)
    number = answer.get("order_no")
    if not isinstance(number, str) or not number:
        raise _not_a_platform()
    return number


async def get_auth_link(
    url: str, key: str, system: str, version: str, order_no: str | None, params: dict[str, Any]
) -> tuple[str, str | None]:
    """Ask a system for the authorize link of an order.

    ("link", the link) when it is this order's turn; ("queued", None) while
    another order is ahead, to be asked again with the same number; and
    ("settled", its status) for an order that already has its final result.
    The link is a one-time credential: it is returned and never logged.
    """
    body: dict[str, Any] = {"params": params, "mode": "sync"}
    if order_no is not None:
        body["order_no"] = order_no
    path = (
        f"/api/systems/{quote(system, safe='')}/versions/{quote(version, safe='')}"
        f"/flows/{LINK_FLOW}/execute"
    )
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(LINK_TIMEOUT, connect=5), transport=transport, follow_redirects=False
    )
    async with client:
        answer = await _send(client, url, key, path, body)
    result = answer.get("result")
    if not isinstance(result, dict):
        raise _not_a_platform()
    link = result.get("auth_link")
    if isinstance(link, str) and link:
        return "link", link
    status = result.get("status")
    if status == "queued":
        return "queued", None
    if isinstance(status, str) and status:
        return "settled", status
    raise _not_a_platform()


#: What an order comes to once the system was asked to create the account.
SETTLED = ("succeeded", "failed", "unknown")
#: An order the platform has handed to the system and has no result for yet.
COMMITTED = "maybe_committed"


async def submit_auth_code(
    url: str, key: str, system: str, version: str, order_no: str | None, code_state: str
) -> tuple[str, str | None]:
    """Hand a system the authorization code of an order's link, and return what came of it.

    ("succeeded", None) when the account was created; ("failed", why) when the
    system said it was not; ("unknown", why) when it gave no clear result,
    which is to be verified in the system itself. Anything short of that, such
    as a code that is not this link's, is `PlatformRefused`. The code is a
    credential: it is sent and never logged, and the call makes no task on the
    platform, which would keep it.
    """
    body: dict[str, Any] = {"params": {"code_state": code_state}, "mode": "sync"}
    if order_no is not None:
        body["order_no"] = order_no
    path = (
        f"/api/systems/{quote(system, safe='')}/versions/{quote(version, safe='')}"
        f"/flows/{CODE_FLOW}/execute"
    )
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(LINK_TIMEOUT, connect=5), transport=transport, follow_redirects=False
    )
    async with client:
        answer = await _send(client, url, key, path, body)
    result = answer.get("result")
    if not isinstance(result, dict) or result.get("status") not in SETTLED:
        raise _not_a_platform()
    status, reason = result["status"], result.get("reason")
    return status, reason if isinstance(reason, str) and reason else None


async def read_order(url: str, key: str, order_no: str) -> str:
    """Where an order stands on the platform, by its status."""
    async with _client() as client:
        answer = await _read(client, url, key, f"/api/orders/{quote(order_no, safe='')}")
    status = answer.get("status")
    if not isinstance(status, str) or not status:
        raise _not_a_platform()
    return status


async def put_client_log(url: str, key: str, log_id: str, body: bytes) -> tuple[int, str | None]:
    """Hand one onboarding's log to the platform, under the id the run has here.

    Returns the status and the platform's own error code; (0, None) when the
    platform could not be reached or did not answer in time. Never raises and
    writes nothing to the trail: an upload is not a step of an onboarding. The
    body goes as bytes, so that the request says its length, which the platform
    asks for.
    """
    try:
        async with _client() as client:
            response = await client.put(
                f"{url}/api/client-logs/{quote(log_id, safe='')}",
                content=body,
                headers={
                    KEY_HEADER: key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
    except Exception:  # noqa: BLE001 - whatever stood in the way, the log is tried again later
        return 0, None
    try:
        said = response.json()
    except ValueError:
        return response.status_code, None
    error = said.get("error") if isinstance(said, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    return response.status_code, code if isinstance(code, str) else None
