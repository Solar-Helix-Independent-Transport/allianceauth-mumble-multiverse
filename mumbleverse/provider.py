# Standard Library
import logging
from functools import wraps

# Third Party
from httpx import RequestError, delete, get, post

# Django
from django.contrib.auth.models import Group

logger = logging.getLogger(__name__)


def api_error_wrapper(func):
    @wraps(func)
    def _api_wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except RequestError as error:
            # Includes timeouts, where the request may still have been carried out.
            logger.error(f"Mumble server api request failed: {func.__name__} - {error!r}")
            return False
    return _api_wrapper


def _error_message(response):
    """The api's own error text, or None if something else (eg. a proxy) replied."""
    try:
        return response.json().get("error")
    except (ValueError, AttributeError):
        return None


@api_error_wrapper
def get_user_count(server):
    """
    How many people are connected. None if the api says Mumble is not running,
    or False if there was no usable answer.
    """
    out = get(
        server.api_url + "/api/user_count",
        params={
            "server_id": server.mumble_virtual_server_id,
        },
        headers={
            "key": server.api_key
        },
        timeout=10
    )
    try:
        data = out.json()
        if out.status_code == 200:
            return int(data["user_count"])
        if out.status_code == 503 and data["status"] == "NOTOK":
            return None
    except (ValueError, KeyError, TypeError):
        pass  # something other than mumble-rest replied
    return False


@api_error_wrapper
def get_users(server):
    """Everyone registered on the server, as a list of user_id and user_name."""
    out = get(
        server.api_url + "/api/auth/users",
        params={
            "server_id": server.mumble_virtual_server_id,
        },
        headers={
            "key": server.api_key
        },
        timeout=20
    )
    if out.status_code == 200:
        return out.json()
    return False


@api_error_wrapper
def get_groups(server):
    out = get(
        server.api_url + "/api/auth/groups",
        params={
            "server_id": server.mumble_virtual_server_id,
        },
        headers={
            "key": server.api_key
        },
        timeout=60
    )
    if out.status_code == 200:
        return out.json()
    else:
        # out.raise_for_status()
        return False


@api_error_wrapper
def set_groups(server):
    all_users = server.mumbleverseserveruser_set.all()
    # Send every group, so ones that no longer have any members get emptied.
    output = {
        name: {"name": name, "users": []}
        for name in Group.objects.order_by("pk").values_list("name", flat=True)
    }
    for u in all_users:
        all_groups = u.user.groups.all()
        for g in all_groups:
            if g.name not in output:
                output[g.name] = {
                    "name": g.name,
                    "users": []
                }
            output[g.name]["users"].append(u.uid)
    out = post(
        server.api_url + "/api/auth/groups",
        params={
            "server_id": server.mumble_virtual_server_id,
        },
        headers={
            "key": server.api_key
        },
        json=list(output.values()),
        timeout=60
    )
    if out.status_code == 200:
        return out.json()
    else:
        # out.raise_for_status()
        return False


@api_error_wrapper
def register_user(server, username, password):
    out = post(
        server.api_url + "/api/auth/user",
        data={
            "user_name": username,
            "user_pass": password
        },
        params={
            "server_id": server.mumble_virtual_server_id,
        },
        headers={
            "key": server.api_key
        },
        timeout=60
    )
    if out.status_code == 200:
        return out.json()
    else:
        # out.raise_for_status()
        return False


@api_error_wrapper
def deregister_user(server, user_id: int, user_name: str):
    """
    Delete a registration. Also succeeds if it was already gone.
    Mumble reuses ids, so the name is what identifies the account.
    """
    out = delete(
        server.api_url + "/api/auth/users/delete",
        params={
            "server_id": server.mumble_virtual_server_id,
            "user_id": user_id,
            "user_name": user_name,
        },
        headers={
            "key": server.api_key
        },
        timeout=300
    )
    if out.status_code == 200:
        return out.json()
    elif out.status_code == 404 and _error_message(out) == "User Not Found":
        return {"user_id": user_id, "already_deleted": True}
    else:
        # out.raise_for_status()
        return False


@api_error_wrapper
def rename_user(server, user_id: int, user_name: str, new_name: str):
    """
    Rename a registration, keeping its password and groups.
    Returns {"refused": reason} if asking again won't help, or False if it might.
    """
    out = post(
        server.api_url + "/api/auth/users/rename",
        data={
            "user_id": user_id,
            "user_name": user_name,
            "new_name": new_name,
        },
        params={
            "server_id": server.mumble_virtual_server_id,
        },
        headers={
            "key": server.api_key
        },
        timeout=60
    )
    if out.status_code == 200:
        return out.json()
    error = _error_message(out)
    if out.status_code in (400, 409) and error or error == "User Not Found":
        return {"refused": error}
    return False


@api_error_wrapper
def get_channels(server):
    out = get(
        server.api_url + f"/api/servers/{server.mumble_virtual_server_id}/channels/export",
        headers={
            "key": server.api_key
        },
        timeout=60
    )
    if out.status_code == 200:
        return out.json().get("channels", [])
    return False


@api_error_wrapper
def set_channels(server, channels):
    out = post(
        server.api_url + f"/api/servers/{server.mumble_virtual_server_id}/channels/import",
        headers={
            "key": server.api_key
        },
        json={"channels": channels},
        timeout=900  # minutes on a large server
    )
    if out.status_code == 200:
        return out.json()
    return False


@api_error_wrapper
def kick_username(server, user_name, reason="Auth Revoked Access"):
    out = delete(
        server.api_url + "/api/auth/users/kick",
        params={
            "server_id": server.mumble_virtual_server_id,
            "user_name": user_name,
            "reason": reason,
        },
        headers={
            "key": server.api_key
        },
        timeout=60
    )
    if out.status_code == 200:
        return out.json()
    return False
