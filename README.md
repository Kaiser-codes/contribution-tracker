# Contribution Tracker

A local web app to manage projects, contributors and the work each person did.
**Stack:** Python, Flask, SQLite, server-rendered HTML, plain CSS and a little JavaScript.
(Chosen over React + Node so one language covers the whole backend and no build step is needed.)

## Install and run
Needs Python 3.10 or newer.

Windows (PowerShell):

    py -m venv .venv
    .venv\Scripts\python -m pip install -r requirements.txt
    .venv\Scripts\python run.py

macOS / Linux:

    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
    .venv/bin/python run.py

Open http://localhost:5000. In the commands below, `python` means the `.venv` Python shown above.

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

## Deploying later
`localhost` is reachable only from this computer. To put it online:
1. Use a host with a **persistent disk**, one server instance (SQLite), and point `CT_DATA_DIR` at that disk.
2. Set `CT_PRODUCTION=1`, a long random `CT_SECRET_KEY`, and `CT_HOSTS=yourdomain.com`.
3. Run behind HTTPS with a production server, e.g. `pip install waitress` then
   `waitress-serve --call tracker:create_app`, behind a reverse proxy.
4. Create the admin on the server with `manage.py create-admin` (web setup is off in production).
5. Configure Werkzeug `ProxyFix` for your proxy, or login rate limiting will see every user as one address.
6. Get a security review. For many servers or heavy use, move to a managed database such as PostgreSQL.

A hosted site cannot write to your own computer's files.

## Completed
Admin setup and login, roles, registration with approval, invitation codes, multiple projects with
lifecycle and reopen confirmation, contributors, tasks with assignees, manual and submitted contributions,
review queue, completion checkboxes, audit history, dashboards, filters and search, sortable tables,
CSV export, backup and restore, responsive layout.

## Not built (deferred)
Email delivery and self-service password reset, file uploads (evidence is a link or text), graphical charts
beyond bars, notifications, per-project permissions, hosted deployment, restore from the web page,
permanent project deletion.

## Known limits
- If the server rejects a form (for example a duplicate name), you have to type the form again.
- The deployment steps above have not been tried on a real host.
- Tested on Linux with Python 3.13 and Chromium. Not yet run on Windows or macOS.
