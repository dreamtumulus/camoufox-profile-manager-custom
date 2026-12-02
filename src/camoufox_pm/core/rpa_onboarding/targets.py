"""The systems a row is onboarded to now, from the platform as it is this moment.

Ticked here, open on the platform, with everything they ask for filled in, and
not ones the account is on already. None at all when no connection is saved or
the platform cannot be read: the browser is opened all the same.
"""

from typing import Any

from ..onboarding import OnboardingError
from . import platform, scope, watch
from .store import RpaStore


async def targets_for(manager: Any, account: Any) -> list[watch.Target]:
    store = RpaStore(manager.storage)
    credentials = store.credentials()
    if credentials is None:
        return []
    try:
        found = await platform.read_systems(*credentials)
    except platform.KeyRefused:
        store.refused()
        return []
    except OnboardingError:
        return []
    on = store.onboarded().get(scope.account_of(account.id, account.email), set())
    return [
        watch.Target(item["code"], item["name"], item["version"], item["order_apply"], params)
        for item, params in _wanted(store, found)
        if item["code"] not in on
    ]


def _wanted(store: RpaStore, found: list[dict[str, Any]]) -> list[tuple[dict[str, Any], Any]]:
    """The systems a press onboards to now, each with what is sent for it.

    Ticked here, open on the platform, and with everything they ask for filled in.
    """
    picked, values = store.picked(), store.values()
    wanted = []
    for item in found:
        params = platform.params_for(item, values.get(item["code"], {}))
        if item["code"] in picked and item["open"] and params is not None:
            wanted.append((item, params))
    return wanted


def still_to_onboard(
    store: RpaStore, found: list[dict[str, Any]], rows: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """Of these rows, the ones not yet on every system a press would onboard them to.

    `found` is what the platform has just said of its systems. A row that is
    on all of them already has nothing left to be done and is left out, so a
    queue is made of the accounts there is work for. When a press would
    onboard to no system at all (none ticked, none open, a value missing)
    there is nothing to tell the rows apart by: all are kept, and each says
    so itself when its turn comes.
    """
    codes = {item["code"] for item, _ in _wanted(store, found)}
    if not codes:
        return list(rows)
    on = store.onboarded()
    return [
        (row_id, email)
        for row_id, email in rows
        if not codes <= on.get(scope.account_of(row_id, email), set())
    ]
