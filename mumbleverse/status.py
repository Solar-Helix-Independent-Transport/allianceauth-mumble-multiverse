"""Cached status of the Mumble servers, written by a task and read by the dashboard."""

# Django
from django.core.cache import cache
from django.utils import timezone

from .provider import get_user_count

ONLINE = "online"
OFFLINE = "offline"
UNKNOWN = "unknown"

# Seconds until a status is too old to trust. It then drops out of the cache and reads as unknown.
STATUS_MAX_AGE = 180

# The most users seen in each 15 minutes is kept for 7 days
HISTORY_AGE = 7 * 24 * 60 * 60
HISTORY_STEP = 15 * 60
HISTORY_POINTS = HISTORY_AGE // HISTORY_STEP


def _key(server_id):
    return f"mumbleverse-status-{server_id}"


def _history_key(server_id):
    return f"mumbleverse-history-{server_id}"


def _record_users(server_id, users, when):
    step = int(when.timestamp()) // HISTORY_STEP
    history = {
        s: u for s, u in (cache.get(_history_key(server_id)) or {}).items()
        if s > step - HISTORY_POINTS
    }
    history[step] = max(users, history.get(step, 0))
    cache.set(_history_key(server_id), history, HISTORY_AGE)


def _offline_key(server_id):
    return f"mumbleverse-offline-{server_id}"


def _record_offline(server_id, when):
    step = int(when.timestamp()) // HISTORY_STEP
    offline = {s for s in cache.get(_offline_key(server_id)) or () if s > step - HISTORY_POINTS}
    offline.add(step)
    cache.set(_offline_key(server_id), offline, HISTORY_AGE)


def get_offline(server_id):
    """
    Whether the server was found offline in each 15 minutes, matching get_history.
    Failed checks don't count, as the server may have been fine.
    """
    offline = cache.get(_offline_key(server_id)) or ()
    last = int(timezone.now().timestamp()) // HISTORY_STEP
    return [s in offline for s in range(last - HISTORY_POINTS + 1, last + 1)]


def get_history(server_id):
    """
    Users connected over the last 7 days, oldest first, one entry per 15 minutes.
    None where the server was not online or not checked.
    """
    history = cache.get(_history_key(server_id)) or {}
    last = int(timezone.now().timestamp()) // HISTORY_STEP
    return [history.get(s) for s in range(last - HISTORY_POINTS + 1, last + 1)]


def update_status(server):
    """Ask the server for its status and cache the answer."""
    result = get_user_count(server)
    if result is False:
        status = {"state": UNKNOWN, "users": None}
    elif result is None:
        status = {"state": OFFLINE, "users": None}
    else:
        status = {"state": ONLINE, "users": result}
    status["checked"] = timezone.now()
    if status["state"] == ONLINE:
        _record_users(server.id, result, status["checked"])
    elif status["state"] == OFFLINE:
        _record_offline(server.id, status["checked"])
    cache.set(_key(server.id), status, STATUS_MAX_AGE)
    return status


def get_status(server_id):
    """The last known status. Only reads the cache."""
    return cache.get(_key(server_id)) or {"state": UNKNOWN, "users": None, "checked": None}
