"""Tests for the admin page comparing Auth accounts with a Mumble server."""

# Standard Library
from unittest.mock import patch

# Django
from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission, User
from django.test import TestCase
from django.urls import reverse

# Alliance Auth
from allianceauth.authentication.models import CharacterOwnership
from allianceauth.eveonline.models import EveCharacter
from allianceauth.tests.auth_utils import AuthUtils

from ..models import MumbleverseServer, MumbleverseServerUser


class TestCompareAccounts(TestCase):

    def setUp(self):
        self.server = MumbleverseServer.objects.create(name="Compare", api_url="http://compare.example")
        self.url = reverse("admin:mumbleverse_mumbleverseserver_compare", args=[self.server.pk])
        self.client.force_login(User.objects.create_superuser("compare-admin"))

    def add_account(self, username, uid, user=None):
        user = user or AuthUtils.create_user(f"auth-{username}-{uid}")
        return MumbleverseServerUser.objects.create(server=self.server, user=user, uid=uid, username=username)

    def open(self, registered):
        users = registered and [{"user_id": i, "user_name": n} for i, n in registered.items()]
        with patch("mumbleverse.reports.get_users", return_value=users):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response

    def test_sorts_accounts_into_the_right_sections(self):
        self.add_account("Fine", "1")
        missing = self.add_account("Missing", "2")
        wrong = self.add_account("Wrong Id", "3")

        response = self.open({0: "SuperUser", 1: "fine", 7: "Wrong Id", 8: "<b>Orphan</b>"})

        report = response.context["report"]
        self.assertEqual([u["user_id"] for u in report["orphans"]], [8])
        self.assertEqual(report["missing"], [missing])
        self.assertEqual(report["wrong_id"], [{"account": wrong, "mumble_id": 7}])
        self.assertEqual(report["duplicates"], [])
        self.assertContains(response, "&lt;b&gt;Orphan&lt;/b&gt;")
        self.assertEqual(MumbleverseServerUser.objects.count(), 3)

    def test_reports_duplicates(self):
        first = self.add_account("Same", "1")
        self.add_account("same", "1")
        self.add_account("Other", "2", user=first.user)
        report = self.open({1: "Same", 2: "Other"}).context["report"]
        self.assertEqual(
            sorted(d["reason"] for d in report["duplicates"]),
            ["Same Auth user", "Same Mumble id", "Same Mumble name"]
        )

    def test_unreachable_server_is_not_reported_as_empty(self):
        self.add_account("Fine", "1")
        response = self.open(False)
        self.assertIsNone(response.context["report"])
        self.assertContains(response, "Could not read the users")

    def test_unknown_server_is_404(self):
        url = reverse("admin:mumbleverse_mumbleverseserver_compare", args=[999999])
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_needs_permission_to_view_accounts(self):
        staff = AuthUtils.create_user("compare-staff")
        staff.is_staff = True
        staff.save()
        view_server = Permission.objects.get(codename="view_mumbleverseserver")
        view_accounts = Permission.objects.get(codename="view_mumbleverseserveruser")
        staff.user_permissions.add(view_server)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)

        staff.user_permissions.add(view_accounts)
        self.open({})

    def post(self, registered, **data):
        users = registered and [{"user_id": i, "user_name": n} for i, n in registered.items()]
        with patch("mumbleverse.reports.get_users", return_value=users), \
                patch("mumbleverse.admin.delete_leftover_registration.delay") as delay:
            response = self.client.post(self.url, data)
        return response, [c.args for c in delay.call_args_list]

    def test_delete_asks_for_confirmation_first(self):
        registered = {1: "One", 2: "Two", 3: "Three"}
        response, deleted = self.post(registered, orphan=["One", "Two"], selected="yes")
        self.assertEqual(deleted, [])
        self.assertEqual([u["user_name"] for u in response.context["orphans"]], ["One", "Two"])

        response, deleted = self.post(registered, orphan=["One", "Two"], confirm="yes")
        self.assertRedirects(response, self.url, fetch_redirect_response=False)
        self.assertEqual(deleted, [(self.server.pk, "1", "One"), (self.server.pk, "2", "Two")])
        self.assertEqual(LogEntry.objects.count(), 2)

    def test_row_button_ignores_ticked_boxes(self):
        response, _ = self.post({1: "One", 2: "Two"}, orphan=["One"], only="Two")
        self.assertEqual([u["user_name"] for u in response.context["orphans"]], ["Two"])

    def test_only_current_orphans_can_be_deleted(self):
        self.add_account("Linked", "1")
        _, deleted = self.post(
            {0: "SuperUser", 1: "Linked", 2: "Orphan"},
            orphan=["SuperUser", "Linked", "Unknown", "Orphan"], confirm="yes"
        )
        self.assertEqual(deleted, [(self.server.pk, "2", "Orphan")])

    def test_nothing_deleted_when_nothing_selected_or_server_unreachable(self):
        self.assertEqual(self.post({1: "One"}, confirm="yes")[1], [])
        self.assertEqual(self.post(False, orphan=["One"], confirm="yes")[1], [])

    def test_delete_needs_delete_permission(self):
        staff = AuthUtils.create_user("compare-viewer")
        staff.is_staff = True
        staff.save()
        staff.user_permissions.add(*Permission.objects.filter(
            codename__in=["view_mumbleverseserver", "view_mumbleverseserveruser"]
        ))
        self.client.force_login(staff)
        self.assertNotContains(self.open({1: "One"}), "Delete selected")
        response, deleted = self.post({1: "One"}, orphan=["One"], confirm="yes")
        self.assertEqual((response.status_code, deleted), (403, []))

        staff.user_permissions.add(Permission.objects.get(codename="delete_mumbleverseserveruser"))
        self.assertContains(self.open({1: "One"}), "Delete selected")
        self.assertEqual(len(self.post({1: "One"}, orphan=["One"], confirm="yes")[1]), 1)

    def test_long_lists_are_capped(self):
        response = self.open({i: f"User {i}" for i in range(1, 502)})
        self.assertEqual(len(response.context["orphans"]), 500)
        self.assertContains(response, "Showing the first 500")

    def add_outdated(self, n, access=True):
        user = AuthUtils.create_user(f"outdated-{n}")
        character = EveCharacter.objects.create(
            character_id=7000 + n, character_name=f"Pilot {n}",
            corporation_id=1, corporation_name="Corp", corporation_ticker="NEW")
        CharacterOwnership.objects.create(user=user, character=character, owner_hash=str(n))
        user.profile.main_character = character
        user.profile.save()
        if access:
            user.user_permissions.add(*Permission.objects.filter(
                content_type__app_label="mumbleverse", codename__in=["basic_access", "global_access"]))
        return self.add_account(f"[OLD] Pilot {n}", str(n), user=user)

    def rename(self, registered, **data):
        with patch("mumbleverse.admin.rename_server_user.delay") as delay:
            response, deleted = self.post(registered, **data)
        self.assertEqual(deleted, [])
        return response, [c.args for c in delay.call_args_list]

    def test_rename_out_of_date_names(self):
        one, two, taken, no_access = (self.add_outdated(n, access=n != 4) for n in (1, 2, 3, 4))
        registered = {n: f"[OLD] Pilot {n}" for n in (1, 2, 3, 4)}
        registered[9] = "[NEW] Pilot 3"

        response = self.open(registered)
        self.assertEqual(
            [(r["account"], r["new_name"], r["taken"]) for r in response.context["report"]["outdated"]],
            [(one, "[NEW] Pilot 1", False), (two, "[NEW] Pilot 2", False), (taken, "[NEW] Pilot 3", True)])
        self.assertContains(response, "Rename selected")

        everyone = [a.pk for a in (one, two, taken, no_access)]
        _, renamed = self.rename(registered, account=everyone, rename="yes")
        self.assertEqual(renamed, [(self.server.pk, one.user_id), (self.server.pk, two.user_id)])
        _, renamed = self.rename(registered, account=everyone, rename_only=two.pk)
        self.assertEqual(renamed, [(self.server.pk, two.user_id)])
        self.assertEqual(self.rename(registered, rename="yes")[1], [])
        self.assertEqual(self.rename(False, account=everyone, rename="yes")[1], [])

    def test_rename_needs_change_permission_not_delete(self):
        account = self.add_outdated(1)
        registered = {1: account.username}
        staff = AuthUtils.create_user("compare-renamer")
        staff.is_staff = True
        staff.save()
        staff.user_permissions.add(*Permission.objects.filter(codename__in=[
            "view_mumbleverseserver", "view_mumbleverseserveruser", "delete_mumbleverseserveruser"]))
        self.client.force_login(staff)
        self.assertNotContains(self.open(registered), "Rename selected")
        response, renamed = self.rename(registered, account=[account.pk], rename="yes")
        self.assertEqual((response.status_code, renamed), (403, []))

        staff.user_permissions.add(Permission.objects.get(codename="change_mumbleverseserveruser"))
        self.assertEqual(len(self.rename(registered, account=[account.pk], rename="yes")[1]), 1)

    def test_linked_from_the_server_list(self):
        response = self.client.get(reverse("admin:mumbleverse_mumbleverseserver_changelist"))
        self.assertContains(response, self.url)
