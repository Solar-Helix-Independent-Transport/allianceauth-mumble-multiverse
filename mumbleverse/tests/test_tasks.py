"""Tests for celery tasks."""

# Standard Library
from unittest.mock import MagicMock, patch

# Third Party
from httpx import HTTPError

# Django
from django.test import TestCase

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership, Permission
from allianceauth.eveonline.models import EveCharacter, EveCorporationInfo
from allianceauth.tests.auth_utils import AuthUtils

from .. import tasks
from ..models import MumbleverseGlobalConfig, MumbleverseServer, MumbleverseServerUser


def create_char_and_user(char_id, char_name, corp, username):
    char = EveCharacter.objects.create(
        character_id=char_id,
        character_name=char_name,
        corporation_id=corp.corporation_id,
        corporation_name=corp.corporation_name,
        corporation_ticker=corp.corporation_ticker,
    )
    user = AuthUtils.create_user(username)
    user.profile.main_character = char
    CharacterOwnership.objects.create(user=user, character=char, owner_hash=f"hash{char_id}")
    user.profile.save()
    user.profile.refresh_from_db()
    return char, user


class TestUpdateServerGroups(TestCase):

    @patch("mumbleverse.tasks.set_groups")
    def test_update_server_groups_calls_provider(self, mock_set_groups):
        server = MumbleverseServer.objects.create(name="s1")
        tasks.update_server_groups(server.id)
        mock_set_groups.assert_called_once()
        self.assertEqual(mock_set_groups.call_args[0][0].id, server.id)


