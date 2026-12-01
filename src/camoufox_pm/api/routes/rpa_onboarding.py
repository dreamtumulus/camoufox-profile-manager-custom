"""RPA onboarding: the connection to the RPA platform, its systems, and the scope.

The key is accepted, kept and used on the server; no response carries it. An
address and a key are saved only after the platform has accepted them, so a
typo or a refusal leaves what was saved as it was.

The systems are read from the platform each time they are asked for; none is
kept here. What is kept is which are ticked and what is filled in for each.
No route here opens or closes a system: that is done on the platform.

The configuration scope is this installation's own: one group, shared by every
system, and its profiles that have an email address.

Onboarding a row is built a step at a time. Its first step opens the row's own
browser, as Run on the profiles page opens it, on claude.ai. Its second watches
that browser: when a tab goes from the sign-in page to onboarding, an order
number and the authorize link are asked of the platform for each chosen
system, and the link is opened in a new tab. The third hands the code back and
writes a record. A failed or unknown result can be retried after the page the
retry itself opens has loaded `claude.ai/new`; a manual visit to that address
does not start it.

The page also opens and closes a browser for casual use: the bundled one, as
this computer is, on the system's own proxy settings, with nothing kept. It
belongs to no profile.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query
from loguru import logger

from camoufox_pm.api.access import (
    current_principal,
    is_admin,
    record_audit,
    require_onboarding,
    require_profile_access,
    visible_profile_ids,
)
from camoufox_pm.api.dependencies import get_profile_manager, get_storage_manager
from camoufox_pm.api.models.rpa_onboarding import (
    AutoData,
    ConnectionData,
    ConnectionRequest,
    ConnectionSavedData,
    FirefoxData,
    ParamsData,
    ParamsRequest,
    PickedData,
    PickedRequest,
    ProgressData,
    RecordData,
    RecordsData,
    RowOpenData,
    ScopeData,
    ScopeGroup,
    ScopeRequest,
    ScopeRow,
    SystemData,
    SystemProgress,
    SystemsData,
)
from camoufox_pm.api.principal import Principal
from camoufox_pm.core import onboarding_queue
from camoufox_pm.core.app_settings import authentik_password, automation_enabled, human_level
from camoufox_pm.core.leases import ProfileLocked
from camoufox_pm.core.onboarding import OnboardingError
from camoufox_pm.core.rpa_onboarding import firefox, platform, scope, trail, watch
from camoufox_pm.core.rpa_onboarding.store import RpaStore
from camoufox_pm.core.rpa_onboarding.targets import targets_for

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
    latest = (
        store.latest_results([(row["profile_id"], row["email"]) for row in rows]) if rows else {}
    )
    reasons = (
        store.latest_reasons([(row["profile_id"], row["email"]) for row in rows]) if rows else {}
    )
    for row in rows:
        row["last_results"] = latest.get(row["profile_id"], {})
        row["last_reasons"] = reasons.get(row["profile_id"], {})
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


#: Where the first step of onboarding sends a row's browser.
CLAUDE = "https://claude.ai"


async def _launch_row(profile_id: str) -> bool:
    """Make sure the row's browser runs; True when this call launched it.

    What stood in the way is said as a launch says it: to an administrator in
    the manager's own words, to anyone else without the details.
    """
    manager = get_profile_manager()
    if manager.browser_sessions.is_running(profile_id):
        return False
    try:
        await manager.launch_browser(profile_id, headless=False)
    except ProfileLocked as exc:
        raise OnboardingError(
            str(exc) if is_admin() else "Profile operation failed", 409, "rpa_browser_locked"
        ) from exc
    except ValueError as exc:
        raise OnboardingError(
            str(exc) if is_admin() else "Profile operation failed", 404, "rpa_row_unavailable"
        ) from exc
    except Exception as exc:
        logger.error(f"Failed to open the browser to onboard profile {profile_id}: {exc}")
        raise OnboardingError(
            str(exc) if is_admin() else "Profile operation failed", 500, "rpa_browser_failed"
        ) from exc
    return True


@router.post(
    "/rpa-onboarding/rows/{profile_id}/open",
    response_model=RowOpenData,
    operation_id="open_rpa_onboarding_row",
    summary="Onboarding, step one: open the row's browser on claude.ai.",
    description=(
        "Starts the browser of this profile as launching the profile does, with its own "
        "data, proxy and pinned fingerprint, and sends it to claude.ai. A browser already "
        "running for the profile is used as it is: a tab it has on claude.ai is brought to "
        "the front, and one is opened only when it has none. With automation on in "
        "Settings, the profile's address is entered on a sign-in page that was just "
        "opened, as after a launch. The browser is then watched for the systems that are "
        "ticked, open on the platform and not yet onboarded (`systems`): each time one of "
        "its tabs goes from claude.ai/login to claude.ai/onboarding, an order number and "
        "the authorize link are asked of the platform for each in turn and the link is "
        "opened in a new tab; `GET /rpa-onboarding/progress` says how far that has come. "
        "A system that failed is gone through again by calling this once more while a tab "
        "is on the onboarding page. Needs the right "
        "to launch the profile. 409 `rpa_row_unavailable` for a profile that is in no "
        "group or has no email address, 409 `rpa_browser_locked` when another instance "
        "has the profile open, 500 `rpa_browser_failed` when the browser does not start."
    ),
)
async def open_row(profile_id: str):
    await require_profile_access(profile_id, "launch")
    manager = get_profile_manager()
    profile = await manager.get_profile(profile_id)
    if profile is None or profile.deleted_at is not None or not profile.email or not profile.group:
        raise OnboardingError(
            "Only a profile in a group with an email address can be onboarded",
            409,
            "rpa_row_unavailable",
        )
    # With automation on, the sign-in after Claude's SSO is done with the shared
    # Authentik password. Missing, it is said before any browser is opened.
    trail.begin(profile_id, profile.name, profile.email, "onboard")
    automated = automation_enabled(manager.storage)
    sso_password = authentik_password(manager.storage) if automated else None
    trail.log(
        profile_id,
        "press",
        "pressed",
        automation=automated,
        sso_password_saved=bool(sso_password),
        human_level=human_level(manager.storage),
    )
    if automated and not sso_password:
        trail.log(
            profile_id, "press", "refused", level="WARNING", reason="rpa_sso_password_missing"
        )
        raise OnboardingError(
            "Set the Authentik password in Settings first",
            409,
            "rpa_sso_password_missing",
        )
    # The systems are settled now, at the press, so that the moment the browser
    # comes to onboarding nothing stands between it and the link but the two calls.
    start = trail.started()
    with trail.acting(profile_id):
        targets = await _targets(profile)
    trail.log(
        profile_id,
        "press",
        "systems_chosen",
        ms=trail.ms_since(start),
        systems=[_described(target) for target in targets],
    )
    launched = await _launch_logged(profile_id)
    was_running = not launched
    sessions = manager.browser_sessions
    # Watched before the page is opened, so that no address it passes is missed.
    onboarding = watch.of(manager)
    watching = (
        onboarding.watch(profile_id, profile.email, targets, current_principal(), profile.name)
        if targets
        else None
    )
    # A system that failed is gone through again at once when the browser is on
    # the onboarding page already; nothing is brought to the front or opened then.
    retried = watching is not None and was_running and onboarding.retry(watching)
    if watching is None:
        trail.log(
            profile_id, "watch", "not_watched", reason="no_systems" if not targets else "no_browser"
        )
    elif retried:
        trail.log(profile_id, "watch", "failed_systems_again", url=CLAUDE)
    # A tab it already has on the site is shown as it is; otherwise the page is
    # opened, and only then may the address be entered on it.
    shown = False
    if not retried:
        shown = was_running and await sessions.show_site(profile_id, CLAUDE)
    if shown:
        trail.log(profile_id, "start_page", "existing_tab_shown", url=CLAUDE)
    if not retried and not shown:
        email = profile.email if automated else None
        trail.log(profile_id, "start_page", "opening", url=CLAUDE, fill_email=email is not None)
        # The page's sign-in runs in a task of its own, which writes to this row's trail.
        with trail.acting(profile_id):
            sessions.open_start_page(
                profile_id,
                CLAUDE,
                email=email,
                sso_password=sso_password,
                human_level=human_level(manager.storage),
            )
    await record_audit("open_rpa_row", profile_id)
    return RowOpenData(
        profile_id=profile_id,
        browser="already_running" if was_running else "launched",
        url=CLAUDE,
        systems=[target.code for target in targets],
    )


@router.post(
    "/rpa-onboarding/rows/{profile_id}/retry",
    response_model=RowOpenData,
    operation_id="retry_rpa_onboarding_row",
    summary="Retry the systems of a failed row: load claude.ai/new, then take new orders.",
    description=(
        "For a row whose newest record says a chosen system failed or gave no clear result, "
        "opens the row's own browser on claude.ai/new and waits for that page to load. "
        "Only that page, navigated by this call, counts: a manual visit, another tab or a "
        "page that was already there is not accepted; neither is a page that does not "
        "reach claude.ai/new in time. A sign-in redirect is waited on for up to ten "
        "minutes. Nothing is asked of the platform before the page has loaded; then a new "
        "order and authorize link are taken for the failed systems and opened in a new tab. "
        "`GET /rpa-onboarding/progress` says how far that has come. Needs the right to "
        "launch the profile. 409 `rpa_retry_not_available` when no chosen system has a "
        "failed or unknown record, 409 `rpa_retry_busy` while another round is under way, "
        "and the launch errors of step one."
    ),
)
async def retry_row(profile_id: str):
    await require_profile_access(profile_id, "launch")
    manager = get_profile_manager()
    profile = await manager.get_profile(profile_id)
    if profile is None or profile.deleted_at is not None or not profile.email or not profile.group:
        raise OnboardingError(
            "Only a profile in a group with an email address can be onboarded",
            409,
            "rpa_row_unavailable",
        )
    trail.begin(profile_id, profile.name, profile.email, "retry")
    trail.log(profile_id, "press", "pressed")
    start = trail.started()
    with trail.acting(profile_id):
        targets = await _targets(profile)
    latest = _store().latest_results([(profile.id, profile.email)]).get(profile.id, {})
    failed = [target for target in targets if latest.get(target.code) in ("failed", "unknown")]
    trail.log(
        profile_id,
        "press",
        "systems_chosen",
        ms=trail.ms_since(start),
        systems=[_described(target) for target in failed],
        latest=latest,
    )
    if not failed:
        trail.log(profile_id, "press", "refused", level="WARNING", reason="rpa_retry_not_available")
        raise OnboardingError(
            "This row has no failed or unknown system to retry", 409, "rpa_retry_not_available"
        )
    launched = await _launch_logged(profile_id)
    onboarding = watch.of(manager)
    watching = onboarding.watch(
        profile_id, profile.email, failed, current_principal(), profile.name
    )
    if watching is None:
        trail.log(profile_id, "press", "refused", level="WARNING", reason="rpa_browser_gone")
        raise OnboardingError("The browser is gone", 409, "rpa_browser_gone")
    if not onboarding.retry_now(watching):
        trail.log(profile_id, "press", "refused", level="WARNING", reason="rpa_retry_busy")
        raise OnboardingError("This row is already being retried", 409, "rpa_retry_busy")
    await record_audit("retry_rpa_row", profile_id)
    return RowOpenData(
        profile_id=profile_id,
        browser="launched" if launched else "already_running",
        url=watch.NEW_URL,
        systems=[target.code for target in failed],
    )


async def _launch_logged(profile_id: str) -> bool:
    """`_launch_row`, written to the onboarding trail: how long, and what stood in the way."""
    start = trail.started()
    try:
        launched = await _launch_row(profile_id)
    except OnboardingError as exc:
        trail.log(
            profile_id,
            "launch",
            "failed",
            level="ERROR",
            ms=trail.ms_since(start),
            reason=exc.code,
            error=type(exc.__cause__).__name__ if exc.__cause__ else None,
            trace=trail.locations(exc.__cause__) if exc.__cause__ else None,
        )
        raise
    session = get_profile_manager().browser_sessions.active_sessions.get(profile_id)
    trail.log(
        profile_id,
        "launch",
        "launched" if launched else "already_running",
        ms=trail.ms_since(start),
        pid=getattr(session, "process_id", None),
    )
    return launched


def _described(target: watch.Target) -> dict[str, object]:
    """A system as the trail writes it: which, which version, whether it takes an order number."""
    return {
        "code": target.code,
        "name": target.name,
        "version": target.version,
        "order": target.order_apply is not None,
        "params": sorted(target.params),
    }


async def _targets(profile) -> list[watch.Target]:
    """The systems to onboard this row to now, as the platform has them at this moment."""
    return await targets_for(get_profile_manager(), profile)


@router.get(
    "/rpa-onboarding/progress",
    response_model=ProgressData,
    operation_id="read_rpa_onboarding_progress",
    summary="How far the rows being onboarded have come.",
    description=(
        "For every row whose browser is watched since Onboard was pressed on it, and every "
        "system that press was for: `waiting` for the browser to go from the sign-in page "
        "to onboarding, `applying` for an order number, `fetching` the authorize link, "
        "`queued` behind another order, `opened` once the link is open in a tab of the "
        "browser, or `failed` with `reason`. A row whose browser was closed is no longer "
        "reported. Kept in memory: nothing is watched after a restart. Only rows of "
        "profiles the caller may see."
    ),
)
async def read_progress():
    allowed = await visible_profile_ids()
    rows = watch.of(get_profile_manager()).progress()
    return ProgressData(
        rows={
            profile_id: {
                code: SystemProgress(
                    state=progress.state,
                    reason=progress.reason,
                    message=progress.message,
                    order_no=progress.order_no,
                )
                for code, progress in systems.items()
            }
            for profile_id, systems in rows.items()
            if allowed is None or profile_id in allowed
        }
    )


@router.post(
    "/rpa-onboarding/auto",
    response_model=AutoData,
    operation_id="start_rpa_auto_onboarding",
    summary="Onboard the group's rows one after another.",
    description=(
        "Starts the auto-onboarding queue for the profiles of the chosen scope: one row "
        "at a time, its own browser, human-like sign-in, then the authorize link and code. "
        "A failed row is skipped; pausing takes effect between rows; stopping closes the "
        "row that is running. Needs automation on (409 `rpa_automation_off`), a saved "
        "connection the platform answers (409 `rpa_connection_missing`/`rpa_key_refused`/"
        "`rpa_systems_unreadable`), no queue already running (409 `rpa_auto_busy`), and at "
        "least one row (409 `rpa_no_rows`)."
    ),
)
async def start_auto():
    await require_onboarding()
    manager = get_profile_manager()
    store = _store()
    if not automation_enabled(manager.storage):
        raise OnboardingError("Automation is off", 409, "rpa_automation_off")
    credentials = store.credentials()
    if credentials is None:
        raise OnboardingError("No connection is saved", 409, "rpa_connection_missing")
    try:
        await platform.read_systems(*credentials)
    except platform.KeyRefused as exc:
        raise OnboardingError("The platform refused the key", 409, "rpa_key_refused") from exc
    except OnboardingError as exc:
        raise OnboardingError(
            "The systems could not be read", 409, "rpa_systems_unreadable"
        ) from exc
    groups = await scope.list_groups(manager, await visible_profile_ids())
    data = await _scope(store, groups)
    rows = [(row.profile_id, row.email) for row in data.rows]
    try:
        started = await onboarding_queue.of(manager).start(rows, data.group or "")
    except onboarding_queue.QueueError as exc:
        raise OnboardingError(str(exc), exc.status, exc.code) from exc
    await record_audit("start_rpa_auto", None)
    return AutoData(**started)


@router.get(
    "/rpa-onboarding/auto",
    response_model=AutoData,
    operation_id="read_rpa_auto_onboarding",
    summary="How far the auto-onboarding queue has come.",
    description=(
        "The run, its rows and where each one is: `queued`, `running`, `done`, `failed`, "
        "`timeout`, `interrupted` or `skipped`. A run that was going when the service "
        "restarted is marked `interrupted` and continued from the next row."
    ),
)
async def read_auto():
    await require_onboarding()
    return AutoData(**onboarding_queue.of(get_profile_manager()).status())


@router.post(
    "/rpa-onboarding/auto/pause",
    response_model=AutoData,
    operation_id="pause_rpa_auto_onboarding",
    summary="Pause the auto-onboarding queue between rows.",
)
async def pause_auto():
    await require_onboarding()
    try:
        paused = await onboarding_queue.of(get_profile_manager()).pause()
    except onboarding_queue.QueueError as exc:
        raise OnboardingError(str(exc), exc.status, exc.code) from exc
    await record_audit("pause_rpa_auto", None)
    return AutoData(**paused)


@router.post(
    "/rpa-onboarding/auto/resume",
    response_model=AutoData,
    operation_id="resume_rpa_auto_onboarding",
    summary="Continue a paused auto-onboarding queue.",
    description="Refused with 409 `rpa_automation_off` while automation is off.",
)
async def resume_auto():
    await require_onboarding()
    try:
        resumed = await onboarding_queue.of(get_profile_manager()).resume()
    except onboarding_queue.QueueError as exc:
        raise OnboardingError(str(exc), exc.status, exc.code) from exc
    await record_audit("resume_rpa_auto", None)
    return AutoData(**resumed)


@router.post(
    "/rpa-onboarding/auto/stop",
    response_model=AutoData,
    operation_id="stop_rpa_auto_onboarding",
    summary="Stop the auto-onboarding queue and close the row that is running.",
)
async def stop_auto():
    await require_onboarding()
    stopped = await onboarding_queue.of(get_profile_manager()).stop()
    await record_audit("stop_rpa_auto", None)
    return AutoData(**stopped)
