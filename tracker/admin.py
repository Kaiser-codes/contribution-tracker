"""Administrator and team-leader area.

Admins reach every route. A contributor who leads at least one project
(team_leader membership) may reach only the routes marked for leaders,
and only for projects they lead (see scoped_project); everything else is
admin-only. Plain contributors are refused by the blueprint guard.
"""
import csv
import io
import json
import secrets
from functools import wraps
from urllib.parse import urlparse
from datetime import date

from flask import (Blueprint, Response, abort, current_app, flash, g, redirect,
                   render_template, request, send_file, url_for)

from . import auth, backup, db, services, stats
from .services import Invalid

bp = Blueprint("admin", __name__, url_prefix="/admin")


def is_admin():
    return bool(g.user) and g.user["role"] == "admin"


def led_ids():
    return services.led_project_ids(g.user) if g.user else []


def admin_only(view):
    """Decorator for routes a team leader must never reach, whatever the project."""
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not is_admin():
            abort(403, "This area is for administrators only.")
        return view(*args, **kwargs)
    return wrapped


@bp.before_request
def require_admin_or_leader():
    if not g.user:
        return redirect(url_for("auth.login"))
    if g.user["role"] != "admin" and g.user["role"] != "contributor":
        abort(403, "This area is for administrators only.")
    if not is_admin() and not led_ids():
        abort(403, "This area is for administrators and team leaders only.")


def scoped_project(project_id, writable=False):
    """A project the current user may use: any project for admins, led ones for leaders.

    Team leaders get a 404 for projects they do not lead (same answer as
    when the project does not exist), mirroring the member area.
    """
    project = services.project_or_404(project_id)
    if not is_admin() and project["id"] not in led_ids():
        abort(404)
    if writable and project["status"] == "archived":
        raise Invalid("This project is archived and read-only. Reopen it to make changes.")
    return project


def done(message, endpoint, **values):
    """Commit the change, tell the user, and redirect (so refresh does not resubmit)."""
    db.get_db().commit()
    flash(message, "success")
    return redirect(url_for(endpoint, **values))


def project_choices():
    return db.query("SELECT id, name, status FROM projects ORDER BY status = 'archived', name COLLATE NOCASE")


def people_choices():
    return db.query("SELECT id, full_name, email FROM contributors ORDER BY full_name COLLATE NOCASE")


def visible_project_choices():
    """Projects for pickers/filters: all for admins, only led ones for team leaders."""
    if is_admin():
        return project_choices()
    ids = led_ids()
    if not ids:
        return []
    marks = ", ".join("?" for _ in ids)
    return db.query(f"SELECT id, name, status FROM projects WHERE id IN ({marks}) "
                    "ORDER BY status = 'archived', name COLLATE NOCASE", ids)


def scoped_people_choices(project_ids=None):
    """Contributors of a scope (one project, or the leader's projects), for team leaders."""
    if is_admin() and project_ids is None:
        return people_choices()
    ids = list(project_ids) if project_ids is not None else led_ids()
    if not ids:
        return []
    marks = ", ".join("?" for _ in ids)
    return db.query(f"""SELECT DISTINCT pe.id, pe.full_name, pe.email FROM contributors pe
        JOIN project_members m ON m.contributor_id = pe.id
        WHERE m.project_id IN ({marks}) ORDER BY pe.full_name COLLATE NOCASE""", ids)


# ---------- dashboard ----------
@bp.route("/")
@admin_only
def dashboard():
    counts = db.one("""SELECT
        (SELECT COUNT(*) FROM projects) AS projects,
        (SELECT COUNT(*) FROM projects WHERE status='active') AS active,
        (SELECT COUNT(*) FROM projects WHERE status='completed') AS completed,
        (SELECT COUNT(*) FROM projects WHERE status='archived') AS archived,
        (SELECT COUNT(*) FROM users) AS users,
        (SELECT COUNT(*) FROM project_members WHERE membership_status='active') AS memberships,
        (SELECT COUNT(*) FROM contributions WHERE deleted_at IS NULL) AS entries,
        (SELECT COALESCE(SUM(effort_value),0) FROM contributions WHERE deleted_at IS NULL AND is_completed=1
            AND review_status IN ('not_required','approved') AND effort_unit='hours') AS hours_logged,
        (SELECT COUNT(*) FROM contributions WHERE deleted_at IS NULL AND review_status='pending') AS pending,
        (SELECT COUNT(*) FROM users WHERE account_status='pending') AS pending_users""")
    return render_template("dashboard.html", counts=counts, summary=stats.summary(request.args),
                           activity=stats.activity(), projects=project_choices(), people=people_choices(),
                           recent_reviews=stats.contributions({"review": "pending"}, limit=3),
                           overall=stats.overall_completion())


# ---------- projects ----------
def project_values(form):
    values = dict(name=services.text(form, "name", "Project name", True, 120),
                  description=services.text(form, "description", "Description", maximum=2000),
                  start_date=services.date_value(form, "start_date", "Start date"),
                  target_date=services.date_value(form, "target_date", "Target date"))
    if values["start_date"] and values["target_date"] and values["target_date"] < values["start_date"]:
        raise Invalid("The target date is before the start date.")
    return values


@bp.route("/projects")
@admin_only
def projects():
    clauses, params = ["1=1"], []
    status, search = request.args.get("status", ""), request.args.get("q", "").strip()
    if status in services.PROJECT_STATUSES:
        clauses.append("p.status = ?")
        params.append(status)
    if search:
        clauses.append("(p.name LIKE ? OR p.description LIKE ?)")
        params += [f"%{search}%"] * 2
    rows = db.query(f"""SELECT p.*, (SELECT COUNT(*) FROM project_members m WHERE m.project_id = p.id
            AND m.membership_status != 'removed') AS members
        FROM projects p WHERE {' AND '.join(clauses)} ORDER BY p.updated_at DESC, p.id DESC""", params)
    groups = [(s, [(p, stats.project_progress(p["id"])) for p in rows if p["status"] == s])
              for s in services.PROJECT_STATUSES]
    return render_template("projects.html", groups=[g_ for g_ in groups if g_[1]])


@bp.route("/projects/new", methods=["GET", "POST"])
@admin_only
def project_new():
    if request.method == "POST":
        values = project_values(request.form)
        status = services.choice(request.form, "status", ["planned", "active"], "status")
        project_id = db.insert("projects", **values, status=status, created_by=g.user["id"],
                               created_at=db.now(), updated_at=db.now())
        services.log("project_created", "project", project_id, f"Project created: {values['name']}", project_id)
        return done("Project created. Add its contributors next.", "admin.members", project_id=project_id)
    return render_template("project_form.html", project=None)


