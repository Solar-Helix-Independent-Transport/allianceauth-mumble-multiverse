"""Tests for MumbleverseServerUser and related model methods."""

# Standard Library
from unittest.mock import patch

# Django
from django.test import TestCase

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership
from allianceauth.eveonline.models import EveCharacter, EveCorporationInfo
from allianceauth.tests.auth_utils import AuthUtils

from ..models import (
    MumbleverseGlobalConfig,
    MumbleverseManager,
    MumbleverseServer,
    MumbleverseServerActiveFilter,
    MumbleverseServerUser,
)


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


class TestMumbleverseServerUser(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.corp = EveCorporationInfo.objects.create(
            corporation_id=100,
            corporation_name='Test Corp',
            corporation_ticker='TST',
            ceo_id=1,
            member_count=1,
        )
        cls.char, cls.user = create_char_and_user(100, 'Test Character', cls.corp, 'ModelTestUser')
        cls.server = MumbleverseServer.objects.create(
            name="Test Server", api_url="http://mumble.example", api_key="key"
        )

    def test_user_has_account_false_when_no_row(self):
        self.assertFalse(MumbleverseServerUser.user_has_account(self.server.id, self.user.id))

    def test_user_has_account_true_when_row_exists(self):
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="test")
        self.assertTrue(MumbleverseServerUser.user_has_account(self.server.id, self.user.id))

    def test_update_password_with_explicit_password_sets_credentials(self):
        mu = MumbleverseServerUser(server=self.server, user=self.user, uid="1", username="test")
        mu.update_password("explicit-pass")
        self.assertEqual(mu.credentials, {"username": "test", "password": "explicit-pass"})

    def test_reset_password_generates_random_password(self):
        mu = MumbleverseServerUser(server=self.server, user=self.user, uid="1", username="test")
        mu.reset_password()
        self.assertEqual(mu.credentials["username"], "test")
        self.assertEqual(len(mu.credentials["password"]), 16)

    @patch("mumbleverse.models.register_user")
    def test_register_user_success_sets_uid_and_saves(self, mock_register):
        mock_register.return_value = {"user_id": "42"}
        mu = MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="0", username="test")
        result = mu.register_user("pw")
        self.assertTrue(result)
        mu.refresh_from_db()
        self.assertEqual(mu.uid, "42")

    @patch("mumbleverse.models.register_user")
    def test_register_user_failure_returns_false(self, mock_register):
        mock_register.return_value = False
        mu = MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="0", username="test")
        result = mu.register_user("pw")
        self.assertFalse(result)

    @patch("mumbleverse.models.kick_username")
    def test_kick_user_calls_provider(self, mock_kick):
        mock_kick.return_value = {"ok": True}
        mu = MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="test")
        result = mu.kick_user("reason")
        mock_kick.assert_called_once_with(self.server, "test", "reason")
        self.assertEqual(result, {"ok": True})

    @patch("mumbleverse.models.deregister_user")
    def test_deregister_user_calls_provider(self, mock_dereg):
        mock_dereg.return_value = True
        mu = MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="test")
        result = mu.deregister_user()
        mock_dereg.assert_called_once_with(self.server, "1", "test")
        self.assertTrue(result)

    def test_build_username_uses_name_formatter(self):
        mu = MumbleverseServerUser(server=self.server, user=self.user, uid="1", username="old")
        name = mu.build_username()
        self.assertIn("Test Character", name)

    def test_update_username_saves_new_name(self):
        mu = MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="old")
        mu.update_username()
        mu.refresh_from_db()
        self.assertIn("Test Character", mu.username)

    def test_server_str(self):
        self.assertIn(self.server.name, str(self.server))
        self.assertIn(str(self.server.mumble_virtual_server_id), str(self.server))

    def test_server_user_str(self):
        mu = MumbleverseServerUser(server=self.server, user=self.user, uid="1", username="a-name")
        self.assertEqual(str(mu), "a-name")

    def test_get_username_uses_main_character(self):
        self.assertEqual(MumbleverseManager.get_username(self.user), "Test Character")

    def test_sanitise_username_replaces_spaces(self):
        self.assertEqual(MumbleverseManager.sanitise_username("A B C"), "A_B_C")

    def test_generate_random_pass_length(self):
        self.assertEqual(len(MumbleverseManager.generate_random_pass()), 16)

    def test_user_exists(self):
        self.assertFalse(MumbleverseServerUser.objects.user_exists("nope"))
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="exists-check")
        self.assertTrue(MumbleverseServerUser.objects.user_exists("exists-check"))


class TestMumbleverseGlobalConfig(TestCase):

    def test_str_without_master(self):
        config = MumbleverseGlobalConfig.get_solo()
        self.assertIn("Global Config", str(config))

    def test_str_with_master(self):
        server = MumbleverseServer.objects.create(name="global-config-master")
        config = MumbleverseGlobalConfig.get_solo()
        config.master_server = server
        config.save()
        self.assertIn(server.name, str(config))


class TestMumbleverseServerActiveFilter(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.corp = EveCorporationInfo.objects.create(
            corporation_id=200, corporation_name='Corp2', corporation_ticker='CP2', ceo_id=2, member_count=1
        )
        cls.char, cls.user = create_char_and_user(200, 'Char2', cls.corp, 'FilterUser')
        cls.server = MumbleverseServer.objects.create(name="Filter Server")

    def test_filter_fails_without_account(self):
        f = MumbleverseServerActiveFilter.objects.create(name="f", description="d", server=self.server)
        self.assertFalse(f.process_filter(self.user))

    def test_filter_passes_with_account(self):
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="9", username="x")
        f = MumbleverseServerActiveFilter.objects.create(name="f", description="d", server=self.server)
        self.assertTrue(f.process_filter(self.user))

    def test_reversed_filter_passes_without_account(self):
        f = MumbleverseServerActiveFilter.objects.create(
            name="f", description="d", server=self.server, reversed_logic=True
        )
        self.assertTrue(f.process_filter(self.user))

    def test_reversed_filter_fails_with_account(self):
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="9", username="x")
        f = MumbleverseServerActiveFilter.objects.create(
            name="f", description="d", server=self.server, reversed_logic=True
        )
        self.assertFalse(f.process_filter(self.user))

    def test_filter_str(self):
        f = MumbleverseServerActiveFilter(name="f", description="d", server=self.server)
        self.assertEqual(str(f), "f: d")

    def test_process_filter_returns_false_on_unexpected_error(self):
        f = MumbleverseServerActiveFilter.objects.create(name="f", description="d", server=self.server)
        with patch.object(f, "audit_filter", side_effect=RuntimeError("boom")):
            self.assertFalse(f.process_filter(self.user))
