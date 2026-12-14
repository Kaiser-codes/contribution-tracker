# Contribution Tracker

A local-first web app for tracking who contributed what, to which project, and whether
the work is done. Built for small teams, school projects, volunteer groups, or any
effort where you need a trustworthy record of who did what.

An administrator manages multiple independent projects, adds contributors (with or
without login accounts), records work manually, and reviews user-submitted entries
before they count toward progress. Team leaders can be appointed per project to help
review submissions and manage contributions and tasks in just the projects they lead. Dashboards show project completion, contributor
leaderboards, category breakdowns, and recent activity — all calculated live from
the database. Data is stored in a standard app-data folder on your own computer, so
it survives browser closes, server restarts, and reboots.

**Stack:** Python, Flask, SQLite, server-rendered HTML, plain CSS and a little
JavaScript. (Chosen over React + Node so one language covers the whole backend and
no build step is needed.)

## Features

- Multiple independent projects with full lifecycle (planned → active → completed → archived);
  creating a new project never overwrites existing data, and archived projects are read-only
  until reopened with confirmation
- Contributors with or without accounts, project roles, invitation codes to link
  offline records to logins later
- Tasks with assignees, kept distinct from contributions actually performed
- Manual admin entries and user submissions (pending admin review before they count);
  one-click completion checkbox, categories, effort points/hours, evidence links
- Dashboards: project progress, contributor leaderboard with configurable scoring
  weights, category/status breakdowns, monthly trend, recent activity feed
- Search, filters, sortable tables, CSV export, audit history of important changes
- Secure first-admin setup (no default password), role-based access, registration
  with admin approval, invitation codes, admin-created accounts (e.g. `[TEST]` dummies,
  assignable to projects and contributions like any member)
- Three access levels: administrators (everything), **team leaders** (per-project — they
  can review pending submissions and manage contributions and tasks, including assigning
  tasks to members, only in projects they lead, and cannot manage accounts, members, or
  project settings), and plain members. Admins can promote/demote accounts between these
  from Users (the last active administrator can never be demoted, deactivated, or deleted),
  and project cards show the viewer's Admin / Team Leader / Member badge
- Permanent project deletion (administrators only, typed-name confirmation): removes the
  project's tasks, membership links, and contributions while keeping contributor records,
  accounts, and an activity-log summary
- Argon2id password hashing, CSRF protection, per-session tokens, login rate-limiting,
  trusted-host check, security headers
- Automatic database creation/migration at startup, safe backup and restore,
  removable `[DEMO]` sample data
- Responsive layout for desktop, tablet, and mobile