@bp.route("/projects/<int:project_id>/edit", methods=["GET", "POST"])
@admin_only
def project_edit(project_id):
    project = services.project_or_404(project_id, writable=request.method == "POST")
    if request.method == "POST":
        values = project_values(request.form)
        db.update("projects", project_id, **values, updated_at=db.now())
        services.log("project_edited", "project", project_id, f"Project edited: {values['name']}",
                     project_id, services.changes(project, values))
        return done("Project saved.", "admin.project", project_id=project_id)
    return render_template("project_form.html", project=project)


@bp.post("/projects/<int:project_id>/status")
@admin_only
def project_status(project_id):
    project = services.project_or_404(project_id)
    status = services.choice(request.form, "status", services.PROJECT_STATUSES, "status")
    reopening = project["status"] in ("completed", "archived") and status in ("planned", "active")
    if reopening and request.form.get("confirm") != "yes":
        raise Invalid("Reopening needs confirmation.")
    fields = dict(status=status, updated_at=db.now())
    if status == "completed":
        fields["completed_at"] = db.now()
    elif status == "archived":
        fields["archived_at"] = db.now()
    else:
        fields.update(completed_at=None, archived_at=None)
    db.update("projects", project_id, **fields)
    services.log("project_status", "project", project_id,
                 f"{project['name']}: {services.LABELS[project['status']]} → {services.LABELS[status]}",
                 project_id, {"status": [project["status"], status]})
    return done(f"Project is now {services.LABELS[status].lower()}.", "admin.project", project_id=project_id)


@bp.post("/projects/<int:project_id>/delete")
@admin_only
def project_delete(project_id):
    """Permanently delete a project (administrators only).

    The project, its tasks, membership links and contributions go with
    it; contributor records and login accounts are kept, and the activity
    log keeps a summary with the project link cleared. The typed project
    name is re-checked here so a stray or stale form cannot delete by
    accident. Works in any status, including archived.
    """
    project = services.project_or_404(project_id)
    typed = (request.form.get("confirm_name") or "").strip()
    if typed.casefold() != project["name"].strip().casefold():
        raise Invalid("Type the project's exact name to delete it.")
    connection = db.get_db()
    counts = dict(
        contributions=db.one("SELECT COUNT(*) AS n FROM contributions WHERE project_id = ?",
                             (project_id,))["n"],
        tasks=db.one("SELECT COUNT(*) AS n FROM tasks WHERE project_id = ?", (project_id,))["n"],
        members=db.one("SELECT COUNT(*) AS n FROM project_members WHERE project_id = ?",
                       (project_id,))["n"])
    connection.execute("DELETE FROM contributions WHERE project_id = ?", (project_id,))
    connection.execute("""DELETE FROM task_assignees WHERE task_id IN
        (SELECT id FROM tasks WHERE project_id = ?)""", (project_id,))
    connection.execute("DELETE FROM tasks WHERE project_id = ?", (project_id,))
    connection.execute("DELETE FROM project_members WHERE project_id = ?", (project_id,))
    connection.execute("UPDATE activity_logs SET project_id = NULL WHERE project_id = ?", (project_id,))
    services.log("project_deleted", "project", project_id,
                 f"Project deleted: {project['name']} (#{project_id}) — "
                 f"{counts['contributions']} contribution(s), {counts['tasks']} task(s), "
                 f"{counts['members']} member link(s) removed",
                 None, {"name": project["name"], **counts})
    connection.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    return done("Project deleted permanently. Contributor accounts and records were kept.",
                "admin.projects")


@bp.route("/projects/<int:project_id>")
def project(project_id):
    record = scoped_project(project_id)
    filters = {**request.args.to_dict(), "project": project_id}
    tasks = db.one("SELECT COUNT(*) AS total, COALESCE(SUM(status='done'),0) AS done FROM tasks "
                   "WHERE project_id = ? AND status != 'cancelled'", (project_id,))
    members = db.one("SELECT COUNT(*) AS n FROM project_members WHERE project_id = ? "
                     "AND membership_status != 'removed'", (project_id,))["n"]
    people = db.query("SELECT pe.id, pe.full_name FROM project_members m JOIN contributors pe "
                      "ON pe.id = m.contributor_id WHERE m.project_id = ? ORDER BY pe.full_name", (project_id,))
    return render_template("project.html", project=record, tab="overview",
                           progress=stats.project_progress(project_id), tasks=tasks, members=members,
                           summary=stats.summary(filters), people=people,
                           activity=stats.activity(project_id, 10))


# ---------- contributors (project members) ----------
@bp.route("/projects/<int:project_id>/members", methods=["GET", "POST"])
@admin_only
def members(project_id):
    project_record = services.project_or_404(project_id, writable=request.method == "POST")
    if request.method == "POST":
        add_member(project_id, request.form)
        return done("Contributor added.", "admin.members", project_id=project_id)
    # Removed contributors drop off the roster as soon as the list is
    # (re)loaded; ?show=removed brings them back so an admin can still
    # open their page and reinstate them.
    show_removed = request.args.get("show") == "removed"
    removed_count = db.one("""SELECT COUNT(*) AS n FROM project_members
        WHERE project_id = ? AND membership_status = 'removed'""", (project_id,))["n"]
    rows = db.query("""SELECT m.*, pe.full_name, pe.email, pe.username, pe.user_id, pe.id AS person_id,
          (SELECT COUNT(*) FROM contributions c WHERE c.member_id = m.id AND c.deleted_at IS NULL) AS entries
        FROM project_members m JOIN contributors pe ON pe.id = m.contributor_id
        WHERE m.project_id = ? AND (? OR m.membership_status != 'removed')
        ORDER BY m.membership_status, pe.full_name COLLATE NOCASE""",
                    (project_id, 1 if show_removed else 0))
    # Existing people and approved accounts that are not already on this project.
    people = db.query("""SELECT id, full_name, email FROM contributors WHERE id NOT IN
        (SELECT contributor_id FROM project_members WHERE project_id = ?) ORDER BY full_name""", (project_id,))
    accounts = db.query("""SELECT id, full_name, username FROM users WHERE role='contributor'
        AND account_status='active' AND id NOT IN
        (SELECT user_id FROM contributors WHERE user_id IS NOT NULL) ORDER BY full_name""")
    return render_template("members.html", project=project_record, tab="members", members=rows,
                           people=people, accounts=accounts,
                           show_removed=show_removed, removed_count=removed_count)


