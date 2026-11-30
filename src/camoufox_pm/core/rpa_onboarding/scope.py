"""The configuration scope of RPA onboarding: one group, shared by every system.

A group's profiles that have an email address are the accounts that can be
onboarded; a profile without an address has no account to sign in as, and one
outside every group cannot be chosen at all. Unlike the automatic onboarding
page, a group is offered whether or not anything is left to onboard in it:
the scope is shared by several systems, and a group finished on one may not
have been started on another.

An account is told by profile and address together, and it is onboarded
system by system: given another address, a profile is another account.
"""

from typing import Any

from ..models import Profile

# The systems each account is on: { (profile id, address in lower case): codes }.
Onboarded = dict[tuple[str, str], set[str]]


def account_of(profile_id: str, email: str | None) -> tuple[str, str]:
    """What an account is told by: its profile, and its address in lower case."""
    return profile_id, str(email or "").strip().lower()


def _with_email(profiles: list[Profile], allowed: set[str] | None) -> list[Profile]:
    return [
        profile
        for profile in profiles
        if profile.email and profile.group and (allowed is None or profile.id in allowed)
    ]


async def list_groups(manager, allowed: set[str] | None) -> list[dict[str, Any]]:
    """Every group with a profile that has an address, and how many it has.

    `allowed` is the set of profile ids the caller may see, or None for all.
    """
    sizes: dict[str, int] = {}
    for profile in _with_email(await manager.list_profiles(), allowed):
        sizes[str(profile.group)] = sizes.get(str(profile.group), 0) + 1
    return [
        {"id": group["id"], "name": group["name"], "size": sizes[group["id"]]}
        for group in await manager.list_groups()
        if sizes.get(group["id"])
    ]


async def list_rows(
    manager, group_id: str, allowed: set[str] | None, onboarded: Onboarded
) -> list[dict[str, Any]]:
    """A group's profiles that have an address, newest first, all at once."""
    rows = []
    for profile in _with_email(await manager.list_profiles(filters={"group": group_id}), allowed):
        check = profile.proxy_check
        rows.append(
            {
                "profile_id": profile.id,
                "name": profile.name,
                "email": profile.email,
                # Where this profile's own proxy came out when it was last checked. Only
                # a check that passed says so; a failed or missing one leaves it unknown.
                "exit_ip": check.ip if check is not None and check.reachable else None,
                "onboarded": sorted(onboarded.get(account_of(profile.id, profile.email), ())),
            }
        )
    return rows
