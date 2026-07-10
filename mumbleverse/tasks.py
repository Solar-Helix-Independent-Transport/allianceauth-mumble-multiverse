"""App Tasks"""

# Standard Library
import logging

# Third Party
from celery import shared_task
from httpx import HTTPError

# Alliance Auth
from allianceauth.services.tasks import QueueOnce

# AA Mumbleverse
from mumbleverse.models import (
    MumbleverseGlobalConfig,
    MumbleverseServer,
    MumbleverseServerUser,
)

from .provider import get_channels, set_channels, set_groups

logger = logging.getLogger(__name__)


@shared_task(bind=True, base=QueueOnce)
def update_server_groups(self, server_id):
    set_groups(MumbleverseServer.objects.get(id=server_id))


@shared_task(bind=True, base=QueueOnce)
def disable_server_user(self, server_id: int, user_id: int):
    try:
        _u = MumbleverseServerUser.objects.get(
            server_id=server_id,
            user_id=user_id
        )
        _u.kick_user("Deactivated by Auth")
        req = _u.deregister_user()
        if req:
            _u.delete()
        else:
            logger.error(f"Failed to deregister user from mumble server api - {server_id} - {user_id}")
            self.retry(countdown=60)
    except MumbleverseServerUser.DoesNotExist:
        logger.error("Unable to delete user? none exists?")
    except HTTPError as error:
        logger.error(f"Failed to delete user from mumble server api - {server_id} - {user_id}")
        logger.error(f"{error.request} - {error.args}")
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