def add_member(project_id, form):
    access_level = form.get("access_level") or "member"
    if access_level not in services.ACCESS_LEVELS:
        raise Invalid("Choose a valid access level.")
    source = form.get("source", "")
    if source.startswith("person:"):
        person = db.one("SELECT * FROM contributors WHERE id = ?", (source[7:],))
        if not person:
            raise Invalid("That person was not found.")
        person_id = person["id"]
    elif source.startswith("user:"):
        user = db.one("SELECT * FROM users WHERE id = ? AND role='contributor' AND account_status='active'",
                      (source[5:],))
        if not user:
            raise Invalid("That account was not found.")
        person_id = person_for_user(user)
    else:
        person_id = new_person(form)
    if db.one("SELECT 1 FROM project_members WHERE project_id = ? AND contributor_id = ?",
              (project_id, person_id)):
        raise Invalid("That person is already on this project. Edit their membership instead.")
    if access_level == "team_leader":
        linked_id = db.one("SELECT user_id FROM contributors WHERE id = ?", (person_id,))["user_id"]
        if linked_id is None:
            raise Invalid("A team leader needs a login account. Register or link an account first, "
                          "then make them team leader.")
    member_id = db.insert("project_members", project_id=project_id, contributor_id=person_id,
                          access_level=access_level,
                          project_role=services.text(form, "project_role", "Role", maximum=100),
                          notes=services.text(form, "notes", "Notes", maximum=2000),
                          joined_at=services.date_value(form, "joined_at", "Date joined")
                          or date.today().isoformat())
    name = db.one("SELECT full_name FROM contributors WHERE id = ?", (person_id,))["full_name"]
    summary = (f"Team leader added: {name}" if access_level == "team_leader"
               else f"Contributor added: {name}")
    services.log("member_added", "membership", member_id, summary, project_id,
                 {"access_level": access_level} if access_level == "team_leader" else None)
    services.touch_project(project_id)


def new_person(form):
    name = services.text(form, "full_name", "Full name", True, 100)
    email = services.email_value(form)
    if email and db.one("SELECT 1 FROM contributors WHERE email = ? UNION SELECT 1 FROM users WHERE email = ?",
                        (email, email)):
        raise Invalid("Someone with that email already exists. Pick them from the existing list.")
    if db.one("SELECT 1 FROM contributors WHERE full_name = ? COLLATE NOCASE", (name,)) \
            and form.get("different_person") != "yes":
        raise Invalid("A person with this name exists. Pick them from the list, or tick "
                      "'This is a different person with the same name'.")
    return db.insert("contributors", full_name=name, email=email,
                     username=services.text(form, "username", "Username", maximum=40) or None,
                     created_at=db.now(), updated_at=db.now())


def person_for_user(user):
    person = db.one("SELECT id FROM contributors WHERE user_id = ?", (user["id"],))
    if person:
        return person["id"]
    if user["email"] and db.one("SELECT 1 FROM contributors WHERE email = ?", (user["email"],)):
        raise Invalid("A contributor already has this account's email. Link them in Users first.")
    return db.insert("contributors", full_name=user["full_name"], email=user["email"],
                     username=user["username"], user_id=user["id"],
                     created_at=db.now(), updated_at=db.now())


@bp.route("/projects/<int:project_id>/members/<int:member_id>", methods=["GET", "POST"])
@admin_only
def member_detail(project_id, member_id):
    project_record = services.project_or_404(project_id, writable=request.method == "POST")
    membership = services.row_in_project("project_members", member_id, project_id)
    person = db.one("SELECT * FROM contributors WHERE id = ?", (membership["contributor_id"],))
    if request.method == "POST":
        if request.form.get("action") == "invite":
            if person["user_id"]:
                raise Invalid("This person already has an account.")
            db.update("contributors", person["id"], invite_code=secrets.token_urlsafe(12), updated_at=db.now())
            services.log("invite_created", "contributor", person["id"],
                         f"Invitation code created for {person['full_name']}", project_id)
            return done("Invitation code created.", "admin.member_detail",
                        project_id=project_id, member_id=member_id)
        name = services.text(request.form, "full_name", "Display name", True, 100)
        access_level = request.form.get("access_level") or membership["access_level"]
        if access_level not in services.ACCESS_LEVELS:
            raise Invalid("Choose a valid access level.")
        if access_level == "team_leader" and not person["user_id"]:
            raise Invalid("A team leader needs a login account. This contributor has none yet.")
        values = dict(project_role=services.text(request.form, "project_role", "Role", maximum=100),
                      responsibilities=services.text(request.form, "responsibilities", "Responsibilities", maximum=2000),
                      notes=services.text(request.form, "notes", "Notes", maximum=2000),
                      access_level=access_level,
                      membership_status=services.choice(request.form, "membership_status",
                                                        services.MEMBER_STATUSES, "membership status"))
        db.update("project_members", member_id, **values)
        db.update("contributors", person["id"], full_name=name, updated_at=db.now())
        services.log("member_edited", "membership", member_id, f"Membership updated: {name}", project_id,
                     services.changes({**dict(membership), "full_name": person["full_name"]},
                                      {**values, "full_name": name}))
        services.touch_project(project_id)
        return done("Contributor saved.", "admin.member_detail", project_id=project_id, member_id=member_id)
    return render_template("member_detail.html", project=project_record, tab="members",
                           membership=membership, person=person,
                           history=stats.contributions({"member": member_id}))


@bp.post("/projects/<int:project_id>/members/<int:member_id>/remove")
@admin_only
def member_remove(project_id, member_id):
    """Remove a contributor from this project (admins only, like the whole blueprint).

    They leave the roster and lose member access to the project; their
    recorded contributions and task history stay untouched, and an admin
    can reinstate them by setting Membership back to Active on their page.
    """
    services.project_or_404(project_id, writable=True)
    membership = services.row_in_project("project_members", member_id, project_id)
    if membership["membership_status"] == "removed":
        raise Invalid("This contributor has already been removed from this project.")
    person = db.one("SELECT full_name FROM contributors WHERE id = ?", (membership["contributor_id"],))
    db.update("project_members", member_id, membership_status="removed")
    services.log("member_removed", "membership", member_id,
                 f"Contributor removed: {person['full_name']}", project_id)
    services.touch_project(project_id)
    return done("Contributor removed from this project. Their history stays.",
                "admin.members", project_id=project_id)


# ---------- tasks ----------
def task_form_values(project_id):
    values = dict(title=services.text(request.form, "title", "Task title", True),
                  description=services.text(request.form, "description", "Description", maximum=5000),
                  status=services.choice(request.form, "status", services.TASK_STATUSES, "task status"),
                  due_date=services.date_value(request.form, "due_date", "Due date"),
                  visible_to_members=1 if request.form.get("visible_to_members") else 0)
    assignees = request.form.getlist("assignees")
    for member_id in assignees:
        services.row_in_project("project_members", member_id, project_id)
    return values, set(assignees)


