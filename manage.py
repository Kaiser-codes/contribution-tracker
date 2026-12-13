"""Command line tools. Run `python manage.py -h`."""
import argparse
import getpass
import sys
from datetime import date
from pathlib import Path

from tracker import auth, backup, create_app, db, services

DEMO = "[DEMO] "


def ask_password():
    first = getpass.getpass(f"Password ({auth.password_min_length()}+ characters): ")
    if first != getpass.getpass("Repeat password: "):
        sys.exit("Passwords do not match.")
    return first


def main():
    parser = argparse.ArgumentParser(description="Contribution Tracker tools")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("create-admin", "backup", "where", "seed-demo", "remove-demo"):
        sub.add_parser(name)
    sub.add_parser("restore").add_argument("file")
    sub.add_parser("reset-password").add_argument("username")
    args = parser.parse_args()
    app = create_app()

    with app.test_request_context():
        if args.command == "where":
            print(app.config["DATABASE"])
        elif args.command == "create-admin":
            if auth.has_admin():
                sys.exit("An administrator already exists. Use reset-password if you are locked out.")
            form = {"full_name": input("Full name: "), "username": input("Username: "),
                    "email": input("Email (optional): "), "password": ask_password()}
            user_id = auth.create_user(form, "admin", "active")
            services.log("admin_created", "user", user_id, "First administrator created", actor_id=user_id)
            print("Administrator created.")
        elif args.command == "reset-password":
            user = db.one("SELECT * FROM users WHERE username = ?", (args.username,))
            if not user:
                sys.exit("No such user.")
            auth.set_password(user, ask_password())
            print("Password changed.")
        elif args.command == "backup":
            print(backup.create_backup(app.config["DATABASE"], app.config["DATA_DIR"] / "backups"))
        elif args.command == "restore":
            print("WARNING: this replaces ALL current data with the backup. Stop the app first.")
            if input("Type RESTORE to continue: ") != "RESTORE":
                sys.exit("Cancelled.")
            safety = backup.restore(Path(args.file), app.config["DATABASE"])
            db.close_db()
            db.migrate(app.config["DATABASE"])
            print(f"Restored. Your previous data was saved to {safety}")
            return
        elif args.command == "seed-demo":
            seed_demo()
        elif args.command == "remove-demo":
            remove_demo()
        db.get_db().commit()


def seed_demo():
    admin = db.one("SELECT id FROM users WHERE role='admin'")
    if not admin:
        sys.exit("Create the administrator first.")
    if db.one("SELECT 1 FROM projects WHERE name LIKE ?", (DEMO + "%",)):
        sys.exit("Sample data already exists.")
    stamp = dict(created_at=db.now(), updated_at=db.now())
    project = db.insert("projects", name=DEMO + "Website Redesign", description="Sample data. Safe to remove.",
                        status="active", created_by=admin["id"], **stamp)
    for name, role, title, category, status, hours in [
            ("Alex Sample", "Designer", "Wireframes for home page", "Design", "completed", 6),
            ("Bea Sample", "Developer", "Login page", "Development", "completed", 9),
            ("Caloy Sample", "Writer", "Draft the About text", "Writing", "in_progress", 2)]:
        person = db.insert("contributors", full_name=DEMO + name, **stamp)
        member = db.insert("project_members", project_id=project, contributor_id=person,
                           project_role=role, joined_at=date.today().isoformat())
        db.insert("contributions", project_id=project, member_id=member, title=title, category=category,
                  **services.status_fields(status), effort_value=hours, effort_unit="hours",
                  performed_at=date.today().isoformat(), recorded_by_user_id=admin["id"],
                  source="admin_manual", review_status="not_required", **stamp)
    services.log("project_created", "project", project, "Sample project added", project, actor_id=admin["id"])
    print("Sample project added. Remove it with: python manage.py remove-demo")


def remove_demo():
    """The one place rows are really deleted, and only rows marked [DEMO]."""
    connection = db.get_db()
    ids = [r["id"] for r in db.query("SELECT id FROM projects WHERE name LIKE ?", (DEMO + "%",))]
    for project_id in ids:
        connection.execute("DELETE FROM task_assignees WHERE task_id IN (SELECT id FROM tasks WHERE project_id = ?)",
                           (project_id,))
        for table in ("contributions", "tasks", "project_members", "activity_logs"):
            connection.execute(f"DELETE FROM {table} WHERE project_id = ?", (project_id,))
        connection.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    connection.execute("DELETE FROM contributors WHERE full_name LIKE ? AND id NOT IN "
                       "(SELECT contributor_id FROM project_members)", (DEMO + "%",))
    print(f"Removed {len(ids)} sample project(s).")


if __name__ == "__main__":
    try:
        main()
    except (services.Invalid, ValueError) as error:
        sys.exit(f"Error: {error}")
