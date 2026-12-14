"""Covers the data and permission rules in section 16 of the spec."""
import csv
import io
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from tracker import backup, create_app, lan_ipv4_addresses

PASSWORD = "correct-horse-battery"


def token(client):
    with client.session_transaction() as session:
        return session.setdefault("csrf", "test-token")


def post(client, url, data=None, **kwargs):
    return client.post(url, data={**(data or {}), "csrf_token": token(client)}, **kwargs)


def rows(app, sql, *params):
    connection = sqlite3.connect(app.config["DATABASE"])
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path, testing=True)


@pytest.fixture
def admin(app):
    client = app.test_client()
    post(client, "/setup", {"full_name": "Admin", "username": "admin", "password": PASSWORD})
    return client


def new_project(admin, name):
    response = post(admin, "/admin/projects/new", {"name": name, "status": "active"})
    return int(response.location.split("/")[-2])


def add_member(app, admin, project, **person):
    post(admin, f"/admin/projects/{project}/members", {"source": "", **person})
    return rows(app, "SELECT MAX(id) FROM project_members WHERE project_id = ?", project)[0][0]


def entry_data(member, title="Work", **extra):
    return {"member_id": member, "title": title, "category": "Design", "status": "in_progress",
            "performed_at": "2026-12-01", "description": "Did a thing", **extra}


def add_entry(app, admin, project, member, title="Work", **extra):
    post(admin, f"/admin/projects/{project}/contributions/new", entry_data(member, title, **extra))
    return rows(app, "SELECT MAX(id) FROM contributions")[0][0]


def register(app, admin, username="sam", approve=True):
    client = app.test_client()
    post(client, "/register", {"full_name": username.title(), "username": username,
                               "password": PASSWORD, "role": "admin"})
    user_id = rows(app, "SELECT id FROM users WHERE username = ?", username)[0][0]
    if approve:
        post(admin, f"/admin/users/{user_id}", {"action": "approve"})
        post(client, "/login", {"username": username, "password": PASSWORD})
    return client, user_id


def test_setup_only_once_and_password_hashed(app, admin):
    assert app.test_client().get("/setup").status_code == 404
    assert rows(app, "SELECT password_hash FROM users")[0][0].startswith("$argon2id$")


def test_setup_refused_from_another_computer(app):
    response = app.test_client().get("/setup", environ_base={"REMOTE_ADDR": "10.0.0.5"})
    assert response.status_code == 403


def test_projects_are_independent(app, admin):
    a, b = new_project(admin, "Alpha"), new_project(admin, "Beta")
    ma = add_member(app, admin, a, full_name="Pat")
    add_entry(app, admin, a, ma, "Alpha work", is_completed="1")
    before = rows(app, "SELECT * FROM projects WHERE id = ?", a)
    person = rows(app, "SELECT contributor_id FROM project_members WHERE id = ?", ma)[0][0]
    mb = add_member(app, admin, b, source=f"person:{person}")      # same person, second project
    add_entry(app, admin, b, mb, "Beta work")
    assert rows(app, "SELECT * FROM projects WHERE id = ?", a) == before     # Alpha untouched
    assert rows(app, "SELECT title FROM contributions WHERE project_id = ?", a) == [("Alpha work",)]
    assert rows(app, "SELECT project_id, member_id FROM contributions WHERE title='Beta work'") == [(b, mb)]
    page_b = admin.get(f"/admin/projects/{b}/contributions").get_data(as_text=True)
    assert "Beta work" in page_b and "Alpha work" not in page_b
    with app.test_request_context():
        from tracker import stats
        assert stats.summary({"project": a})["leaderboard"][0]["completed"] == 1
        assert stats.summary({"project": b})["leaderboard"][0]["completed"] == 0


def test_cross_project_ids_are_rejected(app, admin):
    a, b = new_project(admin, "Alpha"), new_project(admin, "Beta")
    ma = add_member(app, admin, a, full_name="Pat")
    response = post(admin, f"/admin/projects/{b}/contributions/new", entry_data(ma))
    assert response.status_code == 404
    entry = add_entry(app, admin, a, ma)
    assert post(admin, f"/admin/projects/{b}/contributions/{entry}/toggle",
                {"completed": "1"}).status_code == 404


def test_duplicate_membership_prevented(app, admin):
    a = new_project(admin, "Alpha")
    add_member(app, admin, a, full_name="Pat", email="pat@example.com")
    person = rows(app, "SELECT id FROM contributors")[0][0]
    add_member(app, admin, a, source=f"person:{person}")
    add_member(app, admin, a, full_name="Pat")                      # same name, not confirmed
    add_member(app, admin, a, full_name="Other", email="PAT@example.com")
    assert rows(app, "SELECT COUNT(*) FROM project_members") == [(1,)]
    add_member(app, admin, a, full_name="Pat", different_person="yes")
    assert rows(app, "SELECT COUNT(*) FROM contributors") == [(2,)]


def test_completion_persists_after_restart(app, admin, tmp_path):
    a = new_project(admin, "Alpha")
    entry = add_entry(app, admin, a, add_member(app, admin, a, full_name="Pat"))
    response = post(admin, f"/admin/projects/{a}/contributions/{entry}/toggle", {"completed": "1"},
                    headers={"X-Requested-With": "fetch"})
    assert response.json == {"ok": True, "status": "completed", "label": "Completed"}
    restarted = create_app(tmp_path, testing=True)
    assert rows(restarted, "SELECT is_completed, status, description, performed_at FROM contributions") == [
        (1, "completed", "Did a thing", "2026-12-01")]
    client = restarted.test_client()
    post(client, "/login", {"username": "admin", "password": PASSWORD})
    assert "Work" in client.get(f"/admin/projects/{a}/contributions").get_data(as_text=True)


def test_archive_keeps_history_and_is_read_only(app, admin):
    a = new_project(admin, "Alpha")
    member = add_member(app, admin, a, full_name="Pat")
    entry = add_entry(app, admin, a, member)
    post(admin, f"/admin/projects/{a}/status", {"status": "archived"})
    post(admin, f"/admin/projects/{a}/contributions/{entry}/toggle", {"completed": "1"})
    add_entry(app, admin, a, member, "Too late")
    assert rows(app, "SELECT title, is_completed FROM contributions") == [("Work", 0)]
    assert "Work" in admin.get(f"/admin/projects/{a}/contributions").get_data(as_text=True)
    post(admin, f"/admin/projects/{a}/status", {"status": "active"})       # no confirmation
    assert rows(app, "SELECT status FROM projects") == [("archived",)]
    post(admin, f"/admin/projects/{a}/status", {"status": "active", "confirm": "yes"})
    assert rows(app, "SELECT status FROM projects") == [("active",)]


def test_regular_user_blocked_from_every_admin_route(app, admin):
    a = new_project(admin, "Alpha")
    client, user_id = register(app, admin)
    assert rows(app, "SELECT role FROM users WHERE id = ?", user_id) == [("contributor",)]
    checked = 0
    for rule in app.url_map.iter_rules():
        if not rule.rule.startswith("/admin"):
            continue
        url = (rule.rule.replace("<int:project_id>", str(a)).replace("<kind>", "summary")
               .replace("<int:member_id>", "1").replace("<int:task_id>", "1")
               .replace("<int:entry_id>", "1").replace("<int:user_id>", "1")
               .replace("<int:contributor_id>", "1"))
        for method in rule.methods & {"GET", "POST"}:
            response = client.get(url) if method == "GET" else post(client, url)
            assert response.status_code == 403, (method, url)
            anonymous = app.test_client()
            response = anonymous.get(url) if method == "GET" else post(anonymous, url)
            assert response.status_code == 302 and "/login" in response.location
            checked += 1
    assert checked > 30