def save_assignees(task_id, assignees):
    db.get_db().execute("DELETE FROM task_assignees WHERE task_id = ?", (task_id,))
    for member_id in assignees:
        db.insert("task_assignees", task_id=task_id, member_id=member_id)


def assignable(project_id, keep=()):
    """Current roster, plus anyone already on the record being edited (even if since removed)."""
    keep = {str(member_id) for member_id in keep}
    rows = db.query("SELECT m.id, m.membership_status, pe.full_name FROM project_members m "
                    "JOIN contributors pe ON pe.id = m.contributor_id WHERE m.project_id = ? "
                    "ORDER BY pe.full_name", (project_id,))
    return [r for r in rows if r["membership_status"] != "removed" or str(r["id"]) in keep]


@bp.route("/projects/<int:project_id>/tasks", methods=["GET", "POST"])
def tasks(project_id):
    project_record = scoped_project(project_id, writable=request.method == "POST")
    if request.method == "POST":
        values, assignees = task_form_values(project_id)
        task_id = db.insert("tasks", project_id=project_id, **values, created_by=g.user["id"],
                            created_at=db.now(), updated_at=db.now(),
                            completed_at=db.now() if values["status"] == "done" else None)
        save_assignees(task_id, assignees)
        services.log("task_created", "task", task_id, f"Task created: {values['title']}", project_id)
        services.touch_project(project_id)
        return done("Task added.", "admin.tasks", project_id=project_id)
    # Removed (cancelled) tasks drop off the list on refresh;
    # ?show=cancelled brings them back so an admin can reinstate one.
    show_cancelled = request.args.get("show") == "cancelled"
    cancelled_count = db.one("""SELECT COUNT(*) AS n FROM tasks
        WHERE project_id = ? AND status = 'cancelled'""", (project_id,))["n"]
    rows = db.query("""SELECT t.*, (SELECT GROUP_CONCAT(pe.full_name, ', ') FROM task_assignees a
          JOIN project_members m ON m.id = a.member_id JOIN contributors pe ON pe.id = m.contributor_id
          WHERE a.task_id = t.id) AS assignees
        FROM tasks t WHERE t.project_id = ? AND (? OR t.status != 'cancelled')
        ORDER BY t.status IN ('done','cancelled'), t.due_date, t.id""",
                    (project_id, 1 if show_cancelled else 0))
    return render_template("tasks.html", project=project_record, tab="tasks", tasks=rows,
                           members=assignable(project_id),
                           show_cancelled=show_cancelled, cancelled_count=cancelled_count)


def set_task_status(task, status):
    completed_at = (task["completed_at"] or db.now()) if status == "done" else None
    db.update("tasks", task["id"], status=status, completed_at=completed_at, updated_at=db.now())
    services.log("task_completed" if status == "done" else "task_status", "task", task["id"],
                 f"Task {services.LABELS[status].lower()}: {task['title']}", task["project_id"],
                 {"status": [task["status"], status]})
    services.touch_project(task["project_id"])


@bp.route("/projects/<int:project_id>/tasks/<int:task_id>", methods=["GET", "POST"])
def task_edit(project_id, task_id):
    project_record = scoped_project(project_id, writable=request.method == "POST")
    task = services.row_in_project("tasks", task_id, project_id)
    current = {str(r["member_id"]) for r in
               db.query("SELECT member_id FROM task_assignees WHERE task_id = ?", (task_id,))}
    if request.method == "POST":
        values, assignees = task_form_values(project_id)
        set_task_status(task, values["status"])
        fields = {k: v for k, v in values.items() if k != "status"}
        db.update("tasks", task_id, **fields)
        save_assignees(task_id, assignees)
        services.log("task_edited", "task", task_id, f"Task edited: {values['title']}", project_id,
                     services.changes(task, values))
        return done("Task saved.", "admin.tasks", project_id=project_id)
    return render_template("task_edit.html", project=project_record, tab="tasks", task=task,
                           current=current, members=assignable(project_id, current))


@bp.post("/projects/<int:project_id>/tasks/<int:task_id>/remove")
@admin_only
def task_remove(project_id, task_id):
    """Remove a task (admins only): works whether it is done or still open.

    The task is cancelled, so it leaves the admin and member lists and
    stops counting toward progress. Contributions already linked to it
    and its assignees stay untouched, and an admin can reinstate it by
    setting its status back on the edit page.
    """
    services.project_or_404(project_id, writable=True)
    task = services.row_in_project("tasks", task_id, project_id)
    if task["status"] == "cancelled":
        raise Invalid("This task has already been removed.")
    db.update("tasks", task_id, status="cancelled", completed_at=None, updated_at=db.now())
    services.log("task_removed", "task", task_id, f"Task removed: {task['title']}", project_id,
                 {"status": [task["status"], "cancelled"]})
    services.touch_project(project_id)
    return done("Task removed. Contributions linked to it stay in the history.",
                "admin.tasks", project_id=project_id)


@bp.post("/projects/<int:project_id>/tasks/<int:task_id>/toggle")
def task_toggle(project_id, task_id):
    scoped_project(project_id, writable=True)
    task = services.row_in_project("tasks", task_id, project_id)
    if task["status"] == "cancelled":
        raise Invalid("This task has been removed. Reopen it on its edit page first.")
    set_task_status(task, "done" if request.form.get("completed") == "1" else "todo")
    db.get_db().commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return {"ok": True}
    return redirect(url_for("admin.tasks", project_id=project_id))


# ---------- contributions ----------
@bp.route("/contributions")
def contributions():
    """Contribution Manager across all projects (led projects only for team leaders)."""
    if is_admin():
        return render_template("contributions.html", project=None, entries=stats.contributions(request.args),
                               projects=project_choices(), people=people_choices())
    ids = led_ids()
    filters = {**request.args.to_dict(), "projects": ids}
    # A team leader cannot widen the scope with a project filter: drop it.
    filters.pop("project", None)
    return render_template("contributions.html", project=None, entries=stats.contributions(filters),
                           projects=visible_project_choices(), people=scoped_people_choices(ids))


@bp.route("/projects/<int:project_id>/contributions")
def project_contributions(project_id):
    record = scoped_project(project_id)
    filters = {**request.args.to_dict(), "project": project_id}
    people = people_choices() if is_admin() else scoped_people_choices([project_id])
    return render_template("contributions.html", project=record, tab="contributions",
                           entries=stats.contributions(filters), people=people, projects=[])


