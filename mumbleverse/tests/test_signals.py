"""Tests for the m2m_changed access-control signal handler."""

# Standard Library
from unittest.mock import patch

# Django
from django.test import TestCase

# Alliance Auth
from allianceauth.authentication.models import State

from ..models import MumbleverseServer


class TestPermsChangeSignal(TestCase):

    @patch("mumbleverse.signals.check_all_users_in_server.delay")
    def test_removing_state_access_triggers_check(self, mock_delay):
        server = MumbleverseServer.objects.create(name="sig-server")
        member = State.objects.get(name="Member")
        server.state_access.add(member)
        mock_delay.reset_mock()

        server.state_access.remove(member)

        mock_delay.assert_called_once_with(server.id)

    @patch("mumbleverse.signals.check_all_users_in_server.delay")
    def test_adding_state_access_does_not_trigger_check(self, mock_delay):
        server = MumbleverseServer.objects.create(name="sig-server-2")
        member = State.objects.get(name="Member")

        server.state_access.add(member)

        mock_delay.assert_not_called()
