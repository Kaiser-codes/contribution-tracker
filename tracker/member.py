"""Contributor area. A person only ever sees projects they belong to and their own entries."""
from datetime import date

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from . import db, services, stats
from .auth import login_required
from .services import Invalid

bp = Blueprint("member", __name__, url_prefix="/me")


def my_memberships(project_id=None):
    extra, params = ("AND p.id = ?", [g.user["id"], project_id]) if project_id else ("", [g.user["id"]])
    return db.query(f"""SELECT m.id AS member_id, m.project_role, m.responsibilities, m.membership_status,
          m.access_level,
          p.* FROM project_members m JOIN contributors c ON c.id = m.contributor_id
        JOIN projects p ON p.id = m.project_id
        WHERE c.user_id = ? AND m.membership_status != 'removed' {extra} ORDER BY p.updated_at DESC""", params)


def membership_or_404(project_id):
    rows = my_memberships(project_id)
    if not rows:
        abort(404)    # same answer whether the project exists or not
    return rows[0]


def person_id():
    row = db.one("SELECT id FROM contributors WHERE user_id = ?", (g.user["id"],))
    return row["id"] if row else -1


def submissions_enabled():
    return db.get_setting("allow_submissions", "1") == "1"


def can_submit(membership):
    return (submissions_enabled() and membership["membership_status"] == "active"
            and membership["status"] in ("planned", "active"))


def pending_reviews_count(project_ids):
    if not project_ids:
        return 0
    marks = ", ".join("?" for _ in project_ids)
    return db.one(f"""SELECT COUNT(*) AS n FROM contributions
        WHERE deleted_at IS NULL AND review_status = 'pending'
          AND project_id IN ({marks})""", project_ids)["n"]


@bp.route("/")
@login_required
def dashboard():
    projects = [(p, stats.project_progress(p["id"])) for p in my_memberships()]
    entries = stats.contributions({"contributor": person_id()})
    visible = {p["id"] for p, _ in projects}
    entries = [e for e in entries if e["project_id"] in visible]
    counts = dict(projects=len(projects), entries=len(entries),
                  completed=sum(1 for e in entries if e["is_completed"] and e["review_status"] in ("not_required", "approved")),
                  pending=sum(1 for e in entries if e["review_status"] == "pending"))
    led = services.led_project_ids(g.user) if g.user["role"] != "admin" else []
    return render_template("me_dashboard.html", projects=projects, counts=counts, entries=entries[:8],
                           is_leader=bool(led), review_pending=pending_reviews_count(led))


@bp.route("/projects")
@login_required
def projects():
    rows = [(p, stats.project_progress(p["id"])) for p in my_memberships()]
    return render_template("me_projects.html", projects=rows)


@bp.route("/projects/<int:project_id>")
@login_required
def project(project_id):
    membership = membership_or_404(project_id)
    tasks = db.query("""SELECT t.*, EXISTS(SELECT 1 FROM task_assignees a WHERE a.task_id = t.id
          AND a.member_id = ?) AS mine FROM tasks t WHERE t.project_id = ? AND t.visible_to_members = 1
          AND t.status != 'cancelled'
        ORDER BY t.status IN ('done','cancelled'), t.due_date, t.id""", (membership["member_id"], project_id))
    leads = (g.user["role"] != "admin" and membership["access_level"] == "team_leader"
             and membership["membership_status"] == "active")
    return render_template("me_project.html", project=membership, tasks=tasks,
                           progress=stats.project_progress(project_id),
                           entries=stats.contributions({"member": membership["member_id"]}),
                           can_submit=can_submit(membership), is_leader=leads,
                           review_pending=pending_reviews_count([project_id]) if leads else 0)


@bp.route("/contributions")
@login_required
def contributions():
    visible = {p["id"] for p in my_memberships()}
    filters = {k: request.args.get(k) for k in ("status", "category", "from", "to", "q", "project")}
    filters["contributor"] = person_id()
    entries = [e for e in stats.contributions(filters) if e["project_id"] in visible]
    return render_template("me_contributions.html", entries=entries, projects=my_memberships())


@bp.route("/submit", methods=["GET", "POST"])
@bp.route("/submit/<int:entry_id>", methods=["GET", "POST"])
@login_required
def submit(entry_id=None):
    if not submissions_enabled():
        abort(403, "Submitting contributions is turned off.")
    entry = None
    if entry_id:      # fix and resend your own submission
        entry = db.one("""SELECT c.* FROM contributions c JOIN project_members m ON m.id = c.member_id
            JOIN contributors pe ON pe.id = m.contributor_id WHERE c.id = ? AND pe.user_id = ?
            AND c.source = 'user_submission' AND c.review_status = 'pending' AND c.deleted_at IS NULL""",
                       (entry_id, g.user["id"]))
        if not entry:
            abort(404)
    open_projects = [p for p in my_memberships() if can_submit(p)]
    chosen = entry["project_id"] if entry else request.values.get("project_id", type=int)
    membership = next((p for p in open_projects if p["id"] == chosen), None)
    if chosen and not membership:
        abort(404)
    if request.method == "POST":
        if not membership:
            raise Invalid("Choose a project.")
        values = services.contribution_values(request.form, chosen)
        # Removed tasks cannot be newly linked; editing your own pending
        # submission may keep the task it was already linked to.
        keep_task = entry["task_id"] if entry else -1
        if values["task_id"] and not db.one("""SELECT 1 FROM tasks WHERE id = ? AND visible_to_members = 1
                                              AND (status != 'cancelled' OR id = ?)""",
                                            (values["task_id"], keep_task)):
            raise Invalid("Choose a valid task.")
        if entry:
            db.update("contributions", entry["id"], **values, **services.status_fields("pending"),
                      updated_at=db.now())
            services.log("submission_updated", "contribution", entry["id"],
                         f"Submission updated: {values['title']}", chosen, services.changes(entry, values))
        else:
            # who, status, source and review are decided here, never by the browser
            new_id = db.insert("contributions", project_id=chosen, member_id=membership["member_id"],
                               **values, **services.status_fields("pending"),
                               recorded_by_user_id=g.user["id"], source="user_submission",
                               review_status="pending", created_at=db.now(), updated_at=db.now())
            services.log("submission_received", "contribution", new_id,
                         f"Submission received: {values['title']}", chosen)
        services.touch_project(chosen)
        db.get_db().commit()
        flash("Sent for review.", "success")
        return redirect(url_for("member.contributions"))
    task_list = db.query("""SELECT id, title FROM tasks WHERE project_id = ? AND visible_to_members = 1
        AND (status != 'cancelled' OR id = ?) ORDER BY title""",
                         (chosen, entry["task_id"] if entry and entry["task_id"] else -1)) if membership else []
    # Arriving from an assigned task on the project page preselects it (and
    # prefills the title). A task from another project, or one members
    # cannot see, is simply ignored — the form still opens unlinked.
    selected_task = None
    if membership and not entry:
        task_id = request.args.get("task_id", type=int)
        if task_id:
            selected_task = db.one("""SELECT id, title FROM tasks WHERE id = ? AND project_id = ?
                AND visible_to_members = 1 AND status != 'cancelled'""", (task_id, chosen))
    return render_template("submit.html", open_projects=open_projects, project=membership, entry=entry,
                           task_list=task_list, selected_task=selected_task,
                           today=date.today().isoformat())
