"""Tests for the dashboard status strip and the checks behind it."""

# Standard Library
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

# Third Party
from httpx import ReadTimeout

# Django
from django.contrib.auth.models import Group, Permission, User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

# Alliance Auth
from allianceauth.tests.auth_utils import AuthUtils

from .. import status, tasks
from ..app_settings import (
    MUMBLEVERSE_DASHBOARD_ORDER,
    MUMBLEVERSE_STATUS_TASK_PRIORITY,
)
from ..auth_hooks import register_dashboard_status
from ..models import MumbleverseServer, MumbleverseServerUser
from .test_provider import make_response


class StatusTestCase(TestCase):

    def add_server(self, name, **kwargs):
        server = MumbleverseServer.objects.create(
            name=name, api_url="http://status.example", mumble_url="mumble.example:64738", **kwargs)
        self.addCleanup(cache.delete_many, [
            status._key(server.id), status._history_key(server.id), status._offline_key(server.id)
        ])
        return server

    def check(self, server, response):
        with patch("mumbleverse.provider.get", **response) as mock_get:
            tasks.update_server_status(server.id)
        return mock_get


class TestStatusCheck(StatusTestCase):

    def setUp(self):
        self.server = self.add_server("Status")

    def assert_state(self, response, state, users=None):
        self.check(self.server, response)
        result = status.get_status(self.server.id)
        self.assertEqual((result["state"], result["users"]), (state, users))

    def test_online_with_and_without_users(self):
        for count in (12, 0):
            self.assert_state({"return_value": make_response(200, {"user_count": count})}, status.ONLINE, count)

    def test_offline_when_the_api_cannot_reach_mumble(self):
        self.assert_state({"return_value": make_response(503, {"status": "NOTOK"})}, status.OFFLINE)

    def test_unknown_without_a_usable_answer(self):
        for name, response in {
            "bad key": {"return_value": make_response(401, {"detail": "Unauthorized"})},
            "proxy error": {"return_value": make_response(503)},
            "wrong app": {"return_value": make_response(200, {"hello": "world"})},
            "timeout": {"side_effect": ReadTimeout("slow")},
        }.items():
            with self.subTest(name):
                self.assert_state(response, status.UNKNOWN)

    def test_never_checked_or_expired_is_unknown(self):
        self.assertEqual(status.get_status(self.server.id)["state"], status.UNKNOWN)
        with patch("mumbleverse.status.cache.set") as mock_set:
            self.check(self.server, {"return_value": make_response(503, {"status": "NOTOK"})})
        self.assertEqual(mock_set.call_args.args[2], 180)

    def check_at(self, minutes, response):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=minutes)
        with patch("mumbleverse.status.timezone.now", return_value=now):
            self.check(self.server, {"return_value": response})
            return status.get_history(self.server.id)

    def test_history_keeps_the_peak_of_each_15_minutes_for_7_days(self):
        def online(users):
            return make_response(200, {"user_count": users})

        self.check_at(0, online(5))
        self.check_at(1, online(9))
        history = self.check_at(14, online(2))
        self.assertEqual(len(history), 672)
        self.assertEqual(history[-2:], [None, 9])

        # Offline is a gap, nobody connected is a zero
        self.check_at(15, make_response(503, {"status": "NOTOK"}))
        self.assertEqual(self.check_at(30, online(0))[-3:], [9, None, 0])

        week = 7 * 24 * 60
        self.assertEqual(self.check_at(week - 15, online(1))[0], 9)
        history = self.check_at(week, online(1))
        self.assertNotIn(9, history)
        self.assertEqual(len(cache.get(status._history_key(self.server.id))), 3)

    def test_offline_history_only_counts_confirmed_outages(self):
        self.check_at(0, make_response(503, {"status": "NOTOK"}))
        self.check_at(15, make_response(401))
        self.check_at(30, make_response(200, {"user_count": 3}))
        self.check_at(31, make_response(503, {"status": "NOTOK"}))
        now = datetime(2026, 1, 1, 0, 32, tzinfo=timezone.utc)
        with patch("mumbleverse.status.timezone.now", return_value=now):
            offline = status.get_offline(self.server.id)
            self.assertEqual(status.get_history(self.server.id)[-3:], [None, None, 3])
        self.assertEqual(len(offline), 672)
        self.assertEqual(offline[-4:], [False, True, False, True])

        self.check_at(7 * 24 * 60, make_response(503, {"status": "NOTOK"}))
        self.assertEqual(len(cache.get(status._offline_key(self.server.id))), 2)

    def test_only_active_servers_are_checked(self):
        inactive = self.add_server("Inactive", active=False)
        with patch("mumbleverse.tasks.update_server_status.delay") as delay:
            tasks.update_all_server_status()
        checked = [c.args[0] for c in delay.call_args_list]
        self.assertIn(self.server.id, checked)
        self.assertNotIn(inactive.id, checked)

    def test_priority_setting_is_used(self):
        for task in (tasks.update_all_server_status, tasks.update_server_status):
            self.assertEqual(task.priority, MUMBLEVERSE_STATUS_TASK_PRIORITY)


