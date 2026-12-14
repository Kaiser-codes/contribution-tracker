"""Every number on a dashboard is calculated here, live, from the database."""
from datetime import date

from . import db

# A contribution only counts as completed work if it is ticked AND not awaiting/refused review.
APPROVED = "c.review_status IN ('not_required','approved')"
COUNTED = f"(c.is_completed = 1 AND {APPROVED})"
WEIGHTS = {"weight_completed": 1.0, "weight_points": 1.0, "weight_hours": 0.0, "weight_task": 2.0}

CONTRIBUTION_SELECT = """
SELECT c.*, p.name AS project_name, p.status AS project_status, pe.full_name AS contributor_name,
       pe.id AS person_id, u.full_name AS recorded_by, t.title AS task_title
FROM contributions c
JOIN projects p ON p.id = c.project_id
JOIN project_members m ON m.id = c.member_id
JOIN contributors pe ON pe.id = m.contributor_id
JOIN users u ON u.id = c.recorded_by_user_id
LEFT JOIN tasks t ON t.id = c.task_id
"""


def weights():
    return {key: float(db.get_setting(key, default)) for key, default in WEIGHTS.items()}


def where_clause(filters):
    """Turn URL filters into SQL. Values are always passed as parameters."""
    clauses, params = ["c.deleted_at IS NULL"], []
    for key, sql in (("project", "c.project_id = ?"), ("contributor", "m.contributor_id = ?"),
                     ("member", "c.member_id = ?"), ("category", "c.category = ?"),
                     ("status", "c.status = ?"), ("review", "c.review_status = ?"),
                     ("source", "c.source = ?"),
                     ("from", "c.performed_at >= ?"), ("to", "c.performed_at <= ?")):
        if filters.get(key):
            clauses.append(sql)
            params.append(filters[key])
    if filters.get("q"):
        clauses.append("(c.title LIKE ? OR c.description LIKE ? OR pe.full_name LIKE ?)")
        params += [f"%{filters['q']}%"] * 3
    if filters.get("projects") is not None:
        ids = [int(p) for p in filters["projects"] if str(p).isdigit()]
        if ids:
            clauses.append(f"c.project_id IN ({', '.join('?' for _ in ids)})")
            params += ids
        else:
            clauses.append("1 = 0")   # an empty scope (e.g. leads nothing) matches nothing
    return " AND ".join(clauses), params


def contributions(filters, limit=None):
    where, params = where_clause(filters)
    sql = f"{CONTRIBUTION_SELECT} WHERE {where} ORDER BY c.performed_at DESC, c.id DESC"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return db.query(sql, params)


def project_progress(project_id):
    """Share of non-cancelled tasks done; with no tasks, share of approved entries completed."""
    tasks = db.one("SELECT COUNT(*) AS total, COALESCE(SUM(status='done'),0) AS done "
                   "FROM tasks WHERE project_id = ? AND status != 'cancelled'", (project_id,))
    if tasks["total"]:
        total, done, basis = tasks["total"], tasks["done"], "tasks"
    else:
        row = db.one(f"SELECT COUNT(*) AS total, COALESCE(SUM(c.is_completed),0) AS done "
                     f"FROM contributions c WHERE c.project_id = ? AND c.deleted_at IS NULL AND {APPROVED}",
                     (project_id,))
        total, done, basis = row["total"], row["done"], "contribution entries"
    return {"percent": round(100 * done / total) if total else 0,
            "done": done, "total": total, "basis": basis}


def overall_completion():
    """Completed share of approved entries across all projects (dashboard gauge)."""
    row = db.one(f"SELECT COUNT(*) AS total, COALESCE(SUM(c.is_completed),0) AS done "
                 f"FROM contributions c WHERE c.deleted_at IS NULL AND {APPROVED}")
    return round(100 * row["done"] / row["total"], 1) if row["total"] else 0


