"""
Regression tests for bugs found in the Auth <-> Mumble flow.

TestHarness checks the fakes themselves.
"""

# Django
from django.contrib.auth.models import Group, Permission, User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

# Alliance Auth
from allianceauth import hooks
from allianceauth.authentication.models import CharacterOwnership
from allianceauth.eveonline.models import EveCharacter
from allianceauth.notifications.models import Notification
from allianceauth.tests.auth_utils import AuthUtils

from .. import tasks
from ..auth_hooks import MumbleverseService
from ..models import (
    MumbleverseGlobalConfig,
    MumbleverseServer,
    MumbleverseServerUser,
)
from .fake_mumble import FakeCelery, FakeNetwork


class FlowTestCase(TestCase):

    def setUp(self):
        # Creating a server registers a service hook globally; undo that afterwards.
        saved_hooks = list(hooks._hooks.get("services_hook", []))
        self.addCleanup(hooks._hooks.__setitem__, "services_hook", saved_hooks)

        self.network = FakeNetwork()
        self.celery = FakeCelery()
        for p in self.network.patches() + self.celery.patches():
            p.start()
            self.addCleanup(p.stop)

        self.server, self.mumble = self.add_server("main")
        self.next_id = 5000

    def add_server(self, name):
        url = f"http://{name}.example"
        return MumbleverseServer.objects.create(name=name, api_url=url), self.network.add(url)

    def add_user(self, character_name, access=True):
        self.next_id += 1
        user = AuthUtils.create_user(f"user{self.next_id}")
        character = EveCharacter.objects.create(
            character_id=self.next_id,
            character_name=character_name,
            corporation_id=1,
            corporation_name="Corp",
            corporation_ticker="CORP",
        )
        CharacterOwnership.objects.create(user=user, character=character, owner_hash=str(self.next_id))
        user.profile.main_character = character
        user.profile.save()
        if access:
            self.grant_access(user)
        self.celery.queue.clear()
        self.celery.locks.clear()
        return self.reload(user)

    @staticmethod
    def reload(user):
        # Permissions are cached on the instance
        return User.objects.get(pk=user.pk)

    @staticmethod
    def access_permissions():
        return Permission.objects.filter(
            content_type__app_label="mumbleverse", codename__in=["basic_access", "global_access"]
        )

    def grant_access(self, user):
        user.user_permissions.add(*self.access_permissions())

    def revoke_access(self, user):
        """Remove access and let Auth validate the user, as it does on a permission change."""
        user.user_permissions.remove(*self.access_permissions())
        self.service().validate_user(self.reload(user))

    def service(self):
        for hook in hooks._hooks["services_hook"]:
            if issubclass(hook, MumbleverseService) and hook.sid == self.server.id:
                return hook()
        raise AssertionError("Service hook not registered")

    def click(self, user, view, **post):
        self.client.force_login(user)
        url = reverse(f"mumbleverse:{view}", args=[self.server.id])
        return self.client.post(url, post) if post else self.client.get(url)

    def activate(self, user):
        """Activate, let the follow-up group sync finish, and return the credentials shown."""
        credentials = dict(self.click(user, "activate").context["credentials"])
        self.celery.run_all()
        return credentials

    def account(self, user):
        return MumbleverseServerUser.objects.filter(server=self.server, user=user).first()


class TestHarness(FlowTestCase):

    def test_normal_lifecycle(self):
        user = self.add_user("Alice")
        user.groups.add(Group.objects.create(name="Members"))

        credentials = self.activate(user)
        self.assertTrue(self.mumble.can_login(**credentials))
        self.assertEqual(self.mumble.group_names("Members"), ["[CORP] Alice"])

        self.revoke_access(user)
        self.celery.run_all()
        self.assertEqual(self.mumble.names(), [])
        self.assertIsNone(self.account(user))


class TestReusedUserIds(FlowTestCase):
    """Issue 1: Murmur reuses ids, and Auth acts on ids it should no longer trust."""

    def setUp(self):
        super().setUp()
        self.alice = self.add_user("Alice")
        self.bob = self.add_user("Bob")
        self.alice.groups.add(Group.objects.create(name="Directors"))
        self.activate(self.alice)

        # Alice is deleted from Mumble, but the reply never reaches Auth.
        self.mumble.delete_faults = ["timeout after delete"]
        self.revoke_access(self.alice)
        self.celery.run_next()
        self.assertEqual(self.mumble.names(), [])

    def test_retried_delete_does_not_remove_another_user(self):
        # Bob registers before the retry, and Murmur gives him Alice's old id.
        self.click(self.bob, "activate")
        self.celery.run_all()
        self.assertEqual(self.mumble.names(), ["[CORP] Bob"])

    def test_new_user_does_not_inherit_groups(self):
        self.click(self.bob, "activate")
        self.celery.queue = [t for t in self.celery.queue if t[0].name == tasks.update_server_groups.name]
        self.celery.run_all()
        self.assertEqual(self.mumble.group_names("Directors"), [])