@bp.route("/projects/<int:project_id>/contributions/new", methods=["GET", "POST"])
def contribution_new(project_id):
    project_record = scoped_project(project_id, writable=True)
    if request.method == "POST":
        member = services.row_in_project("project_members", request.form.get("member_id"), project_id)
        if member["membership_status"] == "removed":
            raise Invalid("That person was removed from the project.")
        values = services.contribution_values(request.form, project_id)
        status = services.choice(request.form, "status", services.STATUSES, "status")
        if request.form.get("is_completed"):
            status = "completed"
        entry_id = db.insert("contributions", project_id=project_id, member_id=member["id"], **values,
                             **services.status_fields(status), recorded_by_user_id=g.user["id"],
                             source="admin_manual", review_status="not_required",
                             created_at=db.now(), updated_at=db.now())
        services.log("contribution_recorded", "contribution", entry_id,
                     f"Contribution recorded: {values['title']}", project_id)
        services.touch_project(project_id)
        return done("Contribution saved.", "admin.project_contributions", project_id=project_id)
    return contribution_form(project_record, None)


def contribution_form(project_record, entry, history=()):
    project_id = project_record["id"]
    return render_template(
        "contribution_form.html", project=project_record, tab="contributions", entry=entry, selected_task=None,
        members=assignable(project_id, [entry["member_id"]] if entry else []), history=history, today=date.today().isoformat(),
        # Removed tasks are not offered for new links, but an entry already
        # linked to one keeps showing it (so editing does not silently unlink).
        task_list=db.query("""SELECT id, title FROM tasks WHERE project_id = ?
            AND (status != 'cancelled' OR id = ?) ORDER BY title""",
                           (project_id, entry["task_id"] if entry and entry["task_id"] else -1)))


@bp.route("/projects/<int:project_id>/contributions/<int:entry_id>", methods=["GET", "POST"])
def contribution_edit(project_id, entry_id):
    project_record = scoped_project(project_id, writable=request.method == "POST")
    entry = services.row_in_project("contributions", entry_id, project_id)
    if entry["deleted_at"]:
        abort(404)
    if request.method == "POST":
        member = services.row_in_project("project_members", request.form.get("member_id"), project_id)
        values = services.contribution_values(request.form, project_id)
        status = services.choice(request.form, "status", services.STATUSES, "status")
        if request.form.get("is_completed"):
            status = "completed"
        elif status == "completed" and entry["is_completed"]:
            status = "in_progress"      # the box was unticked
        if status == "completed" and entry["review_status"] in ("pending", "rejected"):
            raise Invalid("Approve the submission before marking it completed.")
        fields = dict(values, member_id=member["id"], **services.status_fields(status))
        db.update("contributions", entry_id, **fields, updated_at=db.now())
        services.log("contribution_edited", "contribution", entry_id,
                     f"Contribution edited: {values['title']}", project_id, services.changes(entry, fields))
        services.touch_project(project_id)
        return done("Changes saved. The old values are kept in the audit history.",
                    "admin.project_contributions", project_id=project_id)
    history = [(row, json.loads(row["details"] or "{}")) for row in db.query(
        "SELECT l.*, u.full_name AS actor FROM activity_logs l LEFT JOIN users u ON u.id = l.actor_user_id "
        "WHERE entity_type='contribution' AND entity_id = ? ORDER BY l.id DESC", (entry_id,))]
    return contribution_form(project_record, entry, history)


@bp.post("/projects/<int:project_id>/contributions/<int:entry_id>/toggle")
def contribution_toggle(project_id, entry_id):
    scoped_project(project_id, writable=True)
    entry = services.row_in_project("contributions", entry_id, project_id)
    if entry["deleted_at"]:
        abort(404)
    services.set_completed(entry, request.form.get("completed") == "1")
    db.get_db().commit()
    status = db.one("SELECT status FROM contributions WHERE id = ?", (entry_id,))["status"]
    if request.headers.get("X-Requested-With") == "fetch":
        return {"ok": True, "status": status, "label": services.LABELS[status]}
    return redirect(url_for("admin.project_contributions", project_id=project_id))


@bp.post("/projects/<int:project_id>/contributions/<int:entry_id>/delete")
@admin_only
def contribution_delete(project_id, entry_id):
    services.project_or_404(project_id, writable=True)
    entry = services.row_in_project("contributions", entry_id, project_id)
    db.update("contributions", entry_id, deleted_at=db.now(), updated_at=db.now())
    services.log("contribution_deleted", "contribution", entry_id, f"Contribution deleted: {entry['title']}",
                 project_id, {k: entry[k] for k in ("title", "description", "status", "performed_at")})
    services.touch_project(project_id)
    return done("Entry deleted. A record remains in the activity log.",
                "admin.project_contributions", project_id=project_id)


@bp.route("/pending")
def pending():
    if is_admin():
        return render_template("pending.html", entries=stats.contributions({"review": "pending"}),
                               summary=stats.summary({}))
    ids = led_ids()   # team leaders see only their own projects' queues (and leaderboard)
    return render_template("pending.html",
                           entries=stats.contributions({"review": "pending", "projects": ids}),
                           summary=stats.summary({"projects": ids}))


@bp.post("/pending/<int:entry_id>")
def review(entry_id):
    entry = db.one("SELECT * FROM contributions WHERE id = ? AND deleted_at IS NULL "
                   "AND review_status = 'pending'", (entry_id,))
    if not entry:
        abort(404)
    if not is_admin() and entry["project_id"] not in led_ids():
        abort(404)   # a team leader reviews only submissions in projects they lead
    services.project_or_404(entry["project_id"], writable=True)
    decision = services.choice(request.form, "decision", ["approve", "approve_complete", "revise", "reject"],
                               "decision")
    review_status, status = {"approve": ("approved", "in_progress"),
                             "approve_complete": ("approved", "completed"),
                             "revise": ("pending", "needs_revision"),
                             "reject": ("rejected", "needs_revision")}[decision]
    fields = dict(review_status=review_status, **services.status_fields(status))
    if "effort_value" in request.form:   # admin set the deserved effort while reviewing
        raw = (request.form.get("effort_value") or "").strip()
        fields["effort_value"] = services.number(raw, "Effort") if raw else None
        fields["effort_unit"] = (services.choice(request.form, "effort_unit", services.EFFORT_UNITS,
                                                 "effort unit") if raw else None)
    db.update("contributions", entry_id, **fields, updated_at=db.now())
    services.log("submission_reviewed", "contribution", entry_id,
                 f"Submission {decision.replace('_', ' and ')}: {entry['title']}", entry["project_id"],
                 services.changes(entry, fields))
    services.touch_project(entry["project_id"])
    db.get_db().commit()
    flash("Review saved.", "success")
    referrer = urlparse(request.referrer or "")
    if referrer.netloc == request.host:      # came from the bell/contributions: stay there
        return redirect(request.referrer)
    return redirect(url_for("admin.pending"))


