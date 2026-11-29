"""RPA onboarding: the connection to the RPA platform, and its systems.

The key is accepted, kept and used on the server; no response carries it. An
address and a key are saved only after the platform has accepted them, so a
typo or a refusal leaves what was saved as it was.

The systems are read from the platform each time they are asked for; none is
kept here. What is kept is which are ticked and what is filled in for each.
No route here opens or closes a system: that is done on the platform.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path

from camoufox_pm.api.access import record_audit, require_onboarding
from camoufox_pm.api.dependencies import get_storage_manager
from camoufox_pm.api.models.rpa_onboarding import (
    ConnectionData,
    ConnectionRequest,
    ConnectionSavedData,
    ParamsData,
    ParamsRequest,
    PickedData,
    PickedRequest,
    SystemData,
    SystemsData,
)
from camoufox_pm.core.onboarding import OnboardingError
from camoufox_pm.core.rpa_onboarding import platform
from camoufox_pm.core.rpa_onboarding.store import RpaStore

# A system's code as the platform's system management holds it to.
SystemCode = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
PARAM_KEY_MAX, PARAM_VALUE_MAX = 100, 2000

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


@router.get(
    "/rpa-onboarding/systems",
    response_model=SystemsData,
    operation_id="list_rpa_onboarding_systems",
    summary="Read the RPA platform's systems that accounts can be onboarded to.",
    description=(
        "Asks the platform anew each time. A system is listed when it has the two "
        "onboarding flows (`get_auth_link`, `submit_auth_code`), is configured and enabled "
        "on the platform, and keeps a standing session; `open` says whether the platform "
        "has it open now. With each come whether it is ticked on this installation and "
        "what is filled in for it. When the platform refuses the saved key, cannot be "
        "reached, or does not answer like itself, `systems` is empty and `problem` says "
        "which; a refusal is also noted on `connection`. 409 `rpa_connection_missing` when "
        "no address and key are saved."
    ),
)
async def list_systems():
    store = _store()
    credentials = store.credentials()
    if credentials is None:
        raise OnboardingError("Save an address and a key first", 409, "rpa_connection_missing")
    try:
        found = await platform.read_systems(*credentials)
    except platform.KeyRefused as exc:
        store.refused()
        return SystemsData(connection=_connection(store), systems=[], problem=exc.code)
    except OnboardingError as exc:
        return SystemsData(connection=_connection(store), systems=[], problem=exc.code)
    saved = store.saved()
    if saved is not None and saved.refused_at is not None:
        # It answered for this key, so it accepts it again.
        store.accepted(saved.key_name)
    picked, values = store.picked(), store.values()
    return SystemsData(
        connection=_connection(store),
        systems=[
            SystemData(**item, picked=item["code"] in picked, values=values.get(item["code"], {}))
            for item in found
        ],
    )


@router.put(
    "/rpa-onboarding/systems/{code}/picked",
    response_model=PickedData,
    operation_id="pick_rpa_onboarding_system",
    summary="Tick or untick a system to onboard to.",
    description=(
        "Kept on this installation. The platform is not asked: a tick is kept while the "
        "platform has the system closed or away, and counts again when it is back."
    ),
)
async def set_picked(code: SystemCode, request: PickedRequest):
    _store().set_picked(code, request.picked)
    return PickedData(code=code, picked=request.picked)


@router.put(
    "/rpa-onboarding/systems/{code}/params",
    response_model=ParamsData,
    operation_id="save_rpa_onboarding_system_params",
    summary="Save what is filled in for a system.",
    description=(
        "Takes the place of what was saved for this system. Saved as filled in, finished "
        "or not: whether a required one is still missing is judged when an account is "
        "onboarded. 422 `rpa_params_invalid` for a name or a value that is too long."
    ),
)
async def save_params(code: SystemCode, request: ParamsRequest):
    for name, value in request.values.items():
        if not name or len(name) > PARAM_KEY_MAX or len(value) > PARAM_VALUE_MAX:
            raise OnboardingError("A parameter is too long to keep", 422, "rpa_params_invalid")
    _store().save_values(code, request.values)
    return ParamsData(code=code, values=request.values)
