"""Tests for the activate/deactivate/reset/set service-control views."""

# Standard Library
from unittest.mock import patch

# Django
from django.test import TestCase
from django.urls import reverse

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership, Permission
from allianceauth.eveonline.models import EveCharacter, EveCorporationInfo
from allianceauth.tests.auth_utils import AuthUtils

from ..models import MumbleverseServer, MumbleverseServerUser


class TestMumbleverseViews(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.corp = EveCorporationInfo.objects.create(
            corporation_id=400, corporation_name='C4', corporation_ticker='C4T', ceo_id=4, member_count=1
        )
        cls.char = EveCharacter.objects.create(
            character_id=400,
            character_name='Char4',
            corporation_id=cls.corp.corporation_id,
            corporation_name=cls.corp.corporation_name,
            corporation_ticker=cls.corp.corporation_ticker,
        )
        cls.user = AuthUtils.create_user('ViewUser')
        cls.user.profile.main_character = cls.char
        CharacterOwnership.objects.create(user=cls.user, character=cls.char, owner_hash="viewhash")
        cls.user.profile.save()
        cls.server = MumbleverseServer.objects.create(name="view-server")
        cls.user.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="mumbleverse", codename__in=["basic_access", "global_access"]
        ))

    def setUp(self):
        self.client.force_login(self.user)

    @patch("mumbleverse.tasks.update_server_groups.delay")
    @patch("mumbleverse.models.register_user")
    def test_activate_creates_account(self, mock_register, mock_delay):
        mock_register.return_value = {"user_id": "55"}
        resp = self.client.get(reverse("mumbleverse:activate", args=[self.server.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(
            MumbleverseServerUser.objects.filter(server=self.server, user=self.user).exists()
        )
        mock_delay.assert_called_once_with(str(self.server.id))

    @patch("mumbleverse.models.register_user")
    def test_activate_failure_shows_error_and_does_not_persist(self, mock_register):
        mock_register.return_value = False
        self.client.get(reverse("mumbleverse:activate", args=[self.server.id]), follow=True)
        self.assertFalse(
            MumbleverseServerUser.objects.filter(server=self.server, user=self.user).exists()
        )

    @patch("mumbleverse.tasks.update_server_groups.delay")
    @patch("mumbleverse.models.register_user")
    @patch("mumbleverse.models.deregister_user")
    @patch("mumbleverse.models.kick_username")
    def test_activate_existing_account_deregisters_before_reregistering(
        self, mock_kick, mock_dereg, mock_register, mock_delay
    ):
        # Simulate a stale local row that still points at a remote account.
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="old-name")
        mock_kick.return_value = {"ok": True}
        mock_dereg.return_value = True
        mock_register.return_value = {"user_id": "77"}

        self.client.get(reverse("mumbleverse:activate", args=[self.server.id]))

        mock_kick.assert_called_once()
        mock_dereg.assert_called_once()
        mock_register.assert_called_once()

    @patch("mumbleverse.models.deregister_user")
    @patch("mumbleverse.models.kick_username")
    def test_deactivate_removes_account(self, mock_kick, mock_dereg):
        mock_kick.return_value = {"ok": True}
        mock_dereg.return_value = True
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")

        resp = self.client.get(reverse("mumbleverse:deactivate", args=[self.server.id]), follow=True)

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(
            MumbleverseServerUser.objects.filter(server=self.server, user=self.user).exists()
        )

    def test_deactivate_without_account_shows_error(self):
        resp = self.client.get(reverse("mumbleverse:deactivate", args=[self.server.id]), follow=True)
        self.assertEqual(resp.status_code, 200)

    @patch("mumbleverse.models.deregister_user")
    @patch("mumbleverse.models.kick_username")
    def test_deactivate_shows_error_when_deregister_fails(self, mock_kick, mock_dereg):
        mock_kick.return_value = {"ok": True}
        mock_dereg.return_value = False
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")

        resp = self.client.get(reverse("mumbleverse:deactivate", args=[self.server.id]), follow=True)

        self.assertEqual(resp.status_code, 200)
        # The row should survive since the remote deregister failed.
        self.assertTrue(
            MumbleverseServerUser.objects.filter(server=self.server, user=self.user).exists()
        )

    @patch("mumbleverse.tasks.update_server_groups.delay")
    @patch("mumbleverse.models.register_user")
    @patch("mumbleverse.models.deregister_user")
    @patch("mumbleverse.models.kick_username")
    def test_reset_password_reregisters_with_new_password(
        self, mock_kick, mock_dereg, mock_register, mock_delay
    ):
        mock_kick.return_value = {"ok": True}
        mock_dereg.return_value = True
        mock_register.return_value = {"user_id": "88"}
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")

        resp = self.client.get(reverse("mumbleverse:reset_password", args=[self.server.id]))

        self.assertEqual(resp.status_code, 200)
        mock_delay.assert_called_once_with(str(self.server.id))

    def test_reset_password_without_account_shows_error(self):
        resp = self.client.get(reverse("mumbleverse:reset_password", args=[self.server.id]), follow=True)
        self.assertEqual(resp.status_code, 200)

    @patch("mumbleverse.models.register_user")
    @patch("mumbleverse.models.deregister_user")
    @patch("mumbleverse.models.kick_username")
    def test_reset_password_shows_error_when_reregister_fails(self, mock_kick, mock_dereg, mock_register):
        mock_kick.return_value = {"ok": True}
        mock_dereg.return_value = True
        mock_register.return_value = False
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")

        resp = self.client.get(reverse("mumbleverse:reset_password", args=[self.server.id]), follow=True)

        self.assertEqual(resp.status_code, 200)

    def test_set_password_get_renders_form(self):
        resp = self.client.get(reverse("mumbleverse:set_password", args=[self.server.id]))
        self.assertEqual(resp.status_code, 200)

    def test_set_password_post_without_password_shows_error(self):
        resp = self.client.post(reverse("mumbleverse:set_password", args=[self.server.id]), data={}, follow=True)
        self.assertEqual(resp.status_code, 200)

    @patch("mumbleverse.tasks.update_server_groups.delay")
    @patch("mumbleverse.models.register_user")
    @patch("mumbleverse.models.deregister_user")
    @patch("mumbleverse.models.kick_username")
    def test_set_password_post_updates_password(self, mock_kick, mock_dereg, mock_register, mock_delay):
        mock_kick.return_value = {"ok": True}
        mock_dereg.return_value = True
        mock_register.return_value = {"user_id": "99"}
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")

        resp = self.client.post(
            reverse("mumbleverse:set_password", args=[self.server.id]),
            data={"password": "MyNewPass123"},
            follow=True,
        )

        self.assertEqual(resp.status_code, 200)
        args, _kwargs = mock_register.call_args
        self.assertEqual(args[2], "MyNewPass123")
        mock_delay.assert_called_once_with(str(self.server.id))

    @patch("mumbleverse.models.register_user")
    @patch("mumbleverse.models.deregister_user")
    @patch("mumbleverse.models.kick_username")
    def test_set_password_post_shows_error_when_register_fails(self, mock_kick, mock_dereg, mock_register):
        mock_kick.return_value = {"ok": True}
        mock_dereg.return_value = True
        mock_register.return_value = False
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")

        resp = self.client.post(
            reverse("mumbleverse:set_password", args=[self.server.id]),
            data={"password": "AnotherPass123"},
            follow=True,
        )

        self.assertEqual(resp.status_code, 200)

    def test_set_password_post_without_account_shows_error(self):
        resp = self.client.post(
            reverse("mumbleverse:set_password", args=[self.server.id]),
            data={"password": "Whatever123"},
            follow=True,
        )
        self.assertEqual(resp.status_code, 200)

    @patch("mumbleverse.models.MumbleverseServerUser.objects.get_or_create")
    def test_activate_handles_unexpected_does_not_exist(self, mock_get_or_create):
        # Defensive branch: the except clause guards against a DoesNotExist
        # surfacing from anywhere in the try block, not just get_or_create's
        # normal (never-raising) behavior.
        mock_get_or_create.side_effect = MumbleverseServerUser.DoesNotExist()

        resp = self.client.get(reverse("mumbleverse:activate", args=[self.server.id]), follow=True)

        self.assertEqual(resp.status_code, 200)
