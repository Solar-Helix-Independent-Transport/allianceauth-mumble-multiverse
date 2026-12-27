# Standard Library
import logging

# Django
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render
from django.utils.translation import gettext_lazy as _

# Alliance Auth
from allianceauth.services.forms import ServicePasswordForm

from .models import MumbleverseServer, MumbleverseServerUser
from .tasks import update_server_groups

logger = logging.getLogger(__name__)


def _refuse(request, server_id):
    """Why this user can't (re)register on this server, or None if they can."""
    if not server_id or not MumbleverseServer.user_can_access_server(request.user, server_id):
        return _('You do not have access to this Mumble server.')
    account = MumbleverseServerUser.objects.filter(
        server_id=server_id, user=request.user
    ).first() or MumbleverseServerUser(server_id=server_id, user=request.user)
    if account.username_taken():
        return _('Another account is already using your name on this Mumble server.')
    return None


@login_required
def deactivate_mumbleverse(request, server_id):
    logger.debug("deactivate_mumbleverse called by user %s", request.user)
    try:
        _u = MumbleverseServerUser.objects.get(
            server_id=server_id,
            user=request.user
        )
        _u.kick_user(f"{_u.username} deactivated by Auth")
        req = _u.deregister_user()
        if req:
            _u.delete()
            messages.success(request, _('Deactivated Mumbleverse Account.'))
        else:
            messages.error(
                request, _(
                    'An error occurred while deactivating Mumbleverse Account.'
                )
            )
    except MumbleverseServerUser.DoesNotExist:
        messages.error(
            request, _(
                'An error occurred while deactivating Mumbleverse Account.'
            )
        )
    return redirect("services:services")


@login_required
def reset_mumbleverse(request, server_id):
    refused = _refuse(request, server_id)
    if refused:
        messages.error(request, refused)
        return redirect("services:services")
    try:
        _u = MumbleverseServerUser.objects.get(
            server_id=server_id,
            user=request.user
        )
        password = MumbleverseServerUser.objects.generate_random_pass()
        if _u.replace_registration(password):
            _u.update_password(password)
            update_server_groups.delay(server_id)
            return render(
                request,
                'services/service_credentials.html',
                context={
                    'credentials': _u.credentials,
                    'service': _u.server.name,
                }
            )
        else:
            messages.error(
                request, _(
                    'An error occurred while processing your Mumbleverse Account.'
                )
            )
            return redirect("services:services")

    except MumbleverseServerUser.DoesNotExist:
        messages.error(
            request, _(
                'An error occurred while processing your Mumbleverse Account.'
            )
        )
    return redirect("services:services")


@login_required
def set_mumbleverse(request, server_id):
    refused = _refuse(request, server_id)
    if refused:
        messages.error(request, refused)
        return redirect("services:services")
    try:
        if request.method == "POST":
            _password = request.POST.get("password")
            if not _password:
                messages.error(
                    request, _(
                        'An error occurred while processing your Mumbleverse Account.'
                    )
                )
                return redirect("services:services")

            # update user by first deleting the user.
            _u = MumbleverseServerUser.objects.get(
                server_id=server_id,
                user=request.user
            )
            if _u.replace_registration(_password):
                update_server_groups.delay(server_id)
                messages.success(
                    request, _(
                        'Set password for Mumbleverse Account.'
                    )
                )
                return redirect("services:services")
            else:
                messages.error(
                    request, _(
                        'An error occurred while processing your Mumbleverse Account.'
                    )
                )
                return redirect("services:services")
        else:
            form = ServicePasswordForm()
            return render(
                request,
                'services/service_password.html',
                context={
                    "form": form
                }
            )
    except MumbleverseServerUser.DoesNotExist:
        messages.error(
            request, _(
                'An error occurred while processing your Mumbleverse Account.'
            )
        )
    return redirect("services:services")


@login_required
def activate_mumbleverse(request, server_id):
    refused = _refuse(request, server_id)
    if refused:
        messages.error(request, refused)
        return redirect("services:services")
    try:
        _s = MumbleverseServer.objects.get(id=server_id)
        _u, _created = MumbleverseServerUser.objects.get_or_create(
            server=_s,
            user=request.user,
            defaults={
                "uid": request.user.id + 1000000,
                "username": request.user.username
            }
        )
        password = MumbleverseServerUser.objects.generate_random_pass()
        if _created:
            _u.update_username()
            req = _u.register_user(password)
            if not req:
                _u.delete()
        else:
            # An account already existed remotely; tear it down before re-registering
            # to avoid orphaning/duplicating it on the Mumble side.
            req = _u.replace_registration(password)
        if not req:
            messages.error(
                request, _(
                    'An error occurred while processing your Mumbleverse account.'
                )
            )
            return redirect("services:services")
        _u.update_password(password)
        update_server_groups.delay(server_id)
        return render(
            request,
            'services/service_credentials.html',
            context={
                'credentials': _u.credentials,
                'service': _u.server.name,
            }
        )
    except MumbleverseServerUser.DoesNotExist:
        messages.error(
            request, _(
                'An error occurred while processing your Mumbleverse account.'
            )
        )
    return redirect("services:services")
