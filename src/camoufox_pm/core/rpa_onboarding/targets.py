"""The systems a row is onboarded to now, from the platform as it is this moment.

Ticked here, open on the platform, with everything they ask for filled in, and
not ones the account is on already. None at all when no connection is saved or
the platform cannot be read: the browser is opened all the same.
"""

from typing import Any

from ..onboarding import OnboardingError
from . import platform, scope, watch
from .store import RpaStore


async def targets_for(manager: Any, profile: Any) -> list[watch.Target]:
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
    picked, values = store.picked(), store.values()
    on = store.onboarded().get(scope.account_of(profile.id, profile.email), set())
    targets = []
    for item in found:
        params = platform.params_for(item, values.get(item["code"], {}))
        if (
            item["code"] in picked
            and item["open"]
            and item["code"] not in on
            and params is not None
        ):
            targets.append(
                watch.Target(
                    item["code"], item["name"], item["version"], item["order_apply"], params
                )
            )
    return targets
