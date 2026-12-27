"""App Settings"""

# Django
from django.conf import settings

# Where the Mumble status strip sits on the dashboard, lowest first.
# Auth's own widgets start at 0.
MUMBLEVERSE_DASHBOARD_ORDER = getattr(settings, "MUMBLEVERSE_DASHBOARD_ORDER", -1)

# Celery priority of the status checks, 0 is the highest and 9 the lowest.
MUMBLEVERSE_STATUS_TASK_PRIORITY = getattr(settings, "MUMBLEVERSE_STATUS_TASK_PRIORITY", 5)