def summary(filters):
    """Counts, breakdowns, leaderboard and monthly trend for the filtered entries."""
    rows = contributions(filters)
    weight = weights()
    by_status, by_category, by_month, people = {}, {}, {}, {}
    for row in rows:
        counted = bool(row["is_completed"]) and row["review_status"] in ("not_required", "approved")
        by_status[row["status"]] = by_status.get(row["status"], 0) + 1
        by_category[row["category"]] = by_category.get(row["category"], 0) + 1
        person = people.setdefault(row["person_id"], {
            "id": row["person_id"], "name": row["contributor_name"], "entries": 0, "completed": 0,
            "in_progress": 0, "points": 0.0, "hours": 0.0, "peso": 0.0, "tasks_done": 0,
            "categories": set(), "last_activity": row["performed_at"]})
        person["entries"] += 1
        person["in_progress"] += row["status"] == "in_progress"
        if counted:
            person["completed"] += 1
            person["categories"].add(row["category"])
            if row["effort_value"] and row["effort_unit"] in person:
                person[row["effort_unit"]] += row["effort_value"]
            month = row["performed_at"][:7]
            by_month[month] = by_month.get(month, 0) + 1

    _add_task_counts(people, filters)
    for person in people.values():
        person["score"] = round(person["completed"] * weight["weight_completed"]
                                + person["points"] * weight["weight_points"]
                                + person["hours"] * weight["weight_hours"]
                                + person["tasks_done"] * weight["weight_task"], 2)
        person["categories"] = ", ".join(sorted(person["categories"]))

    return {
        "total": len(rows),
        "by_status": by_status,
        "by_category": dict(sorted(by_category.items(), key=lambda item: -item[1])),
        "by_month": dict(sorted(by_month.items())),
        "leaderboard": sorted(people.values(), key=lambda p: (-p["score"], p["name"].lower())),
        "weights": weight,
    }


def _add_task_counts(people, filters):
    """Tasks done per assignee. Category/status filters do not apply to tasks."""
    if filters.get("category") or filters.get("status"):
        return
    clauses, params = ["t.status = 'done'"], []
    for key, sql in (("project", "t.project_id = ?"), ("contributor", "m.contributor_id = ?"),
                     ("from", "substr(t.completed_at,1,10) >= ?"), ("to", "substr(t.completed_at,1,10) <= ?")):
        if filters.get(key):
            clauses.append(sql)
            params.append(filters[key])
    if filters.get("projects") is not None:
        ids = [int(p) for p in filters["projects"] if str(p).isdigit()]
        if ids:
            clauses.append(f"t.project_id IN ({', '.join('?' for _ in ids)})")
            params += ids
        else:
            clauses.append("1 = 0")
    rows = db.query(f"""SELECT pe.id, pe.full_name, COUNT(*) AS n, MAX(substr(t.completed_at,1,10)) AS latest
        FROM task_assignees a JOIN tasks t ON t.id = a.task_id
        JOIN project_members m ON m.id = a.member_id JOIN contributors pe ON pe.id = m.contributor_id
        WHERE {' AND '.join(clauses)} GROUP BY pe.id""", params)
    for row in rows:
        person = people.setdefault(row["id"], {
            "id": row["id"], "name": row["full_name"], "entries": 0, "completed": 0, "in_progress": 0,
            "points": 0.0, "hours": 0.0, "peso": 0.0, "tasks_done": 0, "categories": set(),
            "last_activity": row["latest"] or date.today().isoformat()})
        person["tasks_done"] = row["n"]


def activity(project_id=None, limit=15):
    where, params = ("WHERE l.project_id = ?", [project_id]) if project_id else ("", [])
    return db.query(f"""SELECT l.*, u.full_name AS actor, p.name AS project_name
        FROM activity_logs l LEFT JOIN users u ON u.id = l.actor_user_id
        LEFT JOIN projects p ON p.id = l.project_id {where}
        ORDER BY l.id DESC LIMIT ?""", [*params, limit])
