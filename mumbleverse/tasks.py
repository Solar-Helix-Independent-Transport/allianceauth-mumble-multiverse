"""App Tasks"""

# Standard Library
import logging

# Third Party
from celery import shared_task
from httpx import HTTPError

# Django
from django.core.cache import cache
from django.utils import timezone

# Alliance Auth
from allianceauth.notifications import notify
from allianceauth.services.tasks import QueueOnce

# AA Mumbleverse
from mumbleverse.models import (
    MumbleverseGlobalConfig,
    MumbleverseServer,
    MumbleverseServerUser,
)

from .app_settings import MUMBLEVERSE_STATUS_TASK_PRIORITY
from .provider import (
    deregister_user,
    get_channels,
    kick_username,
    rename_user,
    set_channels,
    set_groups,
)
from .status import update_status

logger = logging.getLogger(__name__)


# Longer than a sync should take, only matters if a worker dies while holding it.
GROUP_SYNC_LOCK_TIMEOUT = 300


# Unlocks before running, so a change made during a sync queues another one.
@shared_task(
    bind=True,
    base=QueueOnce,
    once={"graceful": True, "unlock_before_run": True},
    max_retries=30
)
def update_server_groups(self, server_id):
    server = MumbleverseServer.objects.get(id=server_id)

    # One sync at a time per server, or an older one could finish last and win.
    lock = f"mumbleverse-group-sync-{server.id}"
    if not cache.add(lock, True, GROUP_SYNC_LOCK_TIMEOUT):
        self.retry(countdown=10)
    try:
        synced = set_groups(server)
    finally:
        cache.delete(lock)

    if synced is False:
        logger.error(f"Failed to sync groups to {server}, will retry")
        self.retry(countdown=60)


@shared_task(bind=True, base=QueueOnce)
def update_groups_in_all_server(self):
    for server in MumbleverseServer.objects.all():
        update_server_groups.delay(server.id)


@shared_task(bind=True, base=QueueOnce)
def disable_server_user(self, server_id: int, user_id: int, force: bool = False):
    """
    Remove a user's account.
    Unless forced, it is kept if the user turns out to have access after all.
    """
    try:
        _u = MumbleverseServerUser.objects.get(
            server_id=server_id,
            user_id=user_id
        )
    except MumbleverseServerUser.DoesNotExist:
        logger.info(f"No account to delete - {server_id} - {user_id}")
        return

    if not force and MumbleverseServer.user_can_access_server(_u.user, server_id):
        if not self.request.retries:
            # Auth validates users just before saving the change that prompted it,
            # so look again once that has had time to commit.
            self.retry(countdown=30)
        logger.info(f"User has access, keeping account - {server_id} - {user_id}")
        return

    try:
        _u.kick_user("Deactivated by Auth")
        req = _u.deregister_user()
    except HTTPError as error:
        logger.error(f"Failed to delete user from mumble server api - {error!r}")
        req = False
    if req:
        _u.delete()
    else:
        logger.error(f"Failed to deregister user from mumble server api - {server_id} - {user_id}")
        self.retry(countdown=60)


@shared_task(
    bind=True,
    base=QueueOnce,
    once={"graceful": True, "unlock_before_run": True},
    max_retries=30
)
def rename_server_user(self, server_id: int, user_id: int):
    """Bring a user's Mumble name up to date, eg. after changing corporation."""
    account = MumbleverseServerUser.objects.filter(server_id=server_id, user_id=user_id).first()
    if account is None or not MumbleverseServer.user_can_access_server(account.user, server_id):
        # Accounts without access are removed by disable_server_user
        return

    old_name, new_name = account.username, account.build_username()
    if new_name == old_name:
        return
    if account.username_taken():
        logger.warning(f"Not renaming {old_name} on {account.server}, another account uses {new_name}")
        return

    result = rename_user(account.server, account.uid, old_name, new_name)
    if not result:
        logger.error(f"Failed to rename {old_name} on {account.server}, will retry")
        self.retry(countdown=60)
    if "refused" in result:
        logger.warning(f"Mumble refused to rename {old_name} to {new_name} on {account.server}: {result['refused']}")
        return

    # Only if it wasn't registered again under another name in the meantime
    if MumbleverseServerUser.objects.filter(pk=account.pk, username=old_name).update(
        username=new_name, uid=result["user_id"], last_update=timezone.now()
    ):
        notify(
            account.user,
            f"Your {account.server.name} Mumble name has changed",
            f"Your Mumble username is now: {new_name}\n"
            "Your password is the same. Update the username saved in your Mumble client before you next connect.",
            level="info"
        )


@shared_task(bind=True, base=QueueOnce, max_retries=30)
def delete_leftover_registration(self, server_id: int, uid: str, username: str):
    """Remove a Mumble registration whose account no longer exists in Auth."""
    server = MumbleverseServer.objects.filter(id=server_id).first()
    if server is None:
        return
    if MumbleverseServerUser.objects.filter(server=server, username__iexact=username).exists():
        # The name has been registered again since, leave the new account alone.
        return
    kick_username(server, username)
    if not deregister_user(server, uid, username):
        self.retry(countdown=60)


@shared_task(bind=True, base=QueueOnce)
def check_all_users_in_server(self, server_id):
    server = MumbleverseServer.objects.get(id=server_id)
    users = server.mumbleverseserveruser_set.all()
    for u in users:
        if not MumbleverseServer.user_can_access_server(u.user, server):
            disable_server_user.delay(server.id, u.user.id)
        # else:
        #     print(f"pass {u}")


@shared_task(bind=True, base=QueueOnce)
def check_users_in_all_server(self):
    servers = MumbleverseServer.objects.all()
    for server in servers:
        check_all_users_in_server.delay(server.id)


@shared_task(bind=True, base=QueueOnce)
def mirror_channels_from_master(self):
    config = MumbleverseGlobalConfig.get_solo()

    master = config.master_server
    if master is None:
        logger.error("mirror_channels_from_master: no master server configured")
        return

    channels = get_channels(master)
    if channels is False:
        logger.error(f"mirror_channels_from_master: failed to fetch channels from master server {master}")
        return

    servers = config.channel_mirror_targets.filter(active=True).exclude(pk=master.pk)
    for server in servers:
        result = set_channels(server, channels)
        if result is False:
            logger.error(f"mirror_channels_from_master: failed to push channels to server {server}")
        else:
            logger.info(
                f"mirror_channels_from_master: mirrored {result.get('channels_created', '?')} channels to {server}")
            # New channels and groups need their members
            update_server_groups.delay(server.id)


# The lock timeouts are short, so a worker dying mid check only costs a couple of minutes.
@shared_task(
    bind=True,
    base=QueueOnce,
    once={"graceful": True, "timeout": 120},
    priority=MUMBLEVERSE_STATUS_TASK_PRIORITY
)
def update_all_server_status(self):
    """Refresh the statuses shown on the dashboard."""
    for server_id in MumbleverseServer.objects.filter(active=True).values_list("id", flat=True):
        update_server_status.delay(server_id)


@shared_task(
    bind=True,
    base=QueueOnce,
    once={"graceful": True, "timeout": 120},
    priority=MUMBLEVERSE_STATUS_TASK_PRIORITY
)
def update_server_status(self, server_id: int):
    update_status(MumbleverseServer.objects.get(id=server_id))