def test_user_cannot_see_others_records(app, admin):
    a, b = new_project(admin, "Alpha"), new_project(admin, "Secret")
    sam, sam_id = register(app, admin, "sam")
    add_member(app, admin, a, source=f"user:{sam_id}")
    other = add_member(app, admin, a, full_name="Olive")
    add_entry(app, admin, a, other, "Olive private work")
    add_entry(app, admin, b, add_member(app, admin, b, full_name="Zed"), "Secret work")
    assert sam.get(f"/me/projects/{b}").status_code == 404
    assert "Olive private work" not in sam.get(f"/me/projects/{a}").get_data(as_text=True)
    mine = sam.get(f"/me/contributions?contributor=2&project={b}").get_data(as_text=True)
    assert "Secret work" not in mine and "Olive private work" not in mine
    assert sam.get("/me/submit/1").status_code == 404


def test_submission_review_flow(app, admin):
    a = new_project(admin, "Alpha")
    sam, sam_id = register(app, admin, "sam")
    member = add_member(app, admin, a, source=f"user:{sam_id}")
    post(sam, "/me/submit", {**entry_data(member, "Sam did it"), "project_id": a,
                             "status": "completed", "is_completed": "1"})
    query = "SELECT id, source, review_status, is_completed FROM contributions"
    entry, source, review, completed = rows(app, query)[0]
    assert (source, review, completed) == ("user_submission", "pending", 0)
    post(admin, f"/admin/projects/{a}/contributions/{entry}/toggle", {"completed": "1"})
    assert rows(app, query)[0][3] == 0
    post(admin, f"/admin/pending/{entry}", {"decision": "approve_complete"})
    assert rows(app, query)[0][2:] == ("approved", 1)


def test_pending_and_deactivated_accounts(app, admin):
    client, user_id = register(app, admin, "newbie", approve=False)
    assert post(client, "/login", {"username": "newbie", "password": PASSWORD}).status_code == 403
    post(admin, f"/admin/users/{user_id}", {"action": "approve"})
    post(client, "/login", {"username": "newbie", "password": PASSWORD})
    assert client.get("/me/").status_code == 200
    post(admin, f"/admin/users/{user_id}", {"action": "deactivate"})
    assert client.get("/me/").status_code == 302


def test_invitation_code_links_history(app, admin):
    a = new_project(admin, "Alpha")
    member = add_member(app, admin, a, full_name="Ivy")
    add_entry(app, admin, a, member, "Ivy old work")
    post(admin, f"/admin/projects/{a}/members/{member}", {"action": "invite"})
    code = rows(app, "SELECT invite_code FROM contributors")[0][0]
    client = app.test_client()
    post(client, "/register", {"full_name": "Ivy", "username": "ivy", "password": PASSWORD,
                               "invite_code": code})
    post(client, "/login", {"username": "ivy", "password": PASSWORD})
    assert "Ivy old work" in client.get("/me/contributions").get_data(as_text=True)


def test_csrf_rate_limit_and_host_check(app, admin):
    assert admin.post("/admin/projects/new", data={"name": "x", "status": "active"}).status_code == 400
    assert admin.get("/", headers={"Host": "evil.example"}).status_code == 400
    client = app.test_client()
    for _ in range(5):
        assert post(client, "/login", {"username": "admin", "password": "nope"}).status_code == 401
    assert post(client, "/login", {"username": "admin", "password": PASSWORD}).status_code == 429


def test_edit_and_delete_keep_audit_trail(app, admin):
    a = new_project(admin, "Alpha")
    member = add_member(app, admin, a, full_name="Pat")
    entry = add_entry(app, admin, a, member, "Old title")
    post(admin, f"/admin/projects/{a}/contributions/{entry}", entry_data(member, "New title"))
    assert "Old title → New title" in admin.get(f"/admin/projects/{a}/contributions/{entry}").get_data(as_text=True)
    post(admin, f"/admin/projects/{a}/contributions/{entry}/delete")
    assert rows(app, "SELECT COUNT(*) FROM contributions WHERE deleted_at IS NOT NULL") == [(1,)]
    assert "New title" not in admin.get(f"/admin/projects/{a}/contributions").get_data(as_text=True)


def test_csv_matches_database(app, admin):
    a = new_project(admin, "Alpha")
    member = add_member(app, admin, a, full_name="Pat")
    add_entry(app, admin, a, member, "=HYPERLINK(1)", effort_value="3", effort_unit="hours")
    add_entry(app, admin, a, member, "Second")
    text = admin.get(f"/admin/projects/{a}/export/contributions.csv").get_data(as_text=True)
    exported = list(csv.DictReader(io.StringIO(text.lstrip("﻿"))))
    assert sorted(int(r["id"]) for r in exported) == [r[0] for r in rows(app, "SELECT id FROM contributions")]
    assert {r["title"] for r in exported} == {"'=HYPERLINK(1)", "Second"}
    for kind in ("summary", "contributors"):
        assert "Pat" in admin.get(f"/admin/projects/{a}/export/{kind}.csv").get_data(as_text=True)


def test_backup_and_restore(app, admin, tmp_path):
    new_project(admin, "Keep me")
    response = post(admin, "/admin/backup")
    saved = tmp_path / "download.db"
    saved.write_bytes(response.data)
    new_project(admin, "Made later")
    safety = backup.restore(saved, app.config["DATABASE"])
    assert rows(app, "SELECT name FROM projects") == [("Keep me",)]
    assert safety.exists()
    junk = tmp_path / "junk.db"
    junk.write_text("not a database")
    with pytest.raises(ValueError):
        backup.restore(junk, app.config["DATABASE"])
    assert rows(app, "SELECT name FROM projects") == [("Keep me",)]


def test_every_page_renders(app, admin):
    a = new_project(admin, "Alpha")
    member = add_member(app, admin, a, full_name="Pat")
    post(admin, f"/admin/projects/{a}/tasks", {"title": "T", "status": "done", "assignees": str(member)})
    add_entry(app, admin, a, member, task_id="1", is_completed="1")
    for url in ["/admin/", "/admin/?project=1&from=2026-01-01", "/admin/projects", "/admin/projects?q=zzz",
                "/admin/projects/new", "/admin/projects/1", "/admin/projects/1/edit",
                "/admin/projects/1/members", f"/admin/projects/1/members/{member}",
                "/admin/projects/1/tasks", "/admin/projects/1/tasks/1", "/admin/projects/1/contributions",
                "/admin/projects/1/contributions/new", "/admin/projects/1/contributions/1",
                "/admin/contributions?q=Work", "/admin/pending", "/admin/users", "/admin/reports",
                "/admin/activity", "/admin/settings", "/profile", "/forgot-password"]:
        assert admin.get(url).status_code == 200, url
    post(admin, "/admin/settings", {"weight_completed": "1", "weight_points": "1",
                                    "weight_hours": "0.5", "weight_task": "2", "password_min_length": "8",
                                    "allow_submissions": "on", "require_approval": "on"})
    assert rows(app, "SELECT value FROM settings WHERE key='weight_hours'") == [("0.5",)]
    sam, sam_id = register(app, admin)
    add_member(app, admin, a, source=f"user:{sam_id}")
    for url in ["/me/", "/me/projects", "/me/projects/1", "/me/contributions", "/me/submit",
                "/me/submit?project_id=1"]:
        assert sam.get(url).status_code == 200, url