class TestAccountMissingFromMumble(FlowTestCase):
    """Issue 2: an account already gone from Mumble can never be removed from Auth."""

    def setUp(self):
        super().setUp()
        self.user = self.add_user("Alice")
        self.activate(self.user)
        self.mumble.remove(int(self.account(self.user).uid))

    def test_user_can_deactivate(self):
        self.click(self.user, "deactivate")
        self.assertIsNone(self.account(self.user))

    def test_revoking_access_removes_account(self):
        self.revoke_access(self.user)
        self.celery.run_all()
        self.assertIsNone(self.account(self.user))


class TestGroupSync(FlowTestCase):

    def setUp(self):
        super().setUp()
        self.group = Group.objects.create(name="Directors")
        self.alice = self.add_user("Alice")
        self.bob = self.add_user("Bob")
        self.alice.groups.add(self.group)
        self.bob.groups.add(self.group)
        self.activate(self.alice)
        self.activate(self.bob)
        self.assertEqual(self.mumble.group_names("Directors"), ["[CORP] Alice", "[CORP] Bob"])

    def leave_group(self, user):
        user.groups.remove(self.group)
        self.service().update_groups(user)

    def test_last_member_leaving_empties_the_group(self):
        """Issue 3: a group with no members left is never sent."""
        self.leave_group(self.alice)
        self.leave_group(self.bob)
        self.celery.run_all()
        self.assertEqual(self.mumble.group_names("Directors"), [])

    def test_change_during_a_running_sync_is_not_lost(self):
        """Issue 4: QueueOnce rejects a sync requested while one is running."""
        self.mumble.during_group_sync = lambda: self.leave_group(self.alice)
        self.service().update_groups(self.bob)
        self.celery.run_all()
        self.assertEqual(self.mumble.group_names("Directors"), ["[CORP] Bob"])

    def test_syncs_do_not_overlap(self):
        lock = f"mumbleverse-group-sync-{self.server.id}"
        cache.add(lock, True, 60)
        self.addCleanup(cache.delete, lock)
        self.leave_group(self.alice)
        self.celery.run_next()
        self.assertEqual(len(self.mumble.group_names("Directors")), 2)

        cache.delete(lock)
        self.celery.run_all()
        self.assertEqual(self.mumble.group_names("Directors"), ["[CORP] Bob"])

    def test_failed_sync_is_retried(self):
        """Issue 4: a sync that fails is forgotten."""
        for fault in ("error", "timeout"):
            with self.subTest(fault=fault):
                self.alice.groups.add(self.group)
                self.service().update_groups(self.alice)
                self.celery.run_all()

                self.mumble.group_faults = [fault]
                self.leave_group(self.alice)
                self.celery.run_all()
                self.assertEqual(self.mumble.group_names("Directors"), ["[CORP] Bob"])


class TestOldLoginsSurvive(FlowTestCase):
    """Issue 6: registrations left on Mumble that Auth no longer tracks."""

    def rename(self, user):
        character = user.profile.main_character
        character.corporation_ticker = "NEW"
        character.save()

    def check_no_leftover(self, view, **post):
        user = self.add_user("Alice")
        old = self.activate(user)
        self.rename(user)
        self.mumble.delete_faults = ["error"]

        self.click(user, view, **post)
        self.celery.run_all()

        # Either the change was refused and Auth still tracks the old login, or the old login is gone.
        self.assertEqual(self.mumble.names(), [self.account(user).username])
        if self.account(user).username != old["username"]:
            self.assertFalse(self.mumble.can_login(**old))

    def test_reset_password_when_delete_fails(self):
        self.check_no_leftover("reset_password")

    def test_set_password_when_delete_fails(self):
        self.check_no_leftover("set_password", password="NewPassword123")

    def test_deleting_the_auth_user_removes_the_login(self):
        user = self.add_user("Alice")
        self.activate(user)
        with self.captureOnCommitCallbacks(execute=True):
            user.delete()
        self.celery.run_all()
        self.assertEqual(self.mumble.names(), [])

    def test_leftover_cleanup_spares_a_new_account_with_the_same_name(self):
        old = self.add_user("Alice")
        self.activate(old)
        with self.captureOnCommitCallbacks(execute=True):
            old.delete()
        new = self.add_user("Alice2")
        new.profile.main_character.character_name = "Alice"
        new.profile.main_character.save()
        tasks.delete_leftover_registration.delay(self.server.id, "1", "[CORP] Alice")
        credentials = dict(self.click(new, "activate").context["credentials"])
        self.celery.run_all()
        self.assertTrue(self.mumble.can_login(**credentials))


