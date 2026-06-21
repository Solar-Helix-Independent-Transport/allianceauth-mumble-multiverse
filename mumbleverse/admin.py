"""Admin models"""

# Third Party
from solo.admin import SingletonModelAdmin

# Django
from django.contrib import admin

from .models import (
    MumbleverseGlobalConfig,
    MumbleverseServer,
    MumbleverseServerActiveFilter,
    MumbleverseServerUser,
)


# Register your models here.
@admin.register(MumbleverseServer)
class MumbleverseServerAdmin(admin.ModelAdmin):
    list_display = ['name', 'mumble_url', 'api_url']
    filter_horizontal = [
        "faction_access",
        "alliance_access",
        "corporation_access",
        "character_access",
        "group_access",
        "state_access",
    ]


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
