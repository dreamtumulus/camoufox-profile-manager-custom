"""RPA onboarding: the connection to the RPA platform.

The key is accepted, kept and used on the server; no response carries it. An
address and a key are saved only after the platform has accepted them, so a
typo or a refusal leaves what was saved as it was.
"""

from fastapi import APIRouter, Depends

from camoufox_pm.api.access import record_audit, require_onboarding
from camoufox_pm.api.dependencies import get_storage_manager
from camoufox_pm.api.models.rpa_onboarding import (
    ConnectionData,
    ConnectionRequest,
    ConnectionSavedData,
)
from camoufox_pm.core.onboarding import OnboardingError
from camoufox_pm.core.rpa_onboarding import platform
from camoufox_pm.core.rpa_onboarding.store import RpaStore

# Administrators and operators, as for the page itself; a viewer has no business with the key.
router = APIRouter(dependencies=[Depends(require_onboarding)])


def _store() -> RpaStore:
    return RpaStore(get_storage_manager())


def _connection(store: RpaStore) -> ConnectionData:
    saved = store.saved()
    if saved is None:
        return ConnectionData(saved=False, url=platform.DEFAULT_URL)
    return ConnectionData(
        saved=True,
        url=saved.url,
        preview=saved.preview,
        key_name=saved.key_name,
        read_at=saved.read_at,
        refused=saved.refused_at is not None,
        refused_at=saved.refused_at,
        encrypted=saved.encrypted,
    )


@router.get(
    "/rpa-onboarding/connection",
    response_model=ConnectionData,
    operation_id="get_rpa_onboarding_connection",
    summary="Report the saved RPA platform address and key.",
    description=(
        "Whether an address and a key are saved, the address, and the key's masked preview. "
        "Never the key. Reports what was last learned; the platform is not asked."
    ),
)
async def get_connection():
    return _connection(_store())


@router.put(
    "/rpa-onboarding/connection",
    response_model=ConnectionSavedData,
    operation_id="save_rpa_onboarding_connection",
    summary="Save or replace the RPA platform address and key.",
    description=(
        "The address is the platform's origin alone, and must use HTTPS unless the platform "
        "is on this computer (422 `rpa_url_invalid`, `rpa_https_required`). The key is then "
        "shown to the platform, and both are saved only if the platform accepts it: a "
        "refused key is 409 `rpa_key_refused`, a platform that cannot be reached 503 "
        "`rpa_unavailable`, and an address that does not answer like the platform 502 "
        "`rpa_response_invalid`. In each of these what was saved before stays as it was."
    ),
)
async def save_connection(request: ConnectionRequest):
    url = platform.clean_address(request.url)
    key = platform.clean_key(request.key)
    identity = await platform.read_identity(url, key)
    store = _store()
    replaced = store.saved() is not None
    store.save(url, key, identity["key_name"])
    await record_audit("replace_rpa_connection" if replaced else "save_rpa_connection", None)
    return ConnectionSavedData(connection=_connection(store), replaced=replaced)


@router.post(
    "/rpa-onboarding/connection/refresh",
    response_model=ConnectionData,
    operation_id="refresh_rpa_onboarding_connection",
    summary="Ask the RPA platform whether it still accepts the saved key.",
    description=(
        "A key the platform no longer accepts stays saved and is reported as `refused`, to "
        "be replaced; one it accepts again is no longer refused. 409 "
        "`rpa_connection_missing` when nothing is saved. When the platform cannot be "
        "reached (503) or does not answer like itself (502), nothing changes."
    ),
)
async def refresh_connection():
    store = _store()
    credentials = store.credentials()
    if credentials is None:
        raise OnboardingError("Save an address and a key first", 409, "rpa_connection_missing")
    try:
        identity = await platform.read_identity(*credentials)
    except platform.KeyRefused:
        store.refused()
    else:
        store.accepted(identity["key_name"])
    return _connection(store)
