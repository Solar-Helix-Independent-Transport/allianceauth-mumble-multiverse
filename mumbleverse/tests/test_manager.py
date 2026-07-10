"""Tests for the visible_to queryset's corp/alliance/faction fallback branches."""

# Django
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership
from allianceauth.eveonline.models import EveCharacter, EveCorporationInfo
from allianceauth.tests.auth_utils import AuthUtils

from ..models import MumbleverseServer


class TestVisibleToFallbackBranches(TestCase):
    """A main character whose corp/alliance/faction rows don't exist locally
    should not blow up visible_to(); it should just skip those Q filters."""

    @classmethod
    def setUpTestData(cls):
        cls.corp = EveCorporationInfo.objects.create(
            corporation_id=900, corporation_name='NoLink Corp', corporation_ticker='NLK', ceo_id=9, member_count=1
        )
        cls.char = EveCharacter.objects.create(
            character_id=900,
            character_name='NoLink Char',
            corporation_id=901,  # deliberately not matching any EveCorporationInfo row
            corporation_name='Unlinked Corp',
            corporation_ticker='UNL',
            alliance_id=902,  # no matching EveAllianceInfo row
            alliance_name='Unlinked Alliance',
            alliance_ticker='UNA',
            faction_id=903,  # no matching EveFactionInfo row
            faction_name='Unlinked Faction',
        )
        cls.user = AuthUtils.create_user('UnlinkedUser')
        cls.user.profile.main_character = cls.char
        CharacterOwnership.objects.create(user=cls.user, character=cls.char, owner_hash="unlinkedhash")
        cls.user.profile.save()
        cls.user.profile.refresh_from_db()
        cls.access_perm = Permission.objects.get_by_natural_key('basic_access', 'mumbleverse', 'general')
        cls.user.user_permissions.add(cls.access_perm)

    def test_visible_to_does_not_raise_with_unlinked_corp_alliance_faction(self):
        MumbleverseServer.objects.create(name="unlinked-server")
        # Should not raise DoesNotExist for corp/alliance/faction lookups.
        result = list(MumbleverseServer.objects.visible_to(self.user))
        self.assertEqual(result, [])

    @override_settings(DEBUG=True)
    def test_visible_to_debug_logging_branch(self):
        MumbleverseServer.objects.create(name="unlinked-server-debug")
        result = list(MumbleverseServer.objects.visible_to(self.user))
        self.assertEqual(result, [])