class TestRename(FlowTestCase):
    """Saving a character runs Auth's own signals, which call sync_nickname."""

    def setUp(self):
        super().setUp()
        self.user = self.add_user("Alice")
        self.user.groups.add(Group.objects.create(name="Members"))
        self.credentials = self.activate(self.user)

    def change_corp(self, ticker="NEW"):
        character = EveCharacter.objects.get(pk=self.user.profile.main_character.pk)
        character.corporation_id += 1
        character.corporation_name = f"Corp {ticker}"
        character.corporation_ticker = ticker
        character.save()

    def test_corp_change_renames_and_keeps_password_and_groups(self):
        self.change_corp()
        self.celery.run_all()
        self.assertEqual(self.account(self.user).username, "[NEW] Alice")
        self.assertTrue(self.mumble.can_login("[NEW] Alice", self.credentials["password"]))
        self.assertFalse(self.mumble.can_login(**self.credentials))
        self.assertEqual(self.mumble.group_names("Members"), ["[NEW] Alice"])
        notification = Notification.objects.get(user=self.user)
        self.assertIn("[NEW] Alice", notification.message)
        self.assertNotIn(self.credentials["password"], notification.message)

    def test_rename_that_timed_out_is_completed_on_retry(self):
        self.mumble.rename_faults = ["timeout after rename"]
        self.change_corp()
        self.celery.run_all()
        self.assertEqual(self.account(self.user).username, "[NEW] Alice")
        self.assertEqual(self.mumble.names(), ["[NEW] Alice"])

    def test_no_rename_when_the_name_is_unchanged(self):
        self.service().sync_nickname(self.user)
        self.celery.run_all()
        self.assertEqual(self.mumble.names(), ["[CORP] Alice"])
        self.assertFalse(Notification.objects.exists())

    def test_taken_name_leaves_the_account_alone(self):
        self.mumble.register("[NEW] Alice", "someone else")
        self.change_corp()
        self.celery.run_all()
        self.assertEqual(self.account(self.user).username, "[CORP] Alice")
        self.assertTrue(self.mumble.can_login(**self.credentials))
        self.assertFalse(Notification.objects.exists())

    def test_losing_access_removes_instead_of_renaming(self):
        self.user.user_permissions.remove(*self.access_permissions())
        self.change_corp()
        self.celery.run_all()
        self.assertEqual(self.mumble.names(), [])
        self.assertIsNone(self.account(self.user))

    def test_nothing_queued_without_an_account(self):
        self.service().sync_nickname(self.add_user("Bob"))
        self.assertEqual(self.celery.queue, [])


class TestChannelMirror(FlowTestCase):

    def test_target_group_members_survive_a_mirror(self):
        """Issue 7: importing channels empties the groups and nothing refills them."""
        user = self.add_user("Alice")
        user.groups.add(Group.objects.create(name="Members"))
        self.activate(user)

        master, master_mumble = self.add_server("master")
        master_mumble.groups["Members"] = set()
        config = MumbleverseGlobalConfig.get_solo()
        config.master_server = master
        config.save()
        config.channel_mirror_targets.add(self.server)

        tasks.mirror_channels_from_master.delay()
        self.celery.run_all()
        self.assertEqual(self.mumble.group_names("Members"), ["[CORP] Alice"])


class TestAccess(FlowTestCase):

    def test_activate_requires_access(self):
        """Security: any logged in user can create an account by visiting the URL."""
        user = self.add_user("Mallory", access=False)
        self.assertFalse(MumbleverseServer.user_can_access_server(user, self.server))
        self.click(user, "activate")
        self.assertEqual(self.mumble.names(), [])
        self.assertIsNone(self.account(user))

    def test_access_restored_before_disable_runs(self):
        """A queued disable removes the account even if the user has access again."""
        user = self.add_user("Alice")
        credentials = self.activate(user)
        self.revoke_access(user)
        self.grant_access(user)
        self.celery.run_all()
        self.assertTrue(self.mumble.can_login(**credentials))

    def test_losing_main_character_removes_account(self):
        """Auth's own request to delete is not second guessed by an access check."""
        user = self.add_user("Alice")
        self.activate(user)
        self.assertTrue(MumbleverseServer.user_can_access_server(user, self.server))
        self.service().delete_user(user)
        self.celery.run_all()
        self.assertEqual(self.mumble.names(), [])

    def test_reset_requires_access(self):
        user = self.add_user("Alice")
        credentials = self.activate(user)
        user.user_permissions.remove(*self.access_permissions())
        self.click(user, "reset_password")
        self.assertTrue(self.mumble.can_login(**credentials))

    def test_same_display_name_does_not_take_over_an_account(self):
        """Two Auth users with the same display name end up sharing one Mumble account."""
        first = self.add_user("Same Name")
        second = self.add_user("Same Name")
        credentials = self.activate(first)
        self.click(second, "activate")
        self.assertTrue(self.mumble.can_login(**credentials))