# ---------- users ----------
@bp.route("/users")
@admin_only
def users():
    """Everyone in one list: registered accounts and contributors without an account.

    The ?kind= dropdown picks a slice (all / registered / no-account / admins /
    team-leaders); ?q= searches name, username, and email within that slice.
    Team leaders are registered contributors who lead at least one project, so
    they appear under both "registered" and "team-leaders".
    """
    kind = request.args.get("kind", "all")
    if kind not in ("all", "registered", "no-account", "admins", "team-leaders"):
        kind = "all"
    q = request.args.get("q", "").strip().lower()

    def matches(row):
        return not q or q in " ".join(str(row[k] or "") for k in ("full_name", "username", "email")).lower()

    accounts = db.query("""SELECT u.*, c.full_name AS linked_name,
          (SELECT COUNT(*) FROM project_members m WHERE m.contributor_id = c.id
             AND m.membership_status = 'active') AS projects,
          (SELECT COUNT(*) FROM contributions co JOIN project_members m2 ON co.member_id = m2.id
             WHERE m2.contributor_id = c.id AND co.deleted_at IS NULL) AS contributions,
          (SELECT GROUP_CONCAT(p.name, ', ') FROM project_members lm JOIN projects p ON p.id = lm.project_id
             WHERE lm.contributor_id = c.id AND lm.access_level = 'team_leader'
               AND lm.membership_status = 'active') AS led_projects,
          (SELECT GROUP_CONCAT(lm.project_id, ',') FROM project_members lm
             WHERE lm.contributor_id = c.id AND lm.access_level = 'team_leader'
               AND lm.membership_status = 'active') AS led_project_ids
        FROM users u LEFT JOIN contributors c ON c.user_id = u.id""")
    manual = db.query("""SELECT c.*,
          (SELECT COUNT(*) FROM project_members m WHERE m.contributor_id = c.id) AS memberships,
          (SELECT COUNT(*) FROM project_members m WHERE m.contributor_id = c.id
             AND m.membership_status = 'active') AS projects,
          (SELECT COUNT(*) FROM contributions co JOIN project_members m2 ON co.member_id = m2.id
             WHERE m2.contributor_id = c.id AND co.deleted_at IS NULL) AS contributions
        FROM contributors c WHERE c.user_id IS NULL""")

    people, counts = [], {"all": 0, "registered": 0, "no-account": 0, "admins": 0, "team-leaders": 0}
    for row in accounts:
        if not matches(row):
            continue
        categories = ["admins"] if row["role"] == "admin" else ["registered"]
        if row["role"] != "admin" and row["led_projects"]:
            categories.append("team-leaders")
            counts["team-leaders"] += 1
        counts["all"] += 1
        counts[categories[0]] += 1
        if kind == "all" or kind in categories:
            people.append({**dict(row), "kind": categories[0]})
    for row in manual:
        if not matches(row):
            continue
        counts["all"] += 1
        counts["no-account"] += 1
        if kind in ("all", "no-account"):
            people.append({**dict(row), "kind": "no-account", "linked_name": None,
                           "account_status": None, "last_login_at": None,
                           "led_projects": None, "led_project_ids": None})
    people.sort(key=lambda p: (p.get("account_status") != "pending", (p["full_name"] or "").lower()))
    unlinked = db.query("SELECT id, full_name, email FROM contributors WHERE user_id IS NULL ORDER BY full_name")
    return render_template("users.html", people=people, counts=counts, kind=kind, q=q,
                           unlinked=unlinked, projects=project_choices())


@bp.post("/users/create")
@admin_only
def user_create():
    """Create a registered contributor account from the admin panel (e.g. a test dummy).

    The account is active immediately and managed like any other registered user:
    assign it to projects, record contributions for it, or delete/deactivate it later.
    """
    user_id = auth.create_user(request.form, "contributor", "active")
    created = db.one("SELECT full_name, username FROM users WHERE id = ?", (user_id,))
    services.log("user_created", "user", user_id,
                 f"{created['full_name']} ({created['username']}): created by administrator")
    return done("User created. They can now sign in.", "admin.users", kind="registered")


@bp.post("/contributors/<int:contributor_id>/delete")
@admin_only
def contributor_delete(contributor_id):
    """Delete a contributor with no account — only when they have no live contributions.

    Their project memberships and task assignments go with them, but anyone with
    recorded contributions must be linked to an account or removed from their
    projects instead, so contribution history is never cascade-deleted.
    Entries already deleted (soft-deleted) are invisible everywhere and their
    deletion is already in the activity log, so they are purged here rather
    than blocking the delete forever.
    """
    person = db.one("SELECT * FROM contributors WHERE id = ?", (contributor_id,))
    if not person:
        abort(404)
    if person["user_id"] is not None:
        raise Invalid("This contributor has a registered account. Deactivate the account instead.")
    contributions = db.one("""SELECT COUNT(*) AS n FROM contributions co
        JOIN project_members m ON co.member_id = m.id
        WHERE m.contributor_id = ? AND co.deleted_at IS NULL""", (contributor_id,))["n"]
    if contributions:
        raise Invalid(f"Cannot delete {person['full_name']}: they have {contributions} contribution(s). "
                      "Link them to an account, or remove them from their projects instead — history is kept.")
    services.log("contributor_deleted", "contributor", contributor_id,
                 f"Deleted contributor without an account: {person['full_name']} (#{contributor_id})")
    connection = db.get_db()
    connection.execute("""DELETE FROM contributions WHERE deleted_at IS NOT NULL AND member_id IN
        (SELECT id FROM project_members WHERE contributor_id = ?)""", (contributor_id,))
    connection.execute("""DELETE FROM task_assignees WHERE member_id IN
        (SELECT id FROM project_members WHERE contributor_id = ?)""", (contributor_id,))
    connection.execute("DELETE FROM project_members WHERE contributor_id = ?", (contributor_id,))
    connection.execute("DELETE FROM contributors WHERE id = ? AND user_id IS NULL", (contributor_id,))
    return done("Contributor deleted.", "admin.users", kind="no-account")


