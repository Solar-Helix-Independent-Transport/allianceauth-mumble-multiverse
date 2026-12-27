# Mumbleverse

Multiple Mumbles, one auth, not authenticator? What is this madnes!

# Mumble Server setup

1. shutdown authenticator if you are using it and reboot mumble.
1. Install and configure Mumble-auth-rest on your server
1. Add an API key and save the key you'll d it later

# Service Setup in Auth

1. install `pip install git+https://...`
1. add `"mumbleverse",` to `local.py`
1. migrate/collect status
1. restart auth
1. add mumble server via `admin > mumbleverse server` dont forget the key from above.
1. restart auth
1. add users job done

Mumble-auth-rest must be updated before this app, or at the same time.

# Name changes

When a main character changes, or changes corporation or alliance, users who still have access are renamed on Mumble.
They keep their password and get an Auth notification with the new name. Users who no longer have access are removed.

# Finding orphaned logins

`admin > mumbleverse server > Compare with Mumble` lists logins that only exist on Mumble, accounts missing from Mumble,
and duplicates. Staff need permission to view both servers and server users.

With permission to delete server users, orphaned logins can be deleted there one at a time or in bulk. Check the list
first, as anyone registered by hand on Mumble is in it too.

It also lists accounts whose name is out of date, eg. after changing the name format. With permission to change server
users, they can be renamed there too.

# Periodic tasks

Add these to `local.py` so anything missed (eg. while a server was offline) gets corrected.

```python
CELERYBEAT_SCHEDULE["mumbleverse_check_users"] = {
    "task": "mumbleverse.tasks.check_users_in_all_server",
    "schedule": crontab(minute="0", hour="11"),  # At DT
}
CELERYBEAT_SCHEDULE["mumbleverse_sync_groups"] = {
    "task": "mumbleverse.tasks.update_groups_in_all_server",
    "schedule": crontab(minute="45", hour="*"),
}
# Needed for the dashboard, without it every server shows as Unknown
CELERYBEAT_SCHEDULE["mumbleverse_server_status"] = {
    "task": "mumbleverse.tasks.update_all_server_status",
    "schedule": crontab(minute="*"),
}
```

# Dashboard

Members see the status of each active server they can access at the top of the Auth dashboard, with a Join button if
they have an account. Untick `Active` on a server to leave it out.

- **Online**: Mumble is running
- **Offline**: Mumble-auth-rest can't reach Mumble, or that virtual server isn't running
- **Unknown**: no usable answer from Mumble-auth-rest (check it is up and the API key), or no check in the last 3 minutes
  (check the periodic task above)

The chart shows the most users connected in each 15 minutes over the last 7 days, with offline periods
shaded red and gaps where the server couldn't be checked. It is only kept in the cache, so clearing the cache (eg. flushing Redis) starts it again.

Optional settings for `local.py`:

| Setting                            | Default |                                                                          |
| ---------------------------------- | ------- | ------------------------------------------------------------------------ |
| `MUMBLEVERSE_DASHBOARD_ORDER`      | `-1`    | Position on the dashboard, lowest first. Auth's own widgets start at 0.  |
| `MUMBLEVERSE_STATUS_TASK_PRIORITY` | `5`     | Celery priority of the status checks, 0 is the highest and 9 the lowest. |

# External Credits

Built using this lovely [example plugin app](https://github.com/ppfeufer/aa-example-plugin#) for [Alliance Auth](https://gitlab.com/allianceauth/allianceauth)
