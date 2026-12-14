"""Business rules and input validation shared by the admin and member pages."""
import json
import re
from datetime import date
from functools import wraps

from flask import abort, g

from . import db

CATEGORIES = ["Research", "Writing", "Design", "Development", "Documentation",
              "Presentation", "Testing", "Coordination", "Other"]
STATUSES = ["pending", "in_progress", "completed", "needs_revision"]
PROJECT_STATUSES = ["active", "planned", "completed", "archived"]
TASK_STATUSES = ["todo", "in_progress", "done", "cancelled"]
MEMBER_STATUSES = ["active", "inactive", "removed"]
ACCESS_LEVELS = ["member", "team_leader"]
EFFORT_UNITS = ["hours", "points", "peso"]
LABELS = {
    "todo": "To do", "in_progress": "In progress", "done": "Done", "cancelled": "Cancelled",
    "planned": "Planned", "active": "Active", "completed": "Completed", "archived": "Archived",
    "pending": "Pending", "needs_revision": "Needs revision", "inactive": "Inactive",
    "removed": "Removed", "rejected": "Rejected", "approved": "Approved",
    "not_required": "Not required", "deactivated": "Deactivated",
    "admin_manual": "Recorded by admin", "user_submission": "Submitted by contributor",
    "peso": "Peso", "points": "Points", "hours": "Hours",
    "admin": "Admin", "contributor": "Member", "member": "Member",
    "team_leader": "Team Leader",
}


class Invalid(Exception):
    """A message that is safe to show to the person using the app."""


# ---------- input validation ----------
def text(form, name, label, required=False, maximum=200):
    value = (form.get(name) or "").strip()
    if required and not value:
        raise Invalid(f"{label} is required.")
    if len(value) > maximum:
        raise Invalid(f"{label} must be {maximum} characters or fewer.")
    return value


def date_value(form, name, label, required=False):
    value = text(form, name, label, required, 10)
    if not value:
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise Invalid(f"{label} must be a real date (YYYY-MM-DD).")


def choice(form, name, allowed, label):
    value = form.get(name, "")
    if value not in allowed:
        raise Invalid(f"Choose a valid {label}.")
    return value


def email_value(form, name="email", required=False):
    value = text(form, name, "Email", required, 254).lower()
    if value and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
        raise Invalid("Enter a valid email address.")
    return value or None


def number(value, label, maximum=100000):
    try:
        result = float(value)
    except (TypeError, ValueError):
        raise Invalid(f"{label} must be a number.")
    if not 0 <= result <= maximum:   # also rejects NaN and infinity
        raise Invalid(f"{label} must be between 0 and {maximum}.")
    return result


# ---------- audit log ----------
def log(action, entity_type, entity_id, summary, project_id=None, details=None, actor_id=None):
    if actor_id is None and g.get("user"):
        actor_id = g.user["id"]
    db.insert("activity_logs", actor_user_id=actor_id, project_id=project_id, action=action,
              entity_type=entity_type, entity_id=entity_id, summary=summary,
              details=json.dumps(details) if details else None, created_at=db.now())


def changes(before, after: dict) -> dict:
    return {key: [before[key], value] for key, value in after.items() if before[key] != value}


# ---------- lookups that enforce rules ----------
def project_or_404(project_id, writable=False):
    project = db.one("SELECT * FROM projects WHERE id = ?", (project_id,))
    if not project:
        abort(404)
    if writable and project["status"] == "archived":
        raise Invalid("This project is archived and read-only. Reopen it to make changes.")
    return project


def led_project_ids(user):
    """Projects this user leads (active team-leader memberships). Admins lead everything."""
    if not user:
        return []
    if user["role"] == "admin":
        return [row["id"] for row in db.query("SELECT id FROM projects ORDER BY name COLLATE NOCASE")]
    rows = db.query("""SELECT m.project_id FROM project_members m
        JOIN contributors c ON c.id = m.contributor_id
        WHERE c.user_id = ? AND m.access_level = 'team_leader'
          AND m.membership_status = 'active'""", (user["id"],))
    return [row["project_id"] for row in rows]


def is_team_leader(user):
    """True when a non-admin leads at least one project."""
    return bool(user) and user["role"] != "admin" and bool(led_project_ids(user))


def leads_project(user, project_id):
    if not user:
        return False
    if user["role"] == "admin":
        return True
    return project_id in led_project_ids(user)


def effective_role(user, membership=None):
    """The role to show for a user, optionally within one project membership."""
    if user and user["role"] == "admin":
        return "admin"
    if membership and membership["access_level"] == "team_leader" \
            and membership["membership_status"] == "active":
        return "team_leader"
    return "member"


def row_in_project(table, row_id, project_id):
    """Fetch a row only if it belongs to this project (stops cross-project edits)."""
    row = db.one(f"SELECT * FROM {table} WHERE id = ? AND project_id = ?", (row_id, project_id))
    if not row:
        abort(404)
    return row


def touch_project(project_id):
    db.update("projects", project_id, updated_at=db.now())


# ---------- contributions ----------
def contribution_values(form, project_id):
    """Validate the fields both admins and contributors can fill in."""
    title = text(form, "title", "Title", True)
    task_id = None
    if form.get("task_id"):
        task = db.one("SELECT id FROM tasks WHERE id = ? AND project_id = ?",
                      (form.get("task_id"), project_id))
        if not task:
            raise Invalid("That task does not belong to this project.")
        task_id = task["id"]
    effort = unit = None
    if (form.get("effort_value") or "").strip():
        effort = number(form.get("effort_value"), "Effort")
        unit = choice(form, "effort_unit", EFFORT_UNITS, "effort unit")
    evidence = text(form, "evidence", "Evidence link or reference", maximum=500)
    return dict(title=title, task_id=task_id, effort_value=effort, effort_unit=unit,
                evidence=evidence,
                description=text(form, "description", "Description", maximum=5000),
                category=choice(form, "category", CATEGORIES, "category"),
                performed_at=date_value(form, "performed_at", "Date performed", True))


def status_fields(status):
    return dict(status=status, is_completed=1 if status == "completed" else 0)


def set_completed(row, completed: bool):
    """The completion checkbox. Unreviewed submissions must be reviewed first."""
    if row["review_status"] in ("pending", "rejected"):
        raise Invalid("Review this submission first; it is not approved.")
    status = "completed" if completed else ("in_progress" if row["status"] == "completed" else row["status"])
    fields = status_fields(status)
    db.update("contributions", row["id"], **fields, updated_at=db.now())
    log("contribution_completed" if completed else "contribution_reopened", "contribution", row["id"],
        f"{'Completed' if completed else 'Unticked'}: {row['title']}", row["project_id"],
        changes(row, fields))
    touch_project(row["project_id"])