@bp.route("/users/<int:user_id>")
@admin_only
def user_profile(user_id):
    """One registered account: details, memberships, credential/status actions."""
    user = db.one("""SELECT u.*, c.id AS contributor_id, c.full_name AS linked_name
        FROM users u LEFT JOIN contributors c ON c.user_id = u.id WHERE u.id = ?""", (user_id,))
    if not user:
        abort(404)
    memberships = db.query("""SELECT p.id AS project_id, p.name, p.status AS project_status,
            m.project_role, m.membership_status, m.access_level, m.joined_at
        FROM project_members m JOIN contributors c ON c.id = m.contributor_id
        JOIN projects p ON p.id = m.project_id WHERE c.user_id = ? ORDER BY p.name COLLATE NOCASE""",
        (user_id,))
    led_ids_for_user = [m["project_id"] for m in memberships
                        if m["access_level"] == "team_leader" and m["membership_status"] == "active"]
    contributions = db.one("""SELECT COUNT(*) AS n FROM contributions co
        JOIN project_members m ON co.member_id = m.id
        WHERE m.contributor_id = ? AND co.deleted_at IS NULL""", (user["contributor_id"],))["n"] if user["contributor_id"] else 0
    active_admins = db.one("SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND account_status = 'active'")["n"]
    return render_template("user_profile.html", user=user, memberships=memberships,
                           contributions_count=contributions, is_self=user_id == g.user["id"],
                           projects=project_choices(), led_ids=led_ids_for_user,
                           can_deactivate=(user["account_status"] == "active" and user_id != g.user["id"]
                                           and not (user["role"] == "admin" and active_admins <= 1)))


def apply_role_change(user, new_role, project_ids):
    """Administrator / team leader of the ticked projects / plain member.

    Team-leader and member grants are per project: ticked projects get a
    membership at the chosen access level (created or reactivated as
    needed), every other leadership is withdrawn. The global role becomes
    'admin' only for administrators; leaders and members are both plain
    'contributor' accounts whose difference is their project memberships.
    """
    if new_role == "admin":
        if user["account_status"] != "active":
            raise Invalid("Approve the account first, then it can become an administrator.")
        db.update("users", user["id"], role="admin", updated_at=db.now())
        return "Administrator", {"projects": []}
    if user["role"] == "admin":
        active_admins = db.one(
            "SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND account_status = 'active'")["n"]
        if active_admins <= 1:
            raise Invalid("Cannot demote the last active administrator.")
    if new_role == "team_leader":
        if not project_ids:
            raise Invalid("Choose at least one project for this team leader to lead.")
        if user["account_status"] != "active":
            raise Invalid("Approve the account first, then it can lead a project.")
    checked = []
    for project_id in project_ids:
        project = services.project_or_404(project_id, writable=True)
        checked.append(project)
    linked = db.one("SELECT * FROM contributors WHERE user_id = ?", (user["id"],))
    person_id = None
    if new_role in ("team_leader", "member") and (checked or linked):
        # A demoted administrator may never have had a contributor record.
        person_id = linked["id"] if linked else person_for_user(user)
    if person_id is not None:
        db.get_db().execute(
            "UPDATE project_members SET access_level = 'member' WHERE contributor_id = ? "
            "AND access_level = 'team_leader'", (person_id,))
        for project in checked:
            membership = db.one("SELECT * FROM project_members WHERE project_id = ? AND contributor_id = ?",
                                (project["id"], person_id))
            if membership:
                db.update("project_members", membership["id"], access_level=new_role,
                          membership_status="active")
            else:
                db.insert("project_members", project_id=project["id"], contributor_id=person_id,
                          access_level=new_role, joined_at=date.today().isoformat())
    db.update("users", user["id"], role="contributor", updated_at=db.now())
    label = "Team Leader" if new_role == "team_leader" else "Member"
    return label, {"projects": [p["name"] for p in checked]}


@bp.post("/users/<int:user_id>")
@admin_only
def user_action(user_id):
    user = db.one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not user:
        abort(404)
    action = services.choice(request.form, "action",
                             ["approve", "reject", "deactivate", "link", "assign", "reset", "promote",
                              "edit", "delete", "set_role"], "action")
    if user_id == g.user["id"] and action in ("edit", "reset", "deactivate", "delete", "set_role"):
        raise Invalid("Use your Profile page to change your own account.")
    if user["role"] == "admin" and action not in ("edit", "reset", "deactivate", "approve", "delete", "set_role"):
        raise Invalid("Administrator accounts are managed from Profile or manage.py.")
    if action == "edit":
        values = auth.account_values(request.form, ignore_user_id=user_id)
        changes = services.changes(user, values)
        db.update("users", user_id, **values, updated_at=db.now())
        services.log("user_edited", "user", user_id,
                     f"{user['full_name']}: edited {', '.join(changes) or 'no changes'}", details=changes)
        return done("Login details saved.", "admin.user_profile", user_id=user_id)
    if action == "delete":
        active_admins = db.one("SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND account_status = 'active'")["n"]
        if user["role"] == "admin" and active_admins <= 1:
            raise Invalid("Cannot delete the last active administrator.")
        linked = db.one("SELECT * FROM contributors WHERE user_id = ?", (user_id,))
        kept_history = False
        if linked:
            # Only live contributions are history worth keeping; soft-deleted
            # rows are purged below together with the memberships.
            kept_history = db.one("""SELECT COUNT(*) AS n FROM contributions co
                JOIN project_members m ON co.member_id = m.id
                WHERE m.contributor_id = ? AND co.deleted_at IS NULL""", (linked["id"],))["n"] > 0
        services.log("user_deleted", "user", user_id,
                     f"Deleted account: {user['full_name']} ({user['username']}, #{user_id})")
        connection = db.get_db()
        for table, column in (("projects", "created_by"), ("tasks", "created_by"),
                              ("contributions", "recorded_by_user_id")):
            connection.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (g.user["id"], user_id))
        connection.execute("UPDATE activity_logs SET actor_user_id = NULL WHERE actor_user_id = ?", (user_id,))
        if linked and kept_history:
            db.update("contributors", linked["id"], user_id=None, invite_code=None, updated_at=db.now())
        elif linked:
            connection.execute("""DELETE FROM contributions WHERE deleted_at IS NOT NULL AND member_id IN
                (SELECT id FROM project_members WHERE contributor_id = ?)""", (linked["id"],))
            connection.execute("""DELETE FROM task_assignees WHERE member_id IN
                (SELECT id FROM project_members WHERE contributor_id = ?)""", (linked["id"],))
            connection.execute("DELETE FROM project_members WHERE contributor_id = ?", (linked["id"],))
            connection.execute("DELETE FROM contributors WHERE id = ?", (linked["id"],))
        connection.execute("DELETE FROM users WHERE id = ?", (user_id,))
        outcome = ("Account deleted. Their contributor history was kept." if kept_history
                   else "Account deleted.")
        return done(outcome, "admin.users", kind="registered")
    if action == "set_role":
        new_role = services.choice(request.form, "new_role", ["admin", "team_leader", "member"], "role")
        raw_ids = []
        for raw in request.form.getlist("project_ids"):
            try:
                raw_ids.append(int(raw))
            except (TypeError, ValueError):
                raise Invalid("Choose valid projects.")
        label, details = apply_role_change(user, new_role, raw_ids)
        services.log("user_role_changed", "user", user_id,
                     f"{user['full_name']}: role changed to {label}"
                     + (f" ({', '.join(details['projects'])})" if details["projects"] else ""),
                     details={"role": [user["role"], new_role], **details})
        return done("Role updated.", "admin.user_profile", user_id=user_id)
    if action == "promote":
        if user["account_status"] != "active":
            raise Invalid("Approve the account first, then it can become an administrator.")
        db.update("users", user_id, role="admin", updated_at=db.now())
    elif action in ("approve", "reject", "deactivate"):
        if action == "deactivate" and user["role"] == "admin":
            active_admins = db.one("SELECT COUNT(*) AS n FROM users WHERE role = 'admin' AND account_status = 'active'")["n"]
            if active_admins <= 1:
                raise Invalid("Cannot deactivate the last active administrator.")
        status = {"approve": "active", "reject": "rejected", "deactivate": "deactivated"}[action]
        db.update("users", user_id, account_status=status, updated_at=db.now())
    elif action == "link":
        person = db.one("SELECT * FROM contributors WHERE id = ? AND user_id IS NULL",
                        (request.form.get("contributor_id"),))
        if not person:
            raise Invalid("Choose a contributor without an account.")
        if db.one("SELECT 1 FROM contributors WHERE user_id = ?", (user_id,)):
            raise Invalid("This account is already linked to a contributor.")
        db.update("contributors", person["id"], user_id=user_id, invite_code=None, updated_at=db.now())
    elif action == "assign":
        if user["account_status"] != "active":
            raise Invalid("Approve the account first.")
        project_id = request.form.get("project_id", type=int)
        services.project_or_404(project_id, writable=True)
        add_member(project_id, {"source": f"user:{user_id}"})
    else:
        auth.set_password(user, request.form.get("password", ""))
    services.log(f"user_{action}", "user", user_id, f"{user['full_name']}: {action}")
    if action == "reset":
        return done("User updated.", "admin.user_profile", user_id=user_id)
    return done("User updated.", "admin.users", **({"kind": "admins"} if action == "promote" else {}))


