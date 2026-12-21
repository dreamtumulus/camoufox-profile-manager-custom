"""The configuration scope of RPA onboarding: one group, shared by every system.

The groups are those of the account library, and a group's accounts are the
rows that can be onboarded: every account has an address and is in a group.
A group is offered whether or not anything is left to onboard in it: the scope
is shared by several systems, and a group finished on one may not have been
started on another.

An account is one row of the account library. It is onboarded system by
system, and what it is on is told by the row: the same address in another
group is another account, and so is one deleted and added again.

Nothing here reads a profile. What was onboarded from the profiles page's
profiles, before the account library, is kept under those profiles' ids and
is no account's.
"""

import sqlite3
from typing import Any

# The systems each account is on: { (account id, address in lower case): codes }.
Onboarded = dict[tuple[str, str], set[str]]


def account_of(account_id: str, email: str | None) -> tuple[str, str]:
    """What an account is told by: its row, and its address in lower case."""
    return account_id, str(email or "").strip().lower()


def _connection(manager: Any) -> sqlite3.Connection:
    return manager.storage.db._connection


def list_groups(manager: Any) -> list[dict[str, Any]]:
    """Every group of the account library and how many accounts it has.

    The group added to last comes first, as on the account library's own page.
    A group is told by its name, which is its id here.
    """
    return [
        {"id": row["group_name"], "name": row["group_name"], "size": row["size"]}
        for row in _connection(manager).execute(
            "SELECT group_name, COUNT(*) AS size FROM account_library "
            "GROUP BY group_name ORDER BY MAX(seq) DESC"
        )
    ]


def list_rows(manager: Any, group: str, onboarded: Onboarded) -> list[dict[str, Any]]:
    """A group's accounts, newest first, all at once."""
    return [
        {
            "profile_id": row["id"],
            "email": row["email"],
            # Where the account's proxy came out when it was last checked, and
            # whether that check passed. A failed one keeps the address it had.
            "exit_ip": row["exit_ip"],
            "proxy_ok": bool(row["proxy_ok"]),
            "onboarded": sorted(onboarded.get(account_of(row["id"], row["email"]), ())),
        }
        for row in _connection(manager).execute(
            "SELECT id, email, exit_ip, proxy_ok FROM account_library "
            "WHERE group_name = ? ORDER BY seq DESC",
            (group,),
        )
    ]
