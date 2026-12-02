"""The account library: accounts kept in one table of their own.

An account is an email, a proxy and a fingerprint. Accounts are added by a
submission: its proxies are checked first (`POST /account-library/checks`), a
failing one up to three rounds, and the page asks how the check stands until
every proxy has its result; then the accounts are added with what the check
found (`POST …/checks/{id}/add`). A submission is kept in memory only.

No response carries a proxy's password or a fingerprint. No route here opens a
browser: RPA onboarding does.
"""

from fastapi import APIRouter, Depends, Response

from camoufox_pm.api.access import record_audit, require_onboarding
from camoufox_pm.api.dependencies import get_profile_manager
from camoufox_pm.api.errors import ApiError
from camoufox_pm.api.models.account_library import (
    AccountsData,
    CheckData,
    CheckRequest,
    DeleteData,
    DeleteRequest,
)
from camoufox_pm.core.account_library import AccountLibrary, LibraryError, read_options

# Administrators and operators, as the page is: those who onboard the accounts
# also add and delete them. A proxy's credentials are pasted here and never
# read back.
router = APIRouter(dependencies=[Depends(require_onboarding)])


def _library() -> AccountLibrary:
    return AccountLibrary(get_profile_manager())


def _refused(error: LibraryError) -> ApiError:
    return ApiError(error.status, error.message, code=error.code)


@router.get(
    "/account-library",
    response_model=AccountsData,
    operation_id="list_account_library",
    summary="List the accounts of the account library.",
    description=(
        "Every account in the order it was added, with its group, its proxy as "
        "`scheme://host:port`, what the proxy's last check came to, and the options it was "
        "added with. Never a proxy's user name or password, and never a fingerprint."
    ),
)
async def list_accounts(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return {"accounts": _library().list()}


@router.post(
    "/account-library/checks",
    response_model=CheckData,
    operation_id="start_account_library_check",
    summary="Check the proxies of a submission before its accounts are added.",
    description=(
        "Takes a group, the emails and the proxies, one a line, and the options every account "
        "gets. Proxies left empty use the ones the group's accounts have, each checked again, "
        "the rotation going on after the one given last; pasted proxies are the only ones "
        "used, from the first. Every distinct proxy is checked at the same time; one that "
        "fails is checked again, three rounds in all, five seconds apart. What a check finds "
        "is also written to the group's accounts that already use the proxy. Answers at once "
        "with the submission in stage `checking`; ask `GET …/checks/{id}` until it is "
        "`checked`. 422 `account_group_invalid`, `account_lines_invalid`, "
        "`account_options_invalid`, `account_proxies_missing` (a new group without proxies); "
        "409 `account_browser_missing` when no fingerprint could be generated."
    ),
)
async def start_check(request: CheckRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    library = _library()
    try:
        options = read_options(**request.options.model_dump())
        submission = library.start_check(request.group, request.emails, request.proxies, options)
    except LibraryError as exc:
        raise _refused(exc) from None
    return library.snapshot(submission)


@router.get(
    "/account-library/checks/{check_id}",
    response_model=CheckData,
    operation_id="get_account_library_check",
    summary="Report how a submission stands.",
    description=(
        "Each proxy with its state, the round it is on and its result; each email with why it "
        "cannot be added or, once every proxy has its result, the proxy it gets. The emails "
        "that can be added take the proxies that passed, in order, beginning again when they "
        "run out. 404 `account_check_not_found` once the submission is forgotten."
    ),
)
async def get_check(check_id: str, response: Response):
    response.headers["Cache-Control"] = "no-store"
    library = _library()
    try:
        return library.snapshot(library.get(check_id))
    except LibraryError as exc:
        raise _refused(exc) from None


@router.post(
    "/account-library/checks/{check_id}/add",
    response_model=CheckData,
    operation_id="add_account_library_accounts",
    summary="Add the accounts of a checked submission.",
    description=(
        "Each email that can be added gets its proxy, a fingerprint generated and resolved "
        "now, a folder for its browser data, and a row. Answers at once in stage `adding`; "
        "ask `GET …/checks/{id}` until it is `done`. 409 `account_check_not_ready` while the "
        "proxies are being checked or when it was added already, `account_nothing_to_add` "
        "when no email can be added."
    ),
)
async def add_accounts(check_id: str, response: Response):
    response.headers["Cache-Control"] = "no-store"
    library = _library()
    try:
        submission = library.get(check_id)
        library.start_add(submission)
    except LibraryError as exc:
        raise _refused(exc) from None
    await record_audit("account_library_add", submission.group)
    return library.snapshot(submission)


@router.delete(
    "/account-library/checks/{check_id}",
    status_code=204,
    operation_id="discard_account_library_check",
    summary="Forget a submission whose page was left.",
    description=(
        "Stops its checks. What they already wrote to the group's accounts stays. 409 "
        "`account_check_adding` while its accounts are being added."
    ),
)
async def discard_check(check_id: str):
    try:
        _library().discard(check_id)
    except LibraryError as exc:
        raise _refused(exc) from None
    return Response(status_code=204)


@router.post(
    "/account-library/delete",
    response_model=DeleteData,
    operation_id="delete_account_library_accounts",
    summary="Delete accounts and their browser data.",
    description=(
        "Cannot be undone. An account whose browser RPA onboarding has open is skipped as "
        "`busy`; one that is no longer there as `not_found`."
    ),
)
async def delete_accounts(request: DeleteRequest):
    result = await _library().delete(request.ids)
    for account_id in result["deleted"]:
        await record_audit("account_library_delete", account_id)
    return result
