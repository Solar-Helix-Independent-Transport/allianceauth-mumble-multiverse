"""Mumble server status strip for the Auth dashboard."""

# Standard Library
import json
from datetime import timezone
from itertools import groupby

# Django
from django.template.loader import render_to_string

from .models import MumbleverseServer, MumbleverseServerUser
from .status import HISTORY_STEP, get_history, get_offline, get_status

CHART_HEIGHT = 40


def _chart(server_id):
    """SVG paths of the user history and outages, or None if there isn't anything to show yet."""
    history, offline = get_history(server_id), get_offline(server_id)
    known = [users for users in history if users is not None]
    if not known and not any(offline):
        return None
    peak = max(known, default=0)

    # One block per outage, reaching half way to the points either side
    outages, x = [], 0
    for is_offline, steps in groupby(offline):
        length = len(list(steps))
        if is_offline:
            outages.append(f"M{x - 0.5} 0h{length}v{CHART_HEIGHT}h-{length}z")
        x += length

    path, drawing = [], False
    for x, users in enumerate(history):
        if users is None:
            drawing = False  # leave a gap
            continue
        # 2 units of padding, so the line isn't clipped at the edges
        y = round(CHART_HEIGHT - 2 - (CHART_HEIGHT - 4) * users / max(peak, 1), 1)
        # The zero length line makes a point on its own show up as a dot
        path.append(f"L{x} {y}" if drawing else f"M{x} {y}h0")
        drawing = True
    return {
        "path": "".join(path),
        "outages": "".join(outages),
        "offline": json.dumps([x for x, is_offline in enumerate(offline) if is_offline], separators=(",", ":")),
        "peak": peak,
        "width": len(history) - 1,
        "height": CHART_HEIGHT,
        "step": HISTORY_STEP,
        "points": json.dumps(history, separators=(",", ":")),
    }


def dashboard_status(request):
    """Active servers the user can access, or nothing if there are none."""
    servers = MumbleverseServer.objects.visible_to(
        request.user
    ).filter(active=True).order_by("name", "id").distinct()
    accounts = {
        account.server_id: account
        for account in MumbleverseServerUser.objects.filter(
            user=request.user, server__in=servers
        ).select_related("server")
    }

    rows = []
    for server in servers:
        status = get_status(server.id)
        account = accounts.get(server.id)
        rows.append({
            "name": server.name,
            "state": status["state"],
            "users": status["users"],
            # EVE time is UTC, whatever Auth's own timezone is set to
            "checked": status["checked"] and status["checked"].astimezone(timezone.utc).strftime("%H:%M"),
            "chart": _chart(server.id),
            "join_url": account and account.connect_url,
        })
    if not rows:
        return ""
    return render_to_string("mumbleverse/dashboard_status.html", {"servers": rows}, request=request)
