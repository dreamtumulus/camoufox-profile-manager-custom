"""The RPA platform as this app reaches it: so far, whether it accepts a key.

The platform takes a key in the `X-API-Key` header and nowhere else. Its keys
have no roles, so the one question asked here, the list of its keys, is also
how the key learns its own name: the entry marked `current` is the key the
request was made with. A platform that was started without an initial key
does not check keys at all; it then says so, and no entry is current.
"""

from typing import Any
from urllib.parse import urlsplit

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


async def read_identity(url: str, key: str) -> dict[str, Any]:
    """Ask the platform whether it accepts the key, and what it calls it.

    `key_name` is None when the platform does not check keys, or does not say
    which entry is this one. A redirect is not followed: the key is for the
    address that was typed, not for wherever that address points.
    """
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(15, connect=5), transport=transport, follow_redirects=False
        ) as client:
            response = await client.get(
                f"{url}/api/admin/api-keys", headers={KEY_HEADER: key, "Accept": "application/json"}
            )
    except httpx.HTTPError as exc:
        raise OnboardingError(
            f"The RPA platform could not be reached: {type(exc).__name__}", 503, "rpa_unavailable"
        ) from exc
    if response.status_code == 401:
        raise KeyRefused()
    if response.status_code == 503:
        # Its own way of saying that it cannot look keys up just now.
        raise OnboardingError(
            "The RPA platform cannot check keys just now.", 503, "rpa_unavailable"
        )
    if response.status_code != 200:
        raise _not_a_platform()
    try:
        body = response.json()
    except ValueError as exc:
        raise _not_a_platform() from exc
    keys = body.get("keys") if isinstance(body, dict) else None
    if not isinstance(keys, list) or not isinstance(body.get("auth_required"), bool):
        raise _not_a_platform()
    name = next(
        (
            entry.get("name")
            for entry in keys
            if isinstance(entry, dict) and entry.get("current") is True
        ),
        None,
    )
    return {
        "key_name": name if isinstance(name, str) else None,
        "auth_required": body["auth_required"],
    }
