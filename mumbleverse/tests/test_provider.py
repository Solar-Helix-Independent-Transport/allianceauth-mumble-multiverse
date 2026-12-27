"""Tests for the httpx-based Mumble-auth-rest API client."""

# Standard Library
from unittest.mock import MagicMock, patch

# Third Party
from httpx import ConnectError

# Django
from django.contrib.auth.models import Group
from django.test import TestCase

# Alliance Auth
from allianceauth.tests.auth_utils import AuthUtils

from .. import provider
from ..models import MumbleverseServer, MumbleverseServerUser


class FakeServer:
    api_url = "http://mumble.example"
    api_key = "secret-key"
    mumble_virtual_server_id = 1

    class mumbleverseserveruser_set:
        @staticmethod
        def all():
            return []


def make_response(status_code, json_data=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data or {}
    return resp


class TestProviderSuccessPaths(TestCase):

    @patch("mumbleverse.provider.get")
    def test_get_groups_success(self, mock_get):
        mock_get.return_value = make_response(200, {"groups": []})
        result = provider.get_groups(FakeServer())
        self.assertEqual(result, {"groups": []})

    @patch("mumbleverse.provider.post")
    def test_set_groups_success(self, mock_post):
        mock_post.return_value = make_response(200, {"ok": True})
        result = provider.set_groups(FakeServer())
        self.assertEqual(result, {"ok": True})

    @patch("mumbleverse.provider.post")
    def test_register_user_success(self, mock_post):
        mock_post.return_value = make_response(200, {"user_id": "5"})
        result = provider.register_user(FakeServer(), "someuser", "somepass")
        self.assertEqual(result, {"user_id": "5"})

    @patch("mumbleverse.provider.delete")
    def test_deregister_user_success(self, mock_delete):
        mock_delete.return_value = make_response(200, {"ok": True})
        result = provider.deregister_user(FakeServer(), 5, "someuser")
        self.assertEqual(result, {"ok": True})

    @patch("mumbleverse.provider.get")
    def test_get_channels_success(self, mock_get):
        mock_get.return_value = make_response(200, {"channels": [{"name": "Root"}]})
        result = provider.get_channels(FakeServer())
        self.assertEqual(result, [{"name": "Root"}])

    @patch("mumbleverse.provider.post")
    def test_set_channels_success(self, mock_post):
        mock_post.return_value = make_response(200, {"channels_created": 1})
        result = provider.set_channels(FakeServer(), [{"name": "Root"}])
        self.assertEqual(result, {"channels_created": 1})

    @patch("mumbleverse.provider.delete")
    def test_kick_username_success(self, mock_delete):
        mock_delete.return_value = make_response(200, {"ok": True})
        result = provider.kick_username(FakeServer(), "someuser")
        self.assertEqual(result, {"ok": True})


class TestProviderFailurePaths(TestCase):

    @patch("mumbleverse.provider.get")
    def test_get_groups_bad_status_returns_false(self, mock_get):
        mock_get.return_value = make_response(500)
        self.assertFalse(provider.get_groups(FakeServer()))

    @patch("mumbleverse.provider.post")
    def test_register_user_bad_status_returns_false(self, mock_post):
        mock_post.return_value = make_response(401)
        self.assertFalse(provider.register_user(FakeServer(), "u", "p"))

    @patch("mumbleverse.provider.get")
    def test_get_channels_bad_status_returns_false(self, mock_get):
        mock_get.return_value = make_response(404)
        self.assertFalse(provider.get_channels(FakeServer()))

    @patch("mumbleverse.provider.post")
    def test_set_channels_bad_status_returns_false(self, mock_post):
        mock_post.return_value = make_response(500)
        self.assertFalse(provider.set_channels(FakeServer(), []))

    @patch("mumbleverse.provider.delete")
    def test_kick_username_bad_status_returns_false(self, mock_delete):
        mock_delete.return_value = make_response(404)
        self.assertFalse(provider.kick_username(FakeServer(), "u"))

    @staticmethod
    def _connect_error():
        # A real ConnectError always has .request set by the httpx client before
        # being raised; simulate that so the error-logging code path works as in production.
        error = ConnectError("boom")
        error.request = MagicMock()
        return error

    @patch("mumbleverse.provider.get")
    def test_connect_error_is_caught_and_returns_false(self, mock_get):
        mock_get.side_effect = self._connect_error()
        self.assertFalse(provider.get_groups(FakeServer()))

    @patch("mumbleverse.provider.post")
    def test_connect_error_on_register_returns_false(self, mock_post):
        mock_post.side_effect = self._connect_error()
        self.assertFalse(provider.register_user(FakeServer(), "u", "p"))

    @patch("mumbleverse.provider.post")
    def test_set_groups_bad_status_returns_false(self, mock_post):
        mock_post.return_value = make_response(500)
        self.assertFalse(provider.set_groups(FakeServer()))

    @patch("mumbleverse.provider.delete")
    def test_deregister_user_bad_status_returns_false(self, mock_delete):
        mock_delete.return_value = make_response(500)
        self.assertFalse(provider.deregister_user(FakeServer(), 1, "u"))

    @patch("mumbleverse.provider.delete")
    def test_deregister_user_already_gone_is_success(self, mock_delete):
        mock_delete.return_value = make_response(404, {"error": "User Not Found"})
        self.assertTrue(provider.deregister_user(FakeServer(), 1, "u"))

    @patch("mumbleverse.provider.delete")
    def test_deregister_user_other_404s_are_failures(self, mock_delete):
        # A wrong server id or api url must not look like the user was deleted
        mock_delete.return_value = make_response(404, {"error": "Server Not Found"})
        self.assertFalse(provider.deregister_user(FakeServer(), 1, "u"))

        mock_delete.return_value.json.side_effect = ValueError("not json")
        self.assertFalse(provider.deregister_user(FakeServer(), 1, "u"))


class TestSetGroupsWithRealData(TestCase):
    """set_groups builds its payload by walking real DB relations, unlike the
    other provider functions - exercise that with an actual server/user/group."""

    def test_builds_group_payload_from_registered_users(self):
        server = MumbleverseServer.objects.create(name="group-payload-server")
        user = AuthUtils.create_user("GroupPayloadUser")
        group = Group.objects.create(name="Payload Group")
        user.groups.add(group)
        MumbleverseServerUser.objects.create(server=server, user=user, uid="uid-1", username="x")

        with patch("mumbleverse.provider.post") as mock_post:
            mock_post.return_value = make_response(200, {"ok": True})
            result = provider.set_groups(server)

        self.assertEqual(result, {"ok": True})
        sent_json = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent_json, [{"name": "Payload Group", "users": ["uid-1"]}])

    def test_merges_multiple_users_sharing_a_group(self):
        server = MumbleverseServer.objects.create(name="group-payload-server-2")
        group = Group.objects.create(name="Shared Group")
        user_a = AuthUtils.create_user("SharedGroupUserA")
        user_b = AuthUtils.create_user("SharedGroupUserB")
        user_a.groups.add(group)
        user_b.groups.add(group)
        MumbleverseServerUser.objects.create(server=server, user=user_a, uid="uid-a", username="a")
        MumbleverseServerUser.objects.create(server=server, user=user_b, uid="uid-b", username="b")

        with patch("mumbleverse.provider.post") as mock_post:
            mock_post.return_value = make_response(200, {"ok": True})
            provider.set_groups(server)

        sent_json = mock_post.call_args.kwargs["json"]
        self.assertEqual(sent_json, [{"name": "Shared Group", "users": ["uid-a", "uid-b"]}])
