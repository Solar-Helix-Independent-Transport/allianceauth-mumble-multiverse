"""
In-memory stand-ins used to test whole flows rather than single functions.

FakeMumble  - one mumble-rest API plus the Murmur server behind it.
FakeNetwork - routes the httpx calls made by provider.py to the right FakeMumble.
FakeCelery  - a task queue with QueueOnce locks, so ordering and retries can be tested.
"""

# Standard Library
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

# Third Party
from celery.exceptions import Retry
from celery_once import AlreadyQueued
from httpx import ReadTimeout, Request


def response(status_code, data=None):
    return SimpleNamespace(status_code=status_code, json=lambda: data or {})


class FakeMumble:
    """
    Behaviour copied from mumble-rest and Murmur:
        - a new registration gets MAX(user_id) + 1, so a deleted id can be reused
        - registering a name that already exists changes that account's password
        - deletes go by name, not by id
        - deleting a registration also removes the id from every group
        - a group sync only touches the groups that were sent, and drops unknown ids
        - a channel import empties the groups it was given
    """

    def __init__(self):
        self.users = {0: {"name": "SuperUser", "password": "root"}}
        self.groups = {}
        # One-shot faults: each is a list of callables/values used by the next request.
        self.delete_faults = []
        self.group_faults = []
        self.rename_faults = []
        # Called once while the next group sync request is in flight.
        self.during_group_sync = None

    # Helpers for assertions
    def names(self):
        return sorted(u["name"] for uid, u in self.users.items() if uid)

    def group_names(self, group):
        return sorted(self.users[uid]["name"] for uid in self.groups.get(group, set()))

    def can_login(self, username, password):
        return any(
            u["name"].lower() == username.lower() and u["password"] == password
            for u in self.users.values()
        )

    def remove(self, uid):
        del self.users[uid]
        for members in self.groups.values():
            members.discard(uid)

    # Endpoints
    def register(self, username, password):
        for uid, user in self.users.items():
            if uid and user["name"].lower() == username.lower():
                user["password"] = password
                return response(200, {"user_id": uid})
        uid = max(self.users) + 1
        self.users[uid] = {"name": username, "password": password}
        return response(200, {"user_id": uid})

    def deregister(self, request, params):
        fault = self.delete_faults.pop(0) if self.delete_faults else None
        if fault == "error":
            return response(500)
        name = params["user_name"].lower()
        uid = next((i for i, u in self.users.items() if i and u["name"].lower() == name), None)
        if uid is None:
            return response(404, {"error": "User Not Found"})
        self.remove(uid)
        if fault == "timeout after delete":
            raise ReadTimeout("timed out", request=request)
        return response(200, {"user_id": uid})

    def rename(self, request, data):
        fault = self.rename_faults.pop(0) if self.rename_faults else None
        ids = {u["name"].lower(): uid for uid, u in self.users.items() if uid}
        uid, new_uid = ids.get(data["user_name"].lower()), ids.get(data["new_name"].lower())
        if uid is None and new_uid == int(data["user_id"]):
            uid = new_uid
        if uid is None:
            return response(404, {"error": "User Not Found"})
        if new_uid not in (None, uid):
            return response(409, {"error": "Name Taken"})
        self.users[uid]["name"] = data["new_name"]
        if fault == "timeout after rename":
            raise ReadTimeout("timed out", request=request)
        return response(200, {"user_id": uid, "user_name": data["new_name"]})

    def sync_groups(self, request, groups):
        fault = self.group_faults.pop(0) if self.group_faults else None
        if fault == "error":
            return response(500)
        if fault == "timeout":
            raise ReadTimeout("timed out", request=request)
        if self.during_group_sync:
            callback, self.during_group_sync = self.during_group_sync, None
            callback()
        for group in groups:
            self.groups[group["name"]] = {int(u) for u in group["users"] if int(u) in self.users}
        return response(200, {"results": []})

    def export_channels(self):
        return response(200, {"channels": [{"id": 0, "groups": [{"name": n} for n in self.groups]}]})

    def import_channels(self, channels):
        for channel in channels:
            for group in channel["groups"]:
                self.groups[group["name"]] = set()
        return response(200, {"channels_created": len(channels) - 1})


class FakeNetwork:

    def __init__(self):
        self.servers = {}

    def add(self, api_url):
        self.servers[api_url] = FakeMumble()
        return self.servers[api_url]

    def _route(self, url):
        base, path = url.split("/api/", 1)
        return self.servers[base], path

    def get(self, url, **kwargs):
        mumble, path = self._route(url)
        assert path.endswith("channels/export"), path
        return mumble.export_channels()

    def post(self, url, **kwargs):
        mumble, path = self._route(url)
        if path == "auth/user":
            return mumble.register(kwargs["data"]["user_name"], kwargs["data"]["user_pass"])
        if path == "auth/users/rename":
            return mumble.rename(Request("POST", url), kwargs["data"])
        if path == "auth/groups":
            return mumble.sync_groups(Request("POST", url), kwargs["json"])
        assert path.endswith("channels/import"), path
        return mumble.import_channels(kwargs["json"]["channels"])

    def delete(self, url, **kwargs):
        mumble, path = self._route(url)
        if path == "auth/users/kick":
            return response(404)  # nobody is ever connected
        assert path == "auth/users/delete", path
        return mumble.deregister(Request("DELETE", url), kwargs["params"])

    def patches(self):
        return [patch(f"mumbleverse.provider.{verb}", getattr(self, verb)) for verb in ("get", "post", "delete")]


class FakeCelery:
    """Tasks wait in `queue` until run. Only publishing and the lock store are replaced."""

    def __init__(self):
        self.queue = []
        self.locks = set()

    # celery_once backend
    def raise_or_lock(self, key, timeout):
        if key in self.locks:
            raise AlreadyQueued(timeout)
        self.locks.add(key)

    def clear_lock(self, key):
        self.locks.discard(key)

    def patches(self):
        fake = self

        def publish(task, args=None, kwargs=None, **options):
            fake.queue.append((task, tuple(args or ()), dict(kwargs or {}), options.get("retries") or 0))

        return [
            patch("celery.app.task.Task.apply_async", publish),
            patch("celery_once.tasks.import_backend", lambda config: fake),
        ]

    def run_next(self):
        """Run one task the way a worker would, including QueueOnce's locking."""
        task, args, kwargs, retries = self.queue.pop(0)
        if task.unlock_before_run():
            self.clear_lock(task.get_key(args, kwargs))
        task.push_request(
            id=str(uuid4()), args=args, kwargs=kwargs, retries=retries,
            called_directly=False, is_eager=False, delivery_info={},
        )
        status = "SUCCESS"
        try:
            task.run(*args, **kwargs)
        except Retry:
            return  # still holds its lock, and is back on the queue
        except Exception:
            status = "FAILURE"
        finally:
            task.pop_request()
        task.after_return(status, None, None, args, kwargs, None)

    def run_all(self):
        for _ in range(100):
            if not self.queue:
                return
            self.run_next()
        raise AssertionError("Task queue never emptied")