class TestDisableServerUser(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.corp = EveCorporationInfo.objects.create(
            corporation_id=300, corporation_name='C3', corporation_ticker='C3T', ceo_id=3, member_count=1
        )
        cls.char, cls.user = create_char_and_user(300, 'Char3', cls.corp, 'DisableUser')
        cls.server = MumbleverseServer.objects.create(name="s2")

    def test_missing_user_logs_and_does_not_raise(self):
        # No MumbleverseServerUser exists for this server/user - should just log, not raise.
        tasks.disable_server_user(self.server.id, self.user.id)

    @patch("mumbleverse.models.deregister_user")
    @patch("mumbleverse.models.kick_username")
    def test_deletes_user_on_successful_deregister(self, mock_kick, mock_dereg):
        mock_kick.return_value = {"ok": True}
        mock_dereg.return_value = True
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")
        tasks.disable_server_user(self.server.id, self.user.id)
        self.assertFalse(
            MumbleverseServerUser.objects.filter(server=self.server, user=self.user).exists()
        )

    @patch("mumbleverse.models.deregister_user")
    @patch("mumbleverse.models.kick_username")
    @patch.object(tasks.disable_server_user, "retry")
    def test_retries_when_deregister_fails(self, mock_retry, mock_kick, mock_dereg):
        mock_kick.return_value = {"ok": True}
        mock_dereg.return_value = False
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")
        tasks.disable_server_user(self.server.id, self.user.id)
        mock_retry.assert_called_once_with(countdown=60)
        # The local record should survive since deregistering on the remote failed.
        self.assertTrue(
            MumbleverseServerUser.objects.filter(server=self.server, user=self.user).exists()
        )

    @patch("mumbleverse.models.MumbleverseServerUser.deregister_user")
    @patch("mumbleverse.models.kick_username")
    @patch.object(tasks.disable_server_user, "retry")
    def test_retries_on_http_error_from_deregister(self, mock_retry, mock_kick, mock_dereg_method):
        # Defensive branch: covers a future provider.py raising HTTPError directly,
        # since today deregister_user() only ever returns False on failure.
        mock_kick.return_value = {"ok": True}
        error = HTTPError("boom")
        error.request = MagicMock()
        mock_dereg_method.side_effect = error
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")

        tasks.disable_server_user(self.server.id, self.user.id)

        mock_retry.assert_called_once_with(countdown=60)


class TestCheckAllUsersInServer(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.corp = EveCorporationInfo.objects.create(
            corporation_id=310, corporation_name='C31', corporation_ticker='C31T', ceo_id=31, member_count=1
        )
        cls.char, cls.user = create_char_and_user(310, 'Char31', cls.corp, 'CheckUser')

    @patch("mumbleverse.tasks.disable_server_user.delay")
    def test_disables_users_without_access(self, mock_delay):
        server = MumbleverseServer.objects.create(name="s3")
        MumbleverseServerUser.objects.create(server=server, user=self.user, uid="1", username="x")
        tasks.check_all_users_in_server(server.id)
        mock_delay.assert_called_once_with(server.id, self.user.id)

    @patch("mumbleverse.tasks.disable_server_user.delay")
    def test_does_not_disable_users_with_access(self, mock_delay):
        server = MumbleverseServer.objects.create(name="s4")
        access_perm = Permission.objects.get_by_natural_key('basic_access', 'mumbleverse', 'general')
        all_perm = Permission.objects.get_by_natural_key('global_access', 'mumbleverse', 'general')
        self.user.user_permissions.add(access_perm, all_perm)
        MumbleverseServerUser.objects.create(server=server, user=self.user, uid="1", username="x")
        tasks.check_all_users_in_server(server.id)
        mock_delay.assert_not_called()


class TestCheckUsersInAllServer(TestCase):

    @patch("mumbleverse.tasks.check_all_users_in_server.delay")
    def test_fans_out_to_all_servers(self, mock_delay):
        s1 = MumbleverseServer.objects.create(name="s5")
        s2 = MumbleverseServer.objects.create(name="s6")
        tasks.check_users_in_all_server()
        self.assertEqual(mock_delay.call_count, 2)
        called_ids = {c.args[0] for c in mock_delay.call_args_list}
        self.assertEqual(called_ids, {s1.id, s2.id})


class TestMirrorChannelsFromMaster(TestCase):

    def test_no_master_configured_is_noop(self):
        tasks.mirror_channels_from_master()

    @patch("mumbleverse.tasks.get_channels")
    def test_fetch_failure_is_noop(self, mock_get):
        master = MumbleverseServer.objects.create(name="master")
        config = MumbleverseGlobalConfig.get_solo()
        config.master_server = master
        config.save()
        mock_get.return_value = False
        tasks.mirror_channels_from_master()
        mock_get.assert_called_once()

    @patch("mumbleverse.tasks.update_server_groups.delay")
    @patch("mumbleverse.tasks.set_channels")
    @patch("mumbleverse.tasks.get_channels")
    def test_mirrors_channels_to_targets_excluding_master(self, mock_get, mock_set, mock_sync):
        master = MumbleverseServer.objects.create(name="master2")
        target = MumbleverseServer.objects.create(name="target", active=True)
        config = MumbleverseGlobalConfig.get_solo()
        config.master_server = master
        config.save()
        config.channel_mirror_targets.add(master, target)
        mock_get.return_value = [{"name": "General"}]
        mock_set.return_value = {"channels_created": 1}
        tasks.mirror_channels_from_master()
        mock_set.assert_called_once()
        self.assertEqual(mock_set.call_args[0][0].id, target.id)
        mock_sync.assert_called_once_with(target.id)

    @patch("mumbleverse.tasks.set_channels")
    @patch("mumbleverse.tasks.get_channels")
    def test_logs_error_when_push_to_target_fails(self, mock_get, mock_set):
        master = MumbleverseServer.objects.create(name="master3")
        target = MumbleverseServer.objects.create(name="target2", active=True)
        config = MumbleverseGlobalConfig.get_solo()
        config.master_server = master
        config.save()
        config.channel_mirror_targets.add(target)
        mock_get.return_value = [{"name": "General"}]
        mock_set.return_value = False

        tasks.mirror_channels_from_master()

        mock_set.assert_called_once()