def test_editing_keeps_removed_member_and_status_choice(app, admin):
    a = new_project(admin, "Alpha")
    gone = add_member(app, admin, a, full_name="Zoe")
    add_member(app, admin, a, full_name="Abe")
    entry = add_entry(app, admin, a, gone)
    post(admin, f"/admin/projects/{a}/members/{gone}",
         {"full_name": "Zoe", "membership_status": "removed"})
    page = admin.get(f"/admin/projects/{a}/contributions/{entry}").get_data(as_text=True)
    assert f'value="{gone}" selected' in page
    post(admin, f"/admin/projects/{a}/contributions/{entry}", entry_data(gone, status="completed"))
    assert rows(app, "SELECT member_id, is_completed FROM contributions") == [(gone, 1)]


def test_command_line_demo_add_and_remove(app, admin, tmp_path):
    env = {**os.environ, "CT_DATA_DIR": str(tmp_path)}
    manage = Path(__file__).resolve().parents[1] / "manage.py"
    new_project(admin, "Real")
    for command in ("seed-demo", "remove-demo"):
        subprocess.run([sys.executable, manage, command], env=env, check=True, capture_output=True)
    assert rows(app, "SELECT name FROM projects") == [("Real",)]
    assert rows(app, "SELECT COUNT(*) FROM contributions") == [(0,)]
    copy = subprocess.run([sys.executable, manage, "backup"], env=env, check=True,
                          capture_output=True, text=True).stdout.strip()
    subprocess.run([sys.executable, manage, "restore", copy], env=env, input="RESTORE\n",
                   check=True, capture_output=True, text=True)
    assert rows(app, "SELECT name FROM projects") == [("Real",)]


def test_users_filter_promote_and_safe_delete(app, admin):
    a = new_project(admin, "Alpha")
    member = add_member(app, admin, a, full_name="History Person")
    person = rows(app, "SELECT contributor_id FROM project_members WHERE id = ?", member)[0][0]
    add_entry(app, admin, a, member)
    member_only = add_member(app, admin, a, full_name="Member Only")
    member_only_person = rows(app, "SELECT contributor_id FROM project_members WHERE id = ?",
                              member_only)[0][0]
    sam, sam_id = register(app, admin, username="sam")
    _pat, pat_id = register(app, admin, username="pat", approve=False)
    connection = sqlite3.connect(app.config["DATABASE"])
    spare = connection.execute(
        "INSERT INTO contributors (full_name, created_at, updated_at) VALUES (?, ?, ?)",
        ("Spare Person", "2026-12-01 00:00:00", "2026-12-01 00:00:00")).lastrowid
    connection.commit()
    connection.close()

    def users_page(query=""):
        return admin.get(f"/admin/users{query}").get_data(as_text=True)

    page = users_page()
    assert "Admin" in page and "Sam" in page and "History Person" in page and "Spare Person" in page
    assert "sam" not in users_page("?kind=admins") and "History Person" in users_page("?kind=no-account")
    assert "<h2>History Person <small" not in users_page("?kind=registered") and "Sam" in users_page("?kind=registered")
    assert "Spare Person" in users_page("?q=spare") and "Spare Person" not in users_page("?q=spare&kind=admins")

    # Confirmations use the shared in-page modal, not the browser's native prompt.
    assert 'id="confirm-modal"' in page and 'id="signout-form"' in page
    assert 'favicon.ico' in page and 'logo.png' in page
    assert 'data-confirm-title="Sign out?"' in page and 'data-confirm-title="Delete contributor?"' in page
    assert 'data-confirm-title="Delete account?"' in page and ">View profile</a>" in page
    assert 'theme-toggle' in page and 'icons.svg' in page and 'id="toasts"' in page
    assert 'data-auto-filter' in page and 'filter-submit' in page

    # Only an admin can promote, and only an active account can be promoted.
    assert post(sam, f"/admin/users/{sam_id}", {"action": "promote"}).status_code == 403
    post(admin, f"/admin/users/{pat_id}", {"action": "promote"})
    assert rows(app, "SELECT role, account_status FROM users WHERE id = ?", pat_id) == [("contributor", "pending")]
    post(admin, f"/admin/users/{sam_id}", {"action": "promote"})
    assert rows(app, "SELECT role FROM users WHERE id = ?", sam_id) == [("admin",)]
    assert sam.get("/admin/users").status_code == 200     # promoted user is admin immediately

    # Deleting a no-account contributor: refused with contributions, allowed without any —
    # including membership-only people, whose memberships are removed with them.
    post(admin, f"/admin/contributors/{person}/delete")
    assert rows(app, "SELECT id FROM contributors WHERE id = ?", person) == [(person,)]
    post(admin, f"/admin/contributors/{member_only_person}/delete")
    assert rows(app, "SELECT id FROM contributors WHERE id = ?", member_only_person) == []
    assert rows(app, "SELECT id FROM project_members WHERE contributor_id = ?", member_only_person) == []
    post(admin, f"/admin/contributors/{spare}/delete")
    assert rows(app, "SELECT id FROM contributors WHERE id = ?", spare) == []
    assert rows(app, "SELECT summary FROM activity_logs WHERE action = 'contributor_deleted'") == [
        (f"Deleted contributor without an account: Member Only (#{member_only_person})",),
        (f"Deleted contributor without an account: Spare Person (#{spare})",)]