class TestDashboard(StatusTestCase):

    def setUp(self):
        self.user = AuthUtils.create_user("dash-user")
        AuthUtils.add_main_character(self.user, "Dash", "8001", corp_id="1", corp_name="Corp", corp_ticker="CORP")
        self.user.user_permissions.add(Permission.objects.get(codename="basic_access"))
        self.group = Group.objects.create(name="Dash group")
        self.user.groups.add(self.group)
        self.user = User.objects.get(pk=self.user.pk)
        self.client.force_login(self.user)

    def open(self):
        with patch("mumbleverse.provider.get") as mock_get:
            response = self.client.get(reverse("authentication:dashboard"))
        mock_get.assert_not_called()
        self.assertEqual(response.status_code, 200)
        return response

    def test_hidden_without_any_servers_to_show(self):
        self.add_server("Not for you")
        self.add_server("Switched off", active=False).group_access.add(self.group)
        self.assertNotContains(self.open(), "mumbleverse-dashboard-status")

    def test_shows_only_accessible_servers_once(self):
        server = self.add_server("<b>Main</b>")
        server.group_access.add(self.group)
        server.state_access.add(self.user.profile.state)
        self.add_server("Not for you")
        response = self.open()
        self.assertContains(response, "<strong>&lt;b&gt;Main&lt;/b&gt;</strong>", count=1)
        self.assertNotContains(response, "Not for you")
        self.assertContains(response, "Unknown")
        self.assertContains(response, "Not checked recently")
        self.assertContains(response, "border-left-color: var(--bs-secondary)")

    def test_shows_status_and_eve_time(self):
        server = self.add_server("Main")
        server.group_access.add(self.group)
        with patch("mumbleverse.status.timezone.now", return_value=datetime(2026, 1, 1, 14, 32, tzinfo=timezone.utc)):
            self.check(server, {"return_value": make_response(200, {"user_count": 0})})
        response = self.open()
        self.assertContains(response, "Online</span>")
        self.assertContains(response, "0 connected")
        self.assertContains(response, "aa-callout-success")
        self.assertContains(response, "Checked 14:32 EVE")

        self.check(server, {"return_value": make_response(503, {"status": "NOTOK"})})
        response = self.open()
        self.assertContains(response, "Offline</span>")
        self.assertContains(response, "aa-callout-danger")
        self.assertNotContains(response, " connected")

    def test_chart_draws_history_with_gaps(self):
        server = self.add_server("Main")
        server.group_access.add(self.group)
        self.assertNotContains(self.open(), "<svg viewBox")
        with patch("mumbleverse.dashboard.get_history", return_value=[0, 10, None, 5]):
            response = self.open()
        self.assertContains(response, 'd="M0 38.0h0L1 2.0M3 20.0h0"')
        self.assertContains(response, "Peak 10")
        self.assertContains(response, 'data-points="[0,10,null,5]"')
        with patch("mumbleverse.dashboard.get_history", return_value=[0, 0]):
            self.assertContains(self.open(), "Peak 0")

    def test_chart_shades_outages(self):
        server = self.add_server("Main")
        server.group_access.add(self.group)
        with patch("mumbleverse.dashboard.get_history", return_value=[4, None, None, 4, None]), \
                patch("mumbleverse.dashboard.get_offline", return_value=[False, True, True, False, False]):
            response = self.open()
        self.assertContains(response, 'd="M0.5 0h2v40h-2z"')
        self.assertContains(response, 'data-offline="[1,2]"')
        self.assertContains(response, "Includes offline periods")

        # Offline ever since checks began
        self.check(server, {"return_value": make_response(503, {"status": "NOTOK"})})
        self.assertContains(self.open(), "Peak 0")

    def test_join_needs_an_account_whatever_the_state(self):
        server = self.add_server("Main")
        server.group_access.add(self.group)
        self.assertNotContains(self.open(), "mumble://")
        MumbleverseServerUser.objects.create(server=server, user=self.user, uid="1", username="[CORP] Dash")
        self.assertContains(self.open(), 'href="mumble://%5BCORP%5D%20Dash@mumble.example:64738"')

    def test_hook_uses_the_order_setting(self):
        self.assertEqual(register_dashboard_status().order, MUMBLEVERSE_DASHBOARD_ORDER)
