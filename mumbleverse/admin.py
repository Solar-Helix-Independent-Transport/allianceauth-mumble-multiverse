"""Admin models"""

# Third Party
from solo.admin import SingletonModelAdmin

# Django
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html

from .models import (
    MumbleverseGlobalConfig,
    MumbleverseServer,
    MumbleverseServerActiveFilter,
    MumbleverseServerUser,
)
from .reports import compare_accounts
from .tasks import delete_leftover_registration, rename_server_user

# Keeps a full selection below Django's limit of 1000 form fields
MAX_ROWS_SHOWN = 500


# Register your models here.
@admin.register(MumbleverseServer)
class MumbleverseServerAdmin(admin.ModelAdmin):
    list_display = ['name', 'mumble_url', 'api_url', 'compare_link']
    filter_horizontal = [
        "faction_access",
        "alliance_access",
        "corporation_access",
        "character_access",
        "group_access",
        "state_access",
    ]

    @admin.display(description="Accounts")
    def compare_link(self, server):
        url = reverse("admin:mumbleverse_mumbleverseserver_compare", args=[server.pk])
        return format_html('<a href="{}">{}</a>', url, "Compare with Mumble")

    def get_urls(self):
        return [
            path(
                "<int:server_id>/compare/",
                self.admin_site.admin_view(self.compare_view),
                name="mumbleverse_mumbleverseserver_compare"
            ),
        ] + super().get_urls()

    def compare_view(self, request, server_id):
        """Report accounts that differ between Auth and Mumble, delete orphaned logins and update names."""
        server = get_object_or_404(MumbleverseServer, pk=server_id)
        if not (
            self.has_view_permission(request, server)
            and request.user.has_perm("mumbleverse.view_mumbleverseserveruser")
        ):
            raise PermissionDenied
        can_delete = request.user.has_perm("mumbleverse.delete_mumbleverseserveruser")
        can_rename = request.user.has_perm("mumbleverse.change_mumbleverseserveruser")
        renaming = "rename" in request.POST or "rename_only" in request.POST
        if request.method == "POST" and not (can_rename if renaming else can_delete):
            raise PermissionDenied

        report = compare_accounts(server)
        if renaming:
            return self.rename_accounts(request, server, report)
        if request.method == "POST":
            return self.delete_orphans(request, server, report)

        return TemplateResponse(request, "admin/mumbleverse/compare_accounts.html", {
            **self.admin_site.each_context(request),
            "title": f"Compare accounts: {server.name}",
            "opts": self.model._meta,
            "report": report,
            "orphans": report["orphans"][:MAX_ROWS_SHOWN] if report else [],
            "can_delete": can_delete,
            "outdated": report["outdated"][:MAX_ROWS_SHOWN] if report else [],
            "can_rename": can_rename,
        })

    def rename_accounts(self, request, server, report):
        """Queue renames for accounts whose name is out of date."""
        back = redirect("admin:mumbleverse_mumbleverseserver_compare", server.pk)
        if report is None:
            messages.error(request, "Could not read the users from this Mumble server, nobody was renamed.")
            return back

        only = request.POST.get("rename_only")
        selected = {only} if only else set(request.POST.getlist("account"))
        # Only accounts that need it right now, whatever was posted
        rows = [r for r in report["outdated"] if str(r["account"].pk) in selected and not r["taken"]]
        if not rows:
            messages.warning(request, "No out-of-date names selected.")
            return back

        for row in rows:
            rename_server_user.delay(server.pk, row["account"].user_id)
            self.log_change(request, server, f"Renaming {row['account'].username} to {row['new_name']} on Mumble")
        messages.success(
            request, f"Renaming {len(rows)} account(s) in the background, refresh to see progress."
        )
        return back

    def delete_orphans(self, request, server, report):
        """Ask for confirmation, then queue the deletes."""
        back = redirect("admin:mumbleverse_mumbleverseserver_compare", server.pk)
        if report is None:
            messages.error(request, "Could not read the users from this Mumble server, nothing was deleted.")
            return back

        # A row's own button wins over any ticked boxes
        only = request.POST.get("only")
        names = {only} if only else set(request.POST.getlist("orphan"))
        # Only ever act on logins that are orphans right now, whatever was posted
        orphans = [u for u in report["orphans"] if u["user_name"] in names]
        if not orphans:
            messages.warning(request, "No orphaned logins selected.")
            return back

        if request.POST.get("confirm") != "yes":
            return TemplateResponse(request, "admin/mumbleverse/delete_orphans.html", {
                **self.admin_site.each_context(request),
                "title": "Delete orphaned logins",
                "opts": self.model._meta,
                "server": server,
                "orphans": orphans,
            })

        for user in orphans:
            delete_leftover_registration.delay(server.pk, str(user["user_id"]), user["user_name"])
            self.log_change(request, server, f"Deleting orphaned Mumble login {user['user_name']}")
        messages.success(
            request, f"Deleting {len(orphans)} orphaned login(s) in the background, refresh to see progress."
        )
        return back


@admin.register(MumbleverseServerUser)
class MumbleverseServerUserAdmin(admin.ModelAdmin):
    list_display = ['username', 'uid', 'server', 'user', 'last_update']
    raw_id_fields = ['server', 'user']
    search_fields = ['username']


@admin.register(MumbleverseServerActiveFilter)
class MumbleverseServerFilterAdmin(admin.ModelAdmin):
    list_display = ['server', 'reversed_logic']
    raw_id_fields = ['server']


@admin.register(MumbleverseGlobalConfig)
class MumbleverseGlobalConfigAdmin(SingletonModelAdmin):
    raw_id_fields = ['master_server']
    filter_horizontal = ['channel_mirror_targets']