# ---------- activity, settings, reports, backup ----------
@bp.route("/activity")
@admin_only
def activity():
    return render_template("activity.html", activity=stats.activity(request.args.get("project", type=int), 300),
                           projects=project_choices(),
                           total=db.one("SELECT COUNT(*) AS n FROM activity_logs")["n"])


@bp.post("/activity/clear")
@admin_only
def activity_clear():
    total = db.one("SELECT COUNT(*) AS n FROM activity_logs")["n"]
    db.get_db().execute("DELETE FROM activity_logs")
    services.log("activity_cleared", "activity", None, f"Activity log cleared ({total} entries deleted)")
    return done("Activity log cleared.", "admin.activity")


@bp.route("/settings", methods=["GET", "POST"])
@admin_only
def settings():
    if request.method == "POST":
        for key in ("require_approval", "allow_submissions"):
            db.set_setting(key, "1" if request.form.get(key) else "0")
        db.set_setting("password_min_length",
                       services.choice(request.form, "password_min_length", ["7", "8", "9"], "password length"))
        for key in stats.WEIGHTS:
            db.set_setting(key, services.number(request.form.get(key), "Score weight", 1000))
        services.log("settings_changed", "settings", None, "Settings changed")
        return done("Settings saved.", "admin.settings")
    return render_template("settings.html", weights=stats.weights(),
                           require_approval=db.get_setting("require_approval", "1") == "1",
                           allow_submissions=db.get_setting("allow_submissions", "1") == "1",
                           password_min_length=auth.password_min_length(),
                           database=current_app.config["DATABASE"])


@bp.post("/backup")
@admin_only
def download_backup():
    services.log("backup", "database", None, "Database backup downloaded")
    db.get_db().commit()
    path = backup.create_backup(current_app.config["DATABASE"], current_app.config["DATA_DIR"] / "backups")
    return send_file(path, as_attachment=True, download_name=path.name)


@bp.route("/reports")
@admin_only
def reports():
    return render_template("reports.html", projects=project_choices())


def safe_cell(value):
    """Stop spreadsheet programs from running a cell as a formula."""
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + value
    return "" if value is None else value


def csv_response(filename, header, rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    writer.writerows([safe_cell(v) for v in row] for row in rows)
    return Response("﻿" + buffer.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


@bp.route("/projects/<int:project_id>/export/<kind>.csv")
@admin_only
def export(project_id, kind):
    record = services.project_or_404(project_id)
    stamp = date.today().isoformat()
    if kind == "contributors":
        columns = ["membership_id", "contributor_id", "full_name", "email", "project_role",
                   "membership_status", "joined_at", "notes"]
        rows = db.query("""SELECT m.id AS membership_id, pe.id AS contributor_id, pe.full_name, pe.email,
            m.project_role, m.membership_status, m.joined_at, m.notes FROM project_members m
            JOIN contributors pe ON pe.id = m.contributor_id WHERE m.project_id = ? ORDER BY m.id""",
                        (project_id,))
        data = [[r[c] for c in columns] for r in rows]
    elif kind == "contributions":
        columns = ["id", "project_id", "member_id", "person_id", "contributor_name", "title", "description",
                   "category", "status", "is_completed", "effort_value", "effort_unit", "performed_at",
                   "task_id", "task_title", "evidence", "source", "review_status", "recorded_by",
                   "created_at", "updated_at"]
        data = [[r[c] for c in columns] for r in stats.contributions({"project": project_id})]
    elif kind == "summary":
        progress, result = stats.project_progress(project_id), stats.summary({"project": project_id})
        columns = ["project_id", "project", "status", "progress_percent", "exported_on", "contributor_id",
                   "contributor", "entries", "completed", "hours", "points", "tasks_done", "score"]
        base = [project_id, record["name"], record["status"], progress["percent"], stamp]
        data = [base + [p[k] for k in ("id", "name", "entries", "completed", "hours", "points",
                                       "tasks_done", "score")] for p in result["leaderboard"]] or [base]
    else:
        abort(404)
    return csv_response(f"project-{project_id}-{kind}-{stamp}.csv", columns, data)
