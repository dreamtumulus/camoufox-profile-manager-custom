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
    try:
        response = await client.get(
            f"{url}{path}", headers={KEY_HEADER: key, "Accept": "application/json"}
        )
    except httpx.HTTPError as exc:
        raise OnboardingError(
            f"The RPA platform could not be reached: {type(exc).__name__}", 503, "rpa_unavailable"
        ) from exc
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


def params_of(schema: Any) -> tuple[list[dict[str, Any]], bool]:
    """The parameters a flow asks for, as fields a form can show, and whether all could be.

    Text, numbers, and a choice among fixed strings can be shown. Anything
    else (an object, a list, a yes-or-no, a secret) cannot yet: the second
    value is then False, and the system is not to be onboarded to with
    parameters missing.
    """
    if schema is None:
        return [], True
    if not isinstance(schema, dict) or not isinstance(schema.get("properties", {}), dict):
        return [], False
    named = schema.get("required")
    required: list[Any] = named if isinstance(named, list) else []
    fields, supported = [], True
    for key, raw in schema.get("properties", {}).items():
        field = _one_type(raw) if isinstance(raw, dict) else {}
        options = field.get("enum")
        if isinstance(options, list) and options and all(isinstance(item, str) for item in options):
            kind = "select"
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
        item["params"], item["params_supported"] = params_of(detail.get("input_schema"))
    return found