def _set_password_minimum(app, value):
    connection = sqlite3.connect(app.config["DATABASE"])
    connection.execute("INSERT INTO settings (key, value) VALUES ('password_min_length', ?) "
                       "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(value),))
    connection.commit()
    connection.close()


def test_password_minimum_is_configurable_7_to_9(app, admin):
    def try_register(username, password):
        client = app.test_client()
        post(client, "/register", {"full_name": "New Person", "username": username, "password": password})
        return rows(app, "SELECT id FROM users WHERE username = ?", username)

    page = app.test_client().get("/register").get_data(as_text=True)
    assert "At least 8 characters" in page and "data-password-toggle" in page     # default minimum is 8
    assert "theme-fab" in page and "theme-init.js" in page                        # logged-out theme toggle
    assert try_register("sevenx", "1234567") == []
    assert try_register("eightx", "12345678") != []
    _set_password_minimum(app, 9)
    assert "At least 9 characters" in app.test_client().get("/register").get_data(as_text=True)
    assert try_register("eighttwo", "12345678") == []
    assert try_register("ninex", "123456789") != []
    _set_password_minimum(app, 7)
    assert try_register("seveny", "1234567") != []
    assert 'name="password_min_length"' in admin.get("/admin/settings").get_data(as_text=True)


def test_admin_user_profile_edit_deactivate_and_delete(app, admin):
    a = new_project(admin, "Alpha")
    member = add_member(app, admin, a, full_name="History Person")
    person = rows(app, "SELECT contributor_id FROM project_members WHERE id = ?", member)[0][0]
    add_entry(app, admin, a, member)
    sam, sam_id = register(app, admin, username="sam")
    post(admin, f"/admin/users/{sam_id}", {"action": "assign", "project_id": a})

    profile = admin.get(f"/admin/users/{sam_id}").get_data(as_text=True)
    assert "Alpha" in profile and "sam" in profile

    post(admin, f"/admin/users/{sam_id}",
         {"action": "edit", "full_name": "Samuel", "username": "samuel", "email": "samuel@example.com"})
    assert rows(app, "SELECT full_name, username, email FROM users WHERE id = ?", sam_id) == [
        ("Samuel", "samuel", "samuel@example.com")]
    post(admin, f"/admin/users/{sam_id}",
         {"action": "edit", "full_name": "Samuel", "username": "admin", "email": ""})
    assert rows(app, "SELECT username FROM users WHERE id = ?", sam_id) == [("samuel",)]

    post(admin, f"/admin/users/{sam_id}", {"action": "reset", "password": "temppass8"})
    assert sam.get("/admin/users").status_code == 302          # old session invalidated
    post(sam, "/login", {"username": "samuel", "password": PASSWORD})
    assert sam.get("/admin/users").status_code == 302          # old password no longer works (sent to login)
    post(sam, "/login", {"username": "samuel", "password": "temppass8"})
    assert sam.get("/admin/users").status_code == 403          # contributor, but logged in again

    post(admin, f"/admin/users/{sam_id}", {"action": "deactivate"})
    assert rows(app, "SELECT account_status FROM users WHERE id = ?", sam_id) == [("deactivated",)]
    assert sam.get("/admin/users").status_code == 302          # blocked at the door
    post(admin, f"/admin/users/{sam_id}", {"action": "approve"})
    assert rows(app, "SELECT account_status FROM users WHERE id = ?", sam_id) == [("active",)]

    post(admin, f"/admin/users/{sam_id}", {"action": "promote"})
    post(admin, f"/admin/users/{sam_id}", {"action": "delete"})
    assert rows(app, "SELECT id FROM users WHERE id = ?", sam_id) == []
    assert rows(app, "SELECT id FROM contributors WHERE full_name = 'Samuel'") == []

    _hist, hist_id = register(app, admin, username="histuser")
    post(admin, f"/admin/users/{hist_id}", {"action": "link", "contributor_id": person})
    post(admin, f"/admin/users/{hist_id}", {"action": "delete"})
    assert rows(app, "SELECT id FROM users WHERE id = ?", hist_id) == []
    assert rows(app, "SELECT user_id FROM contributors WHERE id = ?", person) == [(None,)]
    assert rows(app, "SELECT COUNT(*) FROM contributions") == [(1,)]

    own_id = rows(app, "SELECT id FROM users WHERE role = 'admin'")[0][0]
    post(admin, f"/admin/users/{own_id}", {"action": "delete"})
    assert rows(app, "SELECT id FROM users WHERE id = ?", own_id) == [(own_id,)]


def test_activity_clear(app, admin):
    new_project(admin, "Alpha")
    sam, _sam_id = register(app, admin, username="sam")
    assert post(sam, "/admin/activity/clear").status_code == 403
    before = rows(app, "SELECT COUNT(*) FROM activity_logs")[0][0]
    assert before > 1
    post(admin, "/admin/activity/clear")
    assert rows(app, "SELECT action, summary FROM activity_logs") == [
        ("activity_cleared", f"Activity log cleared ({before} entries deleted)")]


def test_delete_with_only_soft_deleted_contributions(app, admin):
    """Entries already deleted (soft-deleted) must not block deleting the
    contributor: they are invisible everywhere and their deletion is in the
    activity log, so they are purged together with the memberships instead
    of failing on the membership foreign key."""
    a = new_project(admin, "Alpha")
    member = add_member(app, admin, a, full_name="Soft Only")
    person = rows(app, "SELECT contributor_id FROM project_members WHERE id = ?", member)[0][0]
    entry = add_entry(app, admin, a, member)
    post(admin, f"/admin/projects/{a}/contributions/{entry}/delete")
    assert rows(app, "SELECT deleted_at IS NOT NULL FROM contributions") == [(1,)]

    post(admin, f"/admin/contributors/{person}/delete")       # no live entries: allowed now
    assert rows(app, "SELECT id FROM contributors WHERE id = ?", person) == []
    assert rows(app, "SELECT COUNT(*) FROM project_members WHERE contributor_id = ?", person) == [(0,)]
    assert rows(app, "SELECT COUNT(*) FROM contributions") == [(0,)]

    # Same for a linked account: with no live history the person goes too.
    member2 = add_member(app, admin, a, full_name="Soft Linked")
    person2 = rows(app, "SELECT contributor_id FROM project_members WHERE id = ?", member2)[0][0]
    entry2 = add_entry(app, admin, a, member2)
    post(admin, f"/admin/projects/{a}/contributions/{entry2}/delete")
    sam, sam_id = register(app, admin, username="sam")
    post(admin, f"/admin/users/{sam_id}", {"action": "link", "contributor_id": person2})
    post(admin, f"/admin/users/{sam_id}", {"action": "delete"})
    assert rows(app, "SELECT id FROM users WHERE id = ?", sam_id) == []
    assert rows(app, "SELECT id FROM contributors WHERE id = ?", person2) == []
    assert rows(app, "SELECT COUNT(*) FROM project_members WHERE contributor_id = ?", person2) == [(0,)]
    assert rows(app, "SELECT COUNT(*) FROM contributions") == [(0,)]


def test_icon_assets_match_sprite():
    root = Path(__file__).resolve().parents[1]
    assets = sorted(p.stem for p in (root / "assets" / "icons").glob("*.svg"))
    sprite = (root / "tracker" / "static" / "icons.svg").read_text(encoding="utf-8")
    assert assets == sorted(re.findall(r'id="icon-([^"]+)"', sprite))
    assert {"sun", "moon", "eye", "eye-off"} <= set(assets)
    # Stroke/fill must be on the shapes themselves: attributes on <symbol> do not
    # inherit into <use> shadow trees, which made stroke-only icons invisible.
    assert sprite.count('stroke="currentColor"') >= 37
    templates = "\n".join(p.read_text(encoding="utf-8") for p in (root / "tracker" / "templates").glob("*.html"))
    assert templates.count("<use ") == templates.count('<svg viewBox="0 0 24 24"')   # every icon scales, none clip


def test_project_cards_are_fully_clickable(app, admin):
    a = new_project(admin, "Alpha")
    assert "project-row stretched-card" in admin.get("/admin/projects").get_data(as_text=True)
    sam, sam_id = register(app, admin, "sam")
    member = add_member(app, admin, a, source=f"user:{sam_id}")
    assert "member-project-card stretched-card" in sam.get("/me/projects").get_data(as_text=True)
    post(sam, "/me/submit", {**entry_data(member, "Pending work"), "project_id": a})
    assert "queue-card stretched-card" in admin.get("/admin/pending").get_data(as_text=True)


def test_member_logs_contribution_from_assigned_task(app, admin):
    a = new_project(admin, "Alpha")
    sam, sam_id = register(app, admin, "sam")
    member = add_member(app, admin, a, source=f"user:{sam_id}")
    post(admin, f"/admin/projects/{a}/tasks",
         {"title": "Relief goods packing", "status": "todo", "visible_to_members": "1",
          "assignees": str(member), "due_date": "2026-12-20"})
    task = rows(app, "SELECT MAX(id) FROM tasks")[0][0]
    page = sam.get(f"/me/projects/{a}").get_data(as_text=True)
    assert "assigned to you" in page and "Log contribution" in page and f"task_id={task}" in page
    form = sam.get(f"/me/submit?project_id={a}&task_id={task}").get_data(as_text=True)
    assert 'value="Relief goods packing"' in form        # title prefilled from the task
    assert f'value="{task}" selected' in form            # linked task preselected
    assert "Logging a contribution for task" in form
    # Submitting straight from there links the entry to the task.
    post(sam, "/me/submit", {**entry_data(member, "Relief goods packing"), "project_id": a,
                             "task_id": str(task), "status": "completed", "is_completed": "1"})
    assert rows(app, "SELECT task_id, review_status FROM contributions")[0] == (task, "pending")
    # A task that is not in this project is never preselected (the title
    # stays empty and the task option renders unselected).
    other = sam.get(f"/me/submit?project_id={a}&task_id=999").get_data(as_text=True)
    assert 'maxlength="200" value=""' in other and f'<option value="{task}" >' in other
    assert "Logging a contribution for task" not in other


def test_admin_can_remove_contributor_from_project(app, admin):
    a = new_project(admin, "Alpha")
    sam, sam_id = register(app, admin, "sam")
    member = add_member(app, admin, a, source=f"user:{sam_id}")
    add_entry(app, admin, a, member, "Sam's work")
    # Only admins may remove: a contributor gets a 403 and nothing changes.
    assert sam.post(f"/admin/projects/{a}/members/{member}/remove",
                    data={"csrf_token": token(sam)}).status_code == 403
    assert rows(app, "SELECT membership_status FROM project_members")[0][0] == "active"
    # The members list offers the action; using it removes them from the roster.
    assert ">Remove</button>" in admin.get(f"/admin/projects/{a}/members").get_data(as_text=True)
    response = post(admin, f"/admin/projects/{a}/members/{member}/remove")
    assert response.status_code == 302 and f"/admin/projects/{a}/members" in response.location
    assert rows(app, "SELECT membership_status FROM project_members")[0][0] == "removed"
    # A refreshed list no longer shows them; ?show=removed still does (to reinstate).
    default = admin.get(f"/admin/projects/{a}/members").get_data(as_text=True)
    assert f"/admin/projects/{a}/members/{member}" not in default
    assert "Show removed contributors (1)" in default
    shown = admin.get(f"/admin/projects/{a}/members?show=removed").get_data(as_text=True)
    assert f"/admin/projects/{a}/members/{member}" in shown and ">Removed<" in shown
    # Their recorded history is untouched, but project access is gone.
    assert rows(app, "SELECT COUNT(*) FROM contributions") == [(1,)]
    assert sam.get(f"/me/projects/{a}").status_code == 404
    gone = sam.post("/me/submit", data={"csrf_token": token(sam), "project_id": str(a),
                                        **entry_data(member, "Late work")})
    assert gone.status_code == 404
    # Removing again is reported, not silently repeated.
    again = post(admin, f"/admin/projects/{a}/members/{member}/remove", headers={"Referer": f"/admin/projects/{a}/members"})
    assert "already been removed" in admin.get(f"/admin/projects/{a}/members").get_data(as_text=True)
    # An archived project cannot be changed.
    b = new_project(admin, "Beta")
    member_b = add_member(app, admin, b, source=f"user:{sam_id}")
    post(admin, f"/admin/projects/{b}/status", {"status": "archived"})
    post(admin, f"/admin/projects/{b}/members/{member_b}/remove", headers={"Referer": f"/admin/projects/{b}/members"})
    assert rows(app, "SELECT membership_status FROM project_members WHERE id = ?", member_b)[0][0] == "active"


def test_admin_can_remove_task_done_or_open(app, admin):
    a = new_project(admin, "Alpha")
    sam, sam_id = register(app, admin, "sam")
    member = add_member(app, admin, a, source=f"user:{sam_id}")

    def make_task(title, status):
        post(admin, f"/admin/projects/{a}/tasks",
             {"title": title, "status": status, "visible_to_members": "1",
              "assignees": str(member), "due_date": "2026-12-20"})
        return rows(app, "SELECT MAX(id) FROM tasks")[0][0]

    open_task = make_task("Open packing task", "todo")
    done_task = make_task("Finished packing task", "done")
    entry = add_entry(app, admin, a, member, "Packed boxes", task_id=str(done_task),
                      status="completed", is_completed="1")
    # Only admins may remove: a contributor gets a 403 and nothing changes.
    assert sam.post(f"/admin/projects/{a}/tasks/{open_task}/remove",
                    data={"csrf_token": token(sam)}).status_code == 403
    assert rows(app, "SELECT status FROM tasks WHERE id = ?", open_task)[0][0] == "todo"
    # An open task can be removed; it leaves the admin and member lists on refresh.
    post(admin, f"/admin/projects/{a}/tasks/{open_task}/remove")
    assert rows(app, "SELECT status FROM tasks WHERE id = ?", open_task)[0][0] == "cancelled"
    assert "Open packing task" not in admin.get(f"/admin/projects/{a}/tasks").get_data(as_text=True)
    assert "Open packing task" in admin.get(f"/admin/projects/{a}/tasks?show=cancelled").get_data(as_text=True)
    assert "Open packing task" not in sam.get(f"/me/projects/{a}").get_data(as_text=True)
    # A done task can be removed too, without touching its linked contribution.
    post(admin, f"/admin/projects/{a}/tasks/{done_task}/remove")
    assert rows(app, "SELECT status, completed_at FROM tasks WHERE id = ?", done_task)[0] == ("cancelled", None)
    assert rows(app, "SELECT task_id FROM contributions WHERE id = ?", entry)[0][0] == done_task
    # Removing again is reported, not silently repeated.
    post(admin, f"/admin/projects/{a}/tasks/{done_task}/remove",
         headers={"Referer": f"/admin/projects/{a}/tasks?show=cancelled"})
    assert "already been removed" in admin.get(
        f"/admin/projects/{a}/tasks?show=cancelled").get_data(as_text=True)
    # An archived project cannot be changed.
    b = new_project(admin, "Beta")
    post(admin, f"/admin/projects/{b}/tasks",
         {"title": "Frozen task", "status": "todo", "visible_to_members": "1"})
    frozen = rows(app, "SELECT MAX(id) FROM tasks")[0][0]
    post(admin, f"/admin/projects/{b}/status", {"status": "archived"})
    post(admin, f"/admin/projects/{b}/tasks/{frozen}/remove",
         headers={"Referer": f"/admin/projects/{b}/tasks"})
    assert rows(app, "SELECT status FROM tasks WHERE id = ?", frozen)[0][0] == "todo"


def test_username_with_spaces_or_accents_is_accepted(app, admin):
    # Regression: "Dummy Two" was rejected for its space even though it is a
    # perfectly ordinary username; spaces now become underscores, and
    # accented letters are letters too.
    for typed, stored in (("Dummy Two", "Dummy_Two"), ("José", "José"), ("Niña", "Niña")):
        client = app.test_client()
        post(client, "/register", {"full_name": typed, "username": typed,
                                   "password": PASSWORD, "role": "admin"})
        assert rows(app, "SELECT username FROM users WHERE username = ?", stored) == [(stored,)]
    # Genuinely invalid usernames are still refused.
    for bad in ("a@b", "ab", "has@at"):
        client = app.test_client()
        post(client, "/register", {"full_name": "Bad", "username": bad,
                                   "password": PASSWORD, "role": "admin"})
        assert rows(app, "SELECT id FROM users WHERE username = ?", bad) == []


def test_pinned_or_wildcard_lan_host_is_trusted(tmp_path, monkeypatch):
    monkeypatch.setenv("CT_HOST", "10.11.12.13")
    pinned = create_app(tmp_path / "pinned", testing=True)
    assert "10.11.12.13" in pinned.config["TRUSTED_HOSTS"]   # one WLAN/Ethernet address
    monkeypatch.setenv("CT_HOST", "0.0.0.0")
    wildcard = create_app(tmp_path / "wild", testing=True)
    for ip in lan_ipv4_addresses():
        assert ip in wildcard.config["TRUSTED_HOSTS"]
    monkeypatch.delenv("CT_HOST")
    plain = create_app(tmp_path / "plain", testing=True)
    assert "10.11.12.13" not in plain.config["TRUSTED_HOSTS"]


def test_peso_effort_unit_and_admin_review_adjustment(app, admin):
    a = new_project(admin, "Alpha")
    sam, sam_id = register(app, admin, "sam")
    member = add_member(app, admin, a, source=f"user:{sam_id}")
    # Effort can be logged in hours as before, or in peso.
    post(sam, "/me/submit", {**entry_data(member, "Hour work"), "project_id": a,
                             "effort_value": "2", "effort_unit": "hours"})
    post(sam, "/me/submit", {**entry_data(member, "Paid work"), "project_id": a,
                             "effort_value": "999", "effort_unit": "peso"})
    entries = rows(app, "SELECT id, effort_value, effort_unit FROM contributions ORDER BY id")
    assert entries[1][1:] == (999.0, "peso")
    # The review form shows the submitted effort for the admin to adjust.
    assert ">peso</option>" in admin.get("/admin/pending").get_data(as_text=True)
    # Admin corrects it to the amount the work deserved while approving.
    post(admin, f"/admin/pending/{entries[1][0]}", {"decision": "approve_complete",
                                                    "effort_value": "500", "effort_unit": "peso"})
    assert rows(app, """SELECT effort_value, effort_unit, review_status, is_completed
        FROM contributions WHERE id = ?""", entries[1][0])[0] == (500.0, "peso", "approved", 1)
    assert "500 peso" in admin.get(f"/admin/projects/{a}/contributions").get_data(as_text=True)
    # Peso is neither hours nor points: dashboards still compute fine.
    assert admin.get("/admin/").status_code == 200
    # Clearing the effort at review removes it.
    post(admin, f"/admin/pending/{entries[0][0]}", {"decision": "approve",
                                                    "effort_value": "", "effort_unit": "hours"})
    assert rows(app, "SELECT effort_value, effort_unit FROM contributions WHERE id = ?",
                entries[0][0])[0] == (None, None)


def test_review_from_contributions_and_notification_bell(app, admin):
    a = new_project(admin, "Alpha")
    sam, sam_id = register(app, admin, "sam")
    member = add_member(app, admin, a, source=f"user:{sam_id}")
    for title in ("First pending", "Second pending"):
        post(sam, "/me/submit", {**entry_data(member, title), "project_id": a})
    first, second = [r[0] for r in rows(app, "SELECT id FROM contributions ORDER BY id")]

    page = admin.get("/admin/").get_data(as_text=True)
    assert "2 submission(s) await review" in page and "data-notifications" in page
    assert "First pending" in page and "Second pending" in page
    assert ">Review</th>" in admin.get("/admin/contributions").get_data(as_text=True)

    response = post(admin, f"/admin/pending/{first}", {"decision": "approve_complete"},
                    headers={"Referer": "http://localhost/admin/contributions"})
    assert "/admin/contributions" in response.location
    assert rows(app, "SELECT review_status, status FROM contributions WHERE id = ?", first) == [("approved", "completed")]

    response = post(admin, f"/admin/pending/{second}", {"decision": "approve"},
                    headers={"Referer": "http://localhost/admin/"})
    assert response.location.endswith("/admin/")
    assert rows(app, "SELECT review_status, status FROM contributions WHERE id = ?", second) == [("approved", "in_progress")]
    assert "submission(s) await review" not in admin.get("/admin/").get_data(as_text=True)

    b = new_project(admin, "Beta")
    member_b = add_member(app, admin, b, source=f"user:{sam_id}")
    post(sam, "/me/submit", {**entry_data(member_b, "Archived pending"), "project_id": b})
    archived_entry = rows(app, "SELECT id FROM contributions WHERE title = 'Archived pending'")[0][0]
    post(admin, f"/admin/projects/{b}/status", {"status": "archived"})
    assert "Project archived — reopen to review" in admin.get("/admin/").get_data(as_text=True)
    post(admin, f"/admin/pending/{archived_entry}", {"decision": "approve_complete"})
    assert rows(app, "SELECT review_status FROM contributions WHERE id = ?", archived_entry) == [("pending",)]


def test_admin_creates_test_user(app, admin):
    a = new_project(admin, "Alpha")
    assert "Add a registered user" in admin.get("/admin/users").get_data(as_text=True)
    post(admin, "/admin/users/create",
         {"full_name": "[TEST] Dummy One", "username": "dummyone",
          "email": "dummy@example.com", "password": "12345678"})
    dummy_id = rows(app, "SELECT id FROM users WHERE username = ?", "dummyone")[0][0]
    assert rows(app, "SELECT role, account_status FROM users WHERE id = ?", dummy_id) == [("contributor", "active")]

    dummy = app.test_client()                       # the dummy can log in and use the member area
    post(dummy, "/login", {"username": "dummyone", "password": "12345678"})
    assert dummy.get("/me/").status_code == 200
    assert post(dummy, "/admin/users/create",
                {"full_name": "Nope", "username": "nope", "password": "12345678"}).status_code == 403

    post(admin, "/admin/users/create",
         {"full_name": "[TEST] Shorty", "username": "shorty", "password": "1234567"})
    post(admin, "/admin/users/create",
         {"full_name": "[TEST] Copy", "username": "dummyone", "password": "12345678"})
    assert rows(app, "SELECT COUNT(*) FROM users WHERE username IN ('shorty', 'dummyone')") == [(1,)]

    post(admin, f"/admin/users/{dummy_id}", {"action": "assign", "project_id": a})
    member = rows(app, """SELECT m.id FROM project_members m JOIN contributors c ON c.id = m.contributor_id
        WHERE c.user_id = ?""", dummy_id)[0][0]
    entry = add_entry(app, admin, a, member, title="Dummy work")
    assert rows(app, "SELECT COUNT(*) FROM contributions WHERE id = ?", entry) == [(1,)]


def test_team_leader_assignment_badges_and_multiple_projects(app, admin):
    a, b, c = (new_project(admin, name) for name in ("Alpha", "Beta", "Gamma"))
    lee, lee_id = register(app, admin, "lee")
    ma = add_member(app, admin, a, source=f"user:{lee_id}")
    mb = add_member(app, admin, b, source=f"user:{lee_id}")
    mc = add_member(app, admin, c, source=f"user:{lee_id}")
    for project, member in ((a, ma), (b, mb)):   # lead two projects via the membership form
        post(admin, f"/admin/projects/{project}/members/{member}",
             {"full_name": "Lee", "project_role": "Lead", "access_level": "team_leader",
              "membership_status": "active"})
    assert rows(app, "SELECT project_id, access_level FROM project_members ORDER BY project_id") == [
        (a, "team_leader"), (b, "team_leader"), (c, "member")]

    page = lee.get("/me/projects").get_data(as_text=True)   # every project, not just one
    for name in ("Alpha", "Beta", "Gamma"):
        assert name in page
    assert page.count(">Team Leader</span>") == 2 and ">Member</span>" in page
    dash = lee.get("/me/").get_data(as_text=True)
    assert dash.count(">Team Leader</span>") == 2 and "3" in dash
    assert '<span class="badge admin">Admin</span>' in admin.get("/admin/projects").get_data(as_text=True)

    mine = lee.get(f"/me/projects/{a}").get_data(as_text=True)
    assert ">Team Leader</span>" in mine and "Contribution manager" in mine
    assert ">Member</span>" in lee.get(f"/me/projects/{c}").get_data(as_text=True)
    assert lee.get(f"/admin/projects/{a}").status_code == 200       # led: admin overview
    assert lee.get(f"/admin/projects/{c}").status_code == 404       # plain member: no admin overview

    # A contributor without an account cannot be made team leader.
    olive = add_member(app, admin, a, full_name="Olive")
    post(admin, f"/admin/projects/{a}/members/{olive}",
         {"full_name": "Olive", "access_level": "team_leader", "membership_status": "active"},
         headers={"Referer": f"/admin/projects/{a}/members/{olive}"})
    assert rows(app, "SELECT access_level FROM project_members WHERE id = ?", olive) == [("member",)]


def test_team_leader_scoped_powers_and_admin_denials(app, admin):
    a, b = new_project(admin, "Alpha"), new_project(admin, "Beta")
    lee, lee_id = register(app, admin, "lee")
    sam, sam_id = register(app, admin, "sam")
    pat, pat_id = register(app, admin, "pat")
    lee_a = add_member(app, admin, a, source=f"user:{lee_id}")
    sam_a = add_member(app, admin, a, source=f"user:{sam_id}")
    lee_b = add_member(app, admin, b, source=f"user:{lee_id}")
    pat_b = add_member(app, admin, b, source=f"user:{pat_id}")
    connection = sqlite3.connect(app.config["DATABASE"])
    connection.execute("UPDATE project_members SET access_level = 'team_leader' WHERE id = ?", (lee_a,))
    connection.commit()
    connection.close()

    post(sam, "/me/submit", {**entry_data(sam_a, "Alpha pending"), "project_id": a})
    post(pat, "/me/submit", {**entry_data(pat_b, "Beta pending"), "project_id": b})
    alpha_pending, beta_pending = [r[0] for r in rows(app, "SELECT id FROM contributions ORDER BY id")]

    page = lee.get("/admin/pending").get_data(as_text=True)   # only the led project's queue
    assert "Alpha pending" in page and "Beta pending" not in page
    assert post(lee, f"/admin/pending/{beta_pending}", {"decision": "approve_complete"},
                headers={"Referer": "/admin/pending"}).status_code == 404
    assert rows(app, "SELECT review_status FROM contributions WHERE id = ?", beta_pending) == [("pending",)]
    post(lee, f"/admin/pending/{alpha_pending}", {"decision": "approve_complete"})
    assert rows(app, "SELECT review_status, is_completed FROM contributions WHERE id = ?",
                alpha_pending) == [("approved", 1)]

    entry = add_entry(app, admin, a, sam_a, "Alpha work")
    post(lee, f"/admin/projects/{a}/contributions/new", entry_data(sam_a, "Leader added"))
    post(lee, f"/admin/projects/{a}/contributions/{entry}", entry_data(sam_a, "Leader edited"))
    post(lee, f"/admin/projects/{a}/contributions/{entry}/toggle", {"completed": "1"})
    assert rows(app, "SELECT title, is_completed FROM contributions WHERE id = ?", entry) == [("Leader edited", 1)]
    manager = lee.get("/admin/contributions").get_data(as_text=True)
    assert "Leader added" in manager and "Beta pending" not in manager
    assert lee.get(f"/admin/projects/{a}/contributions").status_code == 200
    assert lee.get(f"/admin/projects/{b}/contributions").status_code == 404
    post(lee, f"/admin/projects/{b}/contributions/new", entry_data(pat_b, "Sneaky"))
    assert rows(app, "SELECT COUNT(*) FROM contributions WHERE title = 'Sneaky'") == [(0,)]

    post(lee, f"/admin/projects/{a}/tasks",
         {"title": "Leader task", "status": "todo", "visible_to_members": "1", "assignees": str(sam_a)})
    task = rows(app, "SELECT MAX(id) FROM tasks")[0][0]
    assert rows(app, "SELECT task_id, member_id FROM task_assignees WHERE task_id = ?", task) == [(task, sam_a)]
    post(lee, f"/admin/projects/{a}/tasks/{task}/toggle", {"completed": "1"})
    assert rows(app, "SELECT status FROM tasks WHERE id = ?", task) == [("done",)]
    assert lee.get(f"/admin/projects/{a}/tasks").status_code == 200
    tasks_page = lee.get(f"/admin/projects/{a}/tasks").get_data(as_text=True)
    assert "Remove task?" not in tasks_page and "Leader task" in tasks_page
    assert lee.get(f"/admin/projects/{a}/tasks/{task}").status_code == 200
    assert "Delete entry" not in lee.get(f"/admin/projects/{a}/contributions/{entry}").get_data(as_text=True)
    assert lee.get(f"/admin/projects/{b}/tasks").status_code == 404

    olive = add_member(app, admin, a, full_name="Olive")
    olive_person = rows(app, "SELECT contributor_id FROM project_members WHERE id = ?", olive)[0][0]
    denied_gets = ["/admin/", "/admin/projects", "/admin/projects/new", f"/admin/projects/{a}/edit",
                   f"/admin/projects/{a}/members", f"/admin/projects/{a}/members/{sam_a}",
                   "/admin/users", f"/admin/users/{sam_id}", "/admin/reports", "/admin/activity",
                   "/admin/settings", f"/admin/projects/{a}/export/summary.csv"]
    for url in denied_gets:
        assert lee.get(url).status_code == 403, url
    denied_posts = [
        (f"/admin/projects/{a}/status", {"status": "archived"}),
        (f"/admin/projects/{a}/delete", {"confirm_name": "Alpha"}),
        (f"/admin/projects/{a}/members/{sam_a}/remove", None),
        (f"/admin/projects/{a}/contributions/{entry}/delete", None),
        (f"/admin/projects/{a}/tasks/{task}/remove", None),
        (f"/admin/contributors/{olive_person}/delete", None),
        ("/admin/users/create", {"full_name": "Nope", "username": "nope", "password": "12345678"}),
        (f"/admin/users/{sam_id}", {"action": "delete"}),
        (f"/admin/users/{sam_id}", {"action": "deactivate"}),
        (f"/admin/users/{sam_id}", {"action": "promote"}),
        (f"/admin/users/{sam_id}", {"action": "set_role", "new_role": "admin"}),
        ("/admin/backup", None),
        ("/admin/activity/clear", None),
    ]
    for url, data in denied_posts:
        assert post(lee, url, data).status_code == 403, url
    assert rows(app, "SELECT name FROM projects WHERE id = ?", a) == [("Alpha",)]
    assert rows(app, "SELECT role, account_status FROM users WHERE id = ?", sam_id) == [("contributor", "active")]
    assert rows(app, "SELECT membership_status FROM project_members WHERE id = ?", sam_a) == [("active",)]
    assert rows(app, "SELECT deleted_at FROM contributions WHERE id = ?", entry) == [(None,)]
    assert rows(app, "SELECT status FROM tasks WHERE id = ?", task) == [("done",)]

    # Archived led projects are read-only for team leaders too.
    post(admin, f"/admin/projects/{a}/status", {"status": "archived"})
    post(lee, f"/admin/projects/{a}/contributions/{entry}/toggle", {"completed": "0"})
    assert rows(app, "SELECT is_completed FROM contributions WHERE id = ?", entry) == [(1,)]


def test_team_leader_sidebar_notifications_and_profile(app, admin):
    a, b = new_project(admin, "Alpha"), new_project(admin, "Beta")
    lee, lee_id = register(app, admin, "lee")
    sam, sam_id = register(app, admin, "sam")
    pat, pat_id = register(app, admin, "pat")
    register(app, admin, "waiting", approve=False)
    lee_a = add_member(app, admin, a, source=f"user:{lee_id}")
    sam_a = add_member(app, admin, a, source=f"user:{sam_id}")
    lee_b = add_member(app, admin, b, source=f"user:{lee_id}")
    pat_b = add_member(app, admin, b, source=f"user:{pat_id}")
    connection = sqlite3.connect(app.config["DATABASE"])
    connection.execute("UPDATE project_members SET access_level = 'team_leader' WHERE id = ?", (lee_a,))
    connection.commit()
    connection.close()
    post(sam, "/me/submit", {**entry_data(sam_a, "Alpha pending"), "project_id": a})
    post(pat, "/me/submit", {**entry_data(pat_b, "Beta pending"), "project_id": b})

    page = lee.get("/me/projects").get_data(as_text=True)
    assert "Pending submissions" in page and "data-notifications" in page
    assert "Alpha pending" in page and "Beta pending" not in page
    assert "await approval" not in page            # pending user approvals stay admin-only
    assert 'href="/profile"' in page and lee.get("/profile").status_code == 200
    assert "Beta" in page and page.count(">Team Leader</span>") == 1 and ">Member</span>" in page
    assert "data-notifications" not in sam.get("/me/projects").get_data(as_text=True)


def test_demote_admin_to_team_leader_or_member(app, admin):
    a, b = new_project(admin, "Alpha"), new_project(admin, "Beta")
    pat, pat_id = register(app, admin, "pat")
    post(admin, f"/admin/users/{pat_id}", {"action": "promote"})
    assert rows(app, "SELECT role FROM users WHERE id = ?", pat_id) == [("admin",)]
    # Pat has no contributor record yet (admins need none): demotion creates one.
    post(admin, f"/admin/users/{pat_id}",
         {"action": "set_role", "new_role": "team_leader", "project_ids": [str(a), str(b)]})
    assert rows(app, "SELECT role FROM users WHERE id = ?", pat_id) == [("contributor",)]
    assert rows(app, "SELECT project_id, access_level FROM project_members ORDER BY project_id") == [
        (a, "team_leader"), (b, "team_leader")]
    assert pat.get("/admin/users").status_code == 403            # admin powers gone at once
    assert pat.get("/admin/pending").status_code == 200
    assert pat.get(f"/admin/projects/{a}").status_code == 200
    assert ">Team Leader</span>" in pat.get("/me/projects").get_data(as_text=True)
    assert "team-leaders" in admin.get("/admin/users").get_data(as_text=True)

    post(admin, f"/admin/users/{pat_id}", {"action": "set_role", "new_role": "member"})
    assert rows(app, "SELECT access_level FROM project_members ORDER BY project_id") == [
        ("member",), ("member",)]                                 # memberships kept, leadership gone
    assert pat.get("/admin/pending").status_code == 403
    assert ">Member</span>" in pat.get("/me/projects").get_data(as_text=True)

    # Team leader needs a project; administrator needs an approved account; no self-demotion.
    sam, sam_id = register(app, admin, "sam")
    post(admin, f"/admin/users/{sam_id}", {"action": "set_role", "new_role": "team_leader"},
         headers={"Referer": f"/admin/users/{sam_id}"})
    assert rows(app, "SELECT COUNT(*) FROM project_members m JOIN contributors c ON c.id = m.contributor_id "
                     "WHERE c.user_id = ? AND m.access_level = 'team_leader'", sam_id) == [(0,)]
    _pending, pending_id = register(app, admin, "newbie", approve=False)
    post(admin, f"/admin/users/{pending_id}", {"action": "set_role", "new_role": "admin"},
         headers={"Referer": f"/admin/users/{pending_id}"})
    assert rows(app, "SELECT role FROM users WHERE id = ?", pending_id) == [("contributor",)]
    own_id = rows(app, "SELECT id FROM users WHERE username = 'admin'")[0][0]
    post(admin, f"/admin/users/{own_id}",
         {"action": "set_role", "new_role": "member", "project_ids": [str(a)]},
         headers={"Referer": f"/admin/users/{own_id}"})
    assert rows(app, "SELECT role FROM users WHERE id = ?", own_id) == [("admin",)]


def test_admin_deletes_project_permanently(app, admin):
    a, b = new_project(admin, "Alpha"), new_project(admin, "Beta")
    lee, lee_id = register(app, admin, "lee")
    shared = add_member(app, admin, a, full_name="Shared Person")
    person = rows(app, "SELECT contributor_id FROM project_members WHERE id = ?", shared)[0][0]
    add_member(app, admin, b, source=f"person:{person}")
    lee_a = add_member(app, admin, a, source=f"user:{lee_id}")
    entry_a = add_entry(app, admin, a, shared, "Alpha only work")
    entry_b_member = rows(app, "SELECT id FROM project_members WHERE project_id = ?", b)[0][0]
    add_entry(app, admin, b, entry_b_member, "Beta work")
    post(admin, f"/admin/projects/{a}/tasks",
         {"title": "Alpha task", "status": "todo", "visible_to_members": "1", "assignees": str(shared)})
    connection = sqlite3.connect(app.config["DATABASE"])
    connection.execute("UPDATE project_members SET access_level = 'team_leader' WHERE id = ?", (lee_a,))
    connection.commit()
    connection.close()
    assert "Delete project permanently" in admin.get(f"/admin/projects/{a}").get_data(as_text=True)
    assert "Delete project" not in lee.get(f"/admin/projects/{a}").get_data(as_text=True)

    assert post(lee, f"/admin/projects/{a}/delete", {"confirm_name": "Alpha"}).status_code == 403
    post(admin, f"/admin/projects/{a}/delete", {"confirm_name": "Alph"},
         headers={"Referer": f"/admin/projects/{a}"})
    assert rows(app, "SELECT name FROM projects WHERE id = ?", a) == [("Alpha",)]   # wrong name: kept
    post(admin, f"/admin/projects/{a}/delete", {"confirm_name": "alpha"})           # exact (any case)
    assert rows(app, "SELECT name FROM projects ORDER BY id") == [("Beta",)]
    assert rows(app, "SELECT title FROM contributions") == [("Beta work",)]
    assert rows(app, "SELECT COUNT(*) FROM tasks") == [(0,)]
    assert rows(app, "SELECT project_id FROM project_members") == [(b,)]
    assert rows(app, "SELECT id FROM contributors WHERE id = ?", person) == [(person,)]   # person kept
    assert rows(app, "SELECT id FROM users WHERE id = ?", lee_id) == [(lee_id,)]
    assert rows(app, "SELECT project_id, summary FROM activity_logs WHERE action = 'project_deleted'") == [
        (None, f"Project deleted: Alpha (#{a}) — 1 contribution(s), 1 task(s), 2 member link(s) removed")]
    assert "Alpha" not in admin.get("/admin/projects").get_data(as_text=True)
    # Lee led only Alpha, so with it gone she is a plain contributor again: 403 from the admin area.
    assert lee.get(f"/admin/projects/{a}").status_code == 403
    assert lee.get(f"/me/projects/{a}").status_code == 404

    post(admin, f"/admin/projects/{b}/status", {"status": "archived"})
    post(admin, f"/admin/projects/{b}/delete", {"confirm_name": "Beta"})   # archived deletes too
    assert rows(app, "SELECT COUNT(*) FROM projects") == [(0,)]
