"""Compare the accounts Auth knows about with those registered on a Mumble server."""

# Standard Library
from collections import defaultdict

from .models import MumbleverseServer
from .provider import get_users


def compare_accounts(server):
    """
    Returns None if the Mumble server could not be read. Changes nothing.

    Accounts are matched by name, as Mumble reuses ids.
    """
    registered = get_users(server)
    if registered is False:
        return None

    # id 0 is Mumble's built in SuperUser
    on_mumble = {u["user_name"].lower(): u for u in registered if u["user_id"] != 0}
    accounts = list(server.mumbleverseserveruser_set.select_related(
        "user__profile__main_character", "user__profile__state"
    ).order_by("username"))

    by_name, by_uid, by_user = defaultdict(list), defaultdict(list), defaultdict(list)
    missing, wrong_id, outdated = [], [], []
    for account in accounts:
        name = account.username.lower()
        by_name[name].append(account)
        by_uid[account.uid].append(account)
        by_user[account.user_id].append(account)
        found = on_mumble.get(name)
        if found is None:
            missing.append(account)
            continue
        if str(found["user_id"]) != account.uid:
            wrong_id.append({"account": account, "mumble_id": found["user_id"]})
        if account.user.profile.main_character is None:
            continue
        new_name = account.build_username()
        # Users without access get removed, not renamed
        if new_name != account.username and MumbleverseServer.user_can_access_server(account.user, server):
            holder = on_mumble.get(new_name.lower())
            outdated.append({
                "account": account,
                "new_name": new_name,
                "taken": holder is not None and holder is not found,
            })

    duplicates = [
        {"reason": reason, "accounts": group}
        for reason, groups in (
            ("Same Auth user", by_user), ("Same Mumble name", by_name), ("Same Mumble id", by_uid)
        )
        for group in groups.values() if len(group) > 1
    ]
    return {
        "mumble_total": len(on_mumble),
        "auth_total": len(accounts),
        "orphans": sorted(
            (u for name, u in on_mumble.items() if name not in by_name),
            key=lambda u: u["user_name"].lower()
        ),
        "missing": missing,
        "wrong_id": wrong_id,
        "outdated": outdated,
        "duplicates": duplicates,
    }
