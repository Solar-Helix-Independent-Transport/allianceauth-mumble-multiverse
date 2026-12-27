# Django
from django.db import transaction
from django.db.models.signals import m2m_changed, post_delete
from django.dispatch import receiver

# Alliance Auth
from allianceauth.services.hooks import get_extension_logger

# AA Mumbleverse
from mumbleverse.tasks import check_all_users_in_server, delete_leftover_registration

from .models import MumbleverseServer, MumbleverseServerUser

logger = get_extension_logger(__name__)


def perms_change(sender, instance, action, reverse, model, pk_set, **kwargs):
    """
        Perms have chagned CHECK EVERYONE!
    """
    if action in ["post_remove"]:
        check_all_users_in_server.delay(
            instance.id
        )


@receiver(post_delete, sender=MumbleverseServerUser)
def account_deleted(sender, instance, **kwargs):
    """
        The account went away without being removed from Mumble first,
        eg. the Auth user was deleted. Don't leave a working login behind.
    """
    if instance.remote_deleted:
        return
    server_id, uid, username = instance.server_id, instance.uid, instance.username
    transaction.on_commit(
        lambda: delete_leftover_registration.delay(server_id, uid, username)
    )


# all the m2m's
m2m_changed.connect(perms_change, sender=MumbleverseServer.state_access.through)
m2m_changed.connect(perms_change, sender=MumbleverseServer.group_access.through)
m2m_changed.connect(perms_change, sender=MumbleverseServer.character_access.through)
m2m_changed.connect(perms_change, sender=MumbleverseServer.corporation_access.through)
m2m_changed.connect(perms_change, sender=MumbleverseServer.alliance_access.through)
m2m_changed.connect(perms_change, sender=MumbleverseServer.faction_access.through)
