"""Tests for the multi-server services-hook registration and lifecycle."""

# Standard Library
from unittest.mock import patch

# Django
from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase

# Alliance Auth
from allianceauth import hooks
from allianceauth.authentication.models import CharacterOwnership
from allianceauth.eveonline.models import EveCharacter, EveCorporationInfo
from allianceauth.services.hooks import ServicesHook
from allianceauth.tests.auth_utils import AuthUtils

from ..auth_hooks import MumbleverseService, add_del_callback, filters
from ..models import (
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
    CharacterOwnership.objects.create(user=user, character=char, owner_hash=f"hookhash{char_id}")
    user.profile.save()
    user.profile.refresh_from_db()
    return char, user


def mumbleverse_hooks():
    return [h for h in hooks._hooks.get("services_hook", []) if issubclass(h, MumbleverseService)]


class TestAddDelCallback(TestCase):

    def test_registers_hook_for_new_server(self):
        server = MumbleverseServer.objects.create(name="hook-server")
        sids = {h.sid for h in mumbleverse_hooks()}
        self.assertIn(server.id, sids)

    def test_removes_hook_for_deleted_server(self):
        server = MumbleverseServer.objects.create(name="hook-server-2")
        self.assertIn(server.id, {h.sid for h in mumbleverse_hooks()})

        server_id = server.id
        server.delete()

        self.assertNotIn(server_id, {h.sid for h in mumbleverse_hooks()})

    def test_no_duplicate_hooks_on_repeated_calls(self):
        server = MumbleverseServer.objects.create(name="hook-server-3")
        add_del_callback()
        add_del_callback()
        matching = [h for h in mumbleverse_hooks() if h.sid == server.id]
        self.assertEqual(len(matching), 1)

    def test_non_mumbleverse_hooks_are_preserved(self):
        class OtherService(ServicesHook):
            pass

        hooks._hooks.setdefault("services_hook", []).append(OtherService)
        try:
            MumbleverseServer.objects.create(name="hook-server-4")
            self.assertIn(OtherService, hooks._hooks.get("services_hook", []))
        finally:
            hooks._hooks["services_hook"] = [
                h for h in hooks._hooks.get("services_hook", []) if h is not OtherService
            ]

    def test_filters_hook_returns_active_filter(self):
        self.assertEqual(filters(), [MumbleverseServerActiveFilter])


class TestMumbleverseService(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.corp = EveCorporationInfo.objects.create(
            corporation_id=500, corporation_name='C5', corporation_ticker='C5T', ceo_id=5, member_count=1
        )
        cls.char, cls.user = create_char_and_user(500, 'Char5', cls.corp, 'HookUser')
        cls.server = MumbleverseServer.objects.create(name="hook-service-server")

    def _service(self):
        svc = MumbleverseService()
        svc.sid = self.server.id
        svc.server_name = self.server.name
        return svc

    def test_service_active_for_user_false_without_permission(self):
        svc = self._service()
        self.assertFalse(svc.service_active_for_user(self.user))

    def test_service_active_for_user_true_with_global_access(self):
        access_perm = Permission.objects.get_by_natural_key('basic_access', 'mumbleverse', 'general')
        all_perm = Permission.objects.get_by_natural_key('global_access', 'mumbleverse', 'general')
        self.user.user_permissions.add(access_perm, all_perm)
        svc = self._service()
        self.assertTrue(svc.service_active_for_user(self.user))

    @patch("mumbleverse.auth_hooks.disable_server_user.delay")
    def test_validate_user_deletes_when_account_exists_but_no_access(self, mock_delay):
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="x")
        svc = self._service()

        svc.validate_user(self.user)

        mock_delay.assert_called_once_with(self.server.id, self.user.id)

    @patch("mumbleverse.auth_hooks.disable_server_user.delay")
    def test_validate_user_noop_without_account(self, mock_delay):
        svc = self._service()

        svc.validate_user(self.user)

        mock_delay.assert_not_called()

    def test_render_services_ctrl_empty_without_access(self):
        svc = self._service()
        request = RequestFactory().get("/")
        request.user = self.user
        self.assertEqual(svc.render_services_ctrl(request), "")

    @patch("mumbleverse.auth_hooks.update_server_groups.delay")
    def test_update_all_groups_calls_provider_task(self, mock_delay):
        svc = self._service()
        svc.update_all_groups()
        mock_delay.assert_called_once_with(self.server.id)

    def test_render_services_ctrl_renders_without_registered_account(self):
        # User has access to the server but hasn't activated an account yet.
        access_perm = Permission.objects.get_by_natural_key('basic_access', 'mumbleverse', 'general')
        all_perm = Permission.objects.get_by_natural_key('global_access', 'mumbleverse', 'general')
        self.user.user_permissions.add(access_perm, all_perm)
        svc = self._service()
        request = RequestFactory().get("/")
        request.user = self.user

        output = svc.render_services_ctrl(request)

        self.assertNotIn("connected-name", output)

    def test_render_services_ctrl_renders_with_access(self):
        access_perm = Permission.objects.get_by_natural_key('basic_access', 'mumbleverse', 'general')
        all_perm = Permission.objects.get_by_natural_key('global_access', 'mumbleverse', 'general')
        self.user.user_permissions.add(access_perm, all_perm)
        MumbleverseServerUser.objects.create(server=self.server, user=self.user, uid="1", username="connected-name")
        svc = self._service()
        request = RequestFactory().get("/")
        request.user = self.user

        output = svc.render_services_ctrl(request)

        self.assertIn("connected-name", output)