Design principles: local-first and private by default, transparent scoring (the
leaderboard formula is documented below and editable — it is a tracking aid, not a
measure of anyone's worth), and history-preserving (archive/deactivate instead of delete).

## Clone the repo

Needs Git and Python 3.10 or newer.

```bash
git clone https://github.com/Kaiser-codes/contribution-tracker.git
cd contribution-tracker
```

Or use SSH if you have a key set up:

```bash
git clone git@github.com:Kaiser-codes/contribution-tracker.git
```

Cloning only downloads the **code**. Your database is created fresh on first run (see
"Where your data is" below) — it is not part of the repo.

## Install and run

Windows (PowerShell or CMD):

    py -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt
    .venv\Scripts\python run.py

macOS / Linux:

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    .venv/bin/python run.py

Open http://localhost:5000. In the commands below, `python` means the `.venv` Python shown above.

## Share on your Wi-Fi / local network (optional)

By default the app listens only on this computer. To let phones and other computers on the
**same Wi-Fi or Ethernet** open it (hosting it from your laptop in a classroom/office):

Windows PowerShell:

    $env:CT_HOST="0.0.0.0"; .venv\Scripts\python run.py

CMD: `set CT_HOST=0.0.0.0 && .venv\Scripts\python run.py` — macOS/Linux: `CT_HOST=0.0.0.0 python3 run.py`

It prints addresses like `http://192.168.1.20:5000`; open that on any device on the same network.

To pin the app to **one** interface instead of all of them (e.g. only your Ethernet or only
your WLAN address), set `CT_HOST` to that address — find yours with `ipconfig` (Windows) or
from the list printed in `0.0.0.0` mode:

    CT_HOST=192.168.1.20 python run.py

Only that address will serve the page. A made-up name like `http://contribution.local:5000`
also works if you add it to `CT_HOSTS` and to the hosts file / DNS of each device.

- Windows Firewall may ask to allow Python — allow it on **Private** networks only.
- This computer must stay on with the server running; everyone shares the same `tracker.db`.
  Closing the terminal stops access for everyone.
- Login is still required for every page, but anyone on the network can reach the sign-in
  page, so use strong passwords and only do this on a network you trust. **Never port-forward
  this to the internet** — for public hosting see "Deploying later" below.
- If devices on the same Wi-Fi still can't connect, the router may have AP/client isolation
  enabled — turn it off for the network, or put the host and clients on the same segment.
- Your IP address can change when you reconnect; restart the server and use the printed address.

## First administrator

On first run the browser shows a setup page. It works only from this computer and only while no
administrator exists. Terminal alternative: `python manage.py create-admin`. There is no default password.

## Where your data is
| System  | Folder |
|---------|--------|
| Windows | `%APPDATA%\ContributionTracker\` |
| macOS   | `~/Library/Application Support/ContributionTracker/` |
| Linux   | `~/.local/share/contribution-tracker/` |

The database is `tracker.db`. `python manage.py where` prints the full path. Set `CT_DATA_DIR` to change it.
Stopping the server or restarting the computer does not touch it. Tables are created and migrated at start;
existing data is never reset.

## Backup and restore
- Back up: **Settings / backup > Download backup**, or `python manage.py backup` (saved in `backups/`).
  Do not just copy `tracker.db` while the app runs.
- Restore: stop the app, then `python manage.py restore path/to/backup.db` and type `RESTORE`.
  This **replaces all current data**. A `before-restore-*.db` safety copy is made first.
- Backups contain password hashes. Keep them private.

## Other commands
    python manage.py seed-demo          # sample project marked [DEMO]
    python manage.py remove-demo        # removes only the sample data
    python manage.py reset-password NAME

## How numbers are calculated
- **Completed work** = ticked, not deleted, and not pending or rejected.
- **Project progress** = done tasks / non-cancelled tasks. With no tasks: completed entries / approved entries.
- **Leaderboard indicator** = completed x 1 + points x 1 + hours x 0 + tasks done x 2 (weights editable in Settings).
  It is a tracking aid, not a measure of anyone's worth.
- Category and status filters do not apply to tasks, so the "Tasks done" column is 0 while they are set.

## Settings
Environment variables are listed in `.env.example`. The app does **not** read a `.env` file by itself;
set the variables in your shell or your host's settings.

## Tests
    python -m pip install -r requirements-dev.txt
    python -m pytest

The suite covers project independence, cross-project ID rejection, permissions,
persistence after restart, archive read-only behaviour, review flow, invitation
codes, CSRF/rate-limiting, CSV export, and backup/restore.

## Project structure

    run.py                  start the app (localhost only unless CT_HOST=0.0.0.0)
    manage.py               CLI: admin creation, backup/restore, demo data, passwords
    tracker/
      __init__.py           app factory, CSRF, security headers
      db.py                 SQLite access + migrations runner
      migrations/001_init.sql   database schema (never edit once data exists;
                                add new changes as the next numbered 00N_*.sql)
      auth.py               setup, register, login, profile
      admin.py              projects, members, tasks, contributions, users, reports
      member.py             contributor dashboard and submissions
      services.py           validation and business rules
      stats.py              every dashboard number, calculated live
      backup.py             safe SQLite backup/restore
      templates/  static/   server-rendered pages, CSS, JS
    tests/test_app.py       pytest suite

## Deploying later (not yet tried)

`localhost` is reachable only from this computer. To put it online:
1. Use a host with a **persistent disk**, one server instance (SQLite), and point `CT_DATA_DIR` at that disk.
2. Set `CT_PRODUCTION=1`, a long random `CT_SECRET_KEY`, and `CT_HOSTS=yourdomain.com`.
3. Run behind HTTPS with a production server, e.g. `pip install waitress` then
   `waitress-serve --call tracker:create_app`, behind a reverse proxy.
4. Create the admin on the server with `manage.py create-admin` (web setup is off in production).
5. Configure Werkzeug `ProxyFix` for your proxy, or login rate limiting will see every user as one address.
6. Get a security review. For many servers or heavy use, move to a managed database such as PostgreSQL.

A hosted site cannot write to your own computer's files.

## Status

**Completed:** admin setup and login, roles incl. per-project team leaders and
promotion/demotion, registration with approval, invitation codes,
multiple projects with lifecycle, reopen confirmation and permanent deletion, contributors,
tasks with assignees,
manual and submitted contributions, review queue, completion checkboxes, audit history,
dashboards, filters and search, sortable tables, CSV export, backup and restore, responsive layout.

**Not built (deferred):** email delivery and self-service password reset, file uploads
(evidence is a link or text), graphical charts beyond bars, notifications, hosted
deployment, restore from the web page.

**Known limits:**
- If the server rejects a form (for example a duplicate name), you have to type the form again.
- The deployment steps above have not been tried on a real host.
- Tested on Linux (Python 3.13, Chromium) and Windows (Python 3.14). Not yet run on macOS.
