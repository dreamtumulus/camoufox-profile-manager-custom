"""RPA onboarding: the connection to the RPA platform, its systems, and the scope.

The key is accepted, kept and used on the server; no response carries it. An
address and a key are saved only after the platform has accepted them, so a
typo or a refusal leaves what was saved as it was.

The systems are read from the platform each time they are asked for; none is
kept here. What is kept is which are ticked and what is filled in for each.
No route here opens or closes a system: that is done on the platform.

The configuration scope is this installation's own: one group, shared by every
system, and its profiles that have an email address. No route here onboards
an account yet, so the records, which are read here, are still to be written.

The page also opens and closes a browser for casual use: the bundled one, as
this computer is, on the system's own proxy settings, with nothing kept. It
belongs to no profile.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from camoufox_pm.api.access import record_audit, require_onboarding, visible_profile_ids
from camoufox_pm.api.dependencies import get_profile_manager, get_storage_manager
from camoufox_pm.api.models.rpa_onboarding import (
    ConnectionData,
    ConnectionRequest,
    ConnectionSavedData,
    FirefoxData,
    ParamsData,
    ParamsRequest,
    PickedData,
    PickedRequest,
    RecordData,
    RecordsData,
    ScopeData,
    ScopeGroup,
    ScopeRequest,
    ScopeRow,
    SystemData,
    SystemsData,
)
from camoufox_pm.api.principal import Principal
from camoufox_pm.core.onboarding import OnboardingError
from camoufox_pm.core.rpa_onboarding import firefox, platform, scope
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


async def _scope(store: RpaStore, groups: list[dict]) -> ScopeData:
    """The groups to choose from, and the profiles of the one that is chosen.

    The saved group counts while the caller can still choose it. When it is
    gone, or has no profile left that the caller may see, the first group
    stands in for it, and what is saved is left as it is.
    """
    ids = [group["id"] for group in groups]
    saved = store.scope()
    chosen = saved if saved in ids else (ids[0] if ids else None)
    rows = (
        await scope.list_rows(
            get_profile_manager(), chosen, await visible_profile_ids(), store.onboarded()
        )
        if chosen
        else []
    )
    return ScopeData(
        groups=[ScopeGroup(**group) for group in groups],
        group=chosen,
        rows=[ScopeRow(**row) for row in rows],
    )


@router.get(
    "/rpa-onboarding/scope",
    response_model=ScopeData,
    operation_id="read_rpa_onboarding_scope",
    summary="Read the configuration scope: the groups, and the chosen group's profiles.",
    description=(
        "Every group with a profile that has an email address, with how many it has, and "
        "the profiles of the chosen group that have one, newest first and not paginated. "
        "Each profile comes with where its own proxy came out when last checked and the "
        "systems its account is on already. Only profiles the caller may see count. "
        "`group` is the saved group, or the first one when none is saved or the saved one "
        "can no longer be chosen; null when there is none."
    ),
)
async def read_scope():
    groups = await scope.list_groups(get_profile_manager(), await visible_profile_ids())
    return await _scope(_store(), groups)


@router.put(
    "/rpa-onboarding/scope",
    response_model=ScopeData,
    operation_id="choose_rpa_onboarding_scope",
    summary="Choose the group that is the configuration scope.",
    description=(
        "One scope for every system, kept on this installation. Answers as reading the "
        "scope does, for the group just chosen. 404 `rpa_scope_unavailable` for a group "
        "that is gone or has no profile with an email address the caller may see; what "
        "was chosen before then stays."
    ),
)
async def choose_scope(request: ScopeRequest):
    groups = await scope.list_groups(get_profile_manager(), await visible_profile_ids())
    if request.group not in {group["id"] for group in groups}:
        raise OnboardingError(
            "This group has no profile with an email address", 404, "rpa_scope_unavailable"
        )
    store = _store()
    store.set_scope(request.group)
    return await _scope(store, groups)


@router.get(
    "/rpa-onboarding/records",
    response_model=RecordsData,
    operation_id="list_rpa_onboarding_records",
    summary="Read the onboarding records, newest first, a page at a time.",
    description=(
        "One record for each onboarding of one account to one system, whatever the system "
        "and the scope, with what the profile and the system were called then. `before` is "
        "the `id` of the last record of the page before; without it the newest are returned. "
        "`total` counts every record and `left` those older than this page's last. Only "
        "records of profiles the caller may see are returned or counted."
    ),
)
async def list_records(
    before: int | None = Query(None, ge=1, description="The id of the last record already read"),
    limit: int = Query(100, ge=1, le=100),
):
    rows, total, left = _store().records(await visible_profile_ids(), before, limit)
    return RecordsData(records=[RecordData(**row) for row in rows], total=total, left=left)


async def _firefox_closed_unasked(why: str) -> None:
    """Its window was closed by hand, or the application stopped: nobody's request, so the system's."""
    await get_storage_manager().append_audit(Principal("system"), "close_rpa_firefox", why)


def _firefox() -> firefox.Firefox:
    browser = firefox.of(get_profile_manager().data_dir)
    browser.on_closed_unasked = _firefox_closed_unasked
    return browser


@router.get(
    "/rpa-onboarding/firefox",
    response_model=FirefoxData,
    operation_id="read_rpa_onboarding_firefox",
    summary="Say whether the casual browser is open.",
    description=(
        "One browser for the whole installation, on the computer the server runs on. It is "
        "`closed` again once its last window has been closed by hand."
    ),
)
async def read_firefox():
    return FirefoxData(state=_firefox().state)


@router.post(
    "/rpa-onboarding/firefox/open",
    response_model=FirefoxData,
    operation_id="open_rpa_onboarding_firefox",
    summary="Open the casual browser.",
    description=(
        "Starts the bundled browser on an empty page: this computer's own screen and "
        "system, a maximized window, the system's proxy settings and no proxy of its own, "
        "and data that is removed when it closes. "
        "Answers `open` when it already is. 409 `rpa_firefox_not_installed` while the "
        "bundled browser is not installed, 503 `rpa_firefox_failed` when it does not start."
    ),
)
async def open_firefox():
    browser = _firefox()
    was = browser.state
    state = await browser.open()
    if was != "open":
        await record_audit("open_rpa_firefox", None)
    return FirefoxData(state=state)


@router.post(
    "/rpa-onboarding/firefox/close",
    response_model=FirefoxData,
    operation_id="close_rpa_onboarding_firefox",
    summary="Close the casual browser.",
    description=(
        "Closes it and removes its data, whoever opened it. Answers `closed` when it "
        "already is. 503 `rpa_firefox_not_closed` when its exit could not be confirmed. "
        "A closing no request asked for is audited too, as the system's: with "
        "`window_closed` when its window was closed by hand and `application_stopped` "
        "when the application stopped with it open."
    ),
)
async def close_firefox():
    browser = _firefox()
    was = browser.state
    state = await browser.close()
    if was != "closed":
        await record_audit("close_rpa_firefox", None)
    return FirefoxData(state=state)
