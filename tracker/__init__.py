"""Application factory."""
import hmac
import os
import secrets
import socket
from datetime import timedelta
from pathlib import Path

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.exceptions import SecurityError

from . import db, services


def _secret_key(data_dir: Path) -> str:
    if os.environ.get("CT_SECRET_KEY"):
        return os.environ["CT_SECRET_KEY"]
    path = data_dir / "secret_key"
    if not path.exists():
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            handle.write(secrets.token_hex(32))
    return path.read_text().strip()


def lan_ipv4_addresses():
    """This computer's non-loopback IPv4 addresses (for LAN/Wi-Fi hosting)."""
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            found.add(info[4][0])
    except OSError:
        pass
    try:
        found.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    return sorted(ip for ip in found if not ip.startswith("127."))


def create_app(data_dir=None, testing=False) -> Flask:
    data_dir = Path(data_dir) if data_dir else db.default_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    production = os.environ.get("CT_PRODUCTION") == "1"
    trusted_hosts = [h.strip() for h in os.environ.get("CT_HOSTS", "localhost,127.0.0.1").split(",") if h.strip()]
    ct_host = os.environ.get("CT_HOST", "")
    if ct_host in ("0.0.0.0", "::"):
        # LAN mode (run.py with CT_HOST=0.0.0.0): trust this computer's own
        # network addresses (and name) so Wi-Fi/Ethernet clients can reach it.
        candidates = list(lan_ipv4_addresses())
        try:
            candidates.append(socket.gethostname())
        except OSError:
            pass
    elif ct_host and ct_host not in ("127.0.0.1", "localhost", "::1"):
        # Pinned to one WLAN/Ethernet address (or a computer name): trust it.
        candidates = [ct_host]
    else:
        candidates = []
    for host_name in candidates:
        if host_name and host_name not in trusted_hosts:
            trusted_hosts.append(host_name)

    app = Flask(__name__)
    app.config.update(
        TESTING=testing,
        PRODUCTION=production,
        DATA_DIR=data_dir,
        DATABASE=data_dir / "tracker.db",
        SECRET_KEY=_secret_key(data_dir),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=production,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=1024 * 1024,
        # Rejecting unknown Host headers blocks "DNS rebinding" attacks on localhost.
        TRUSTED_HOSTS=trusted_hosts,
    )
    db.migrate(app.config["DATABASE"])
    app.teardown_appcontext(db.close_db)

    from . import admin, auth, member
    app.register_blueprint(auth.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(member.bp)

    @app.before_request
    def load_user_and_check_csrf():
        auth.load_user()
        if request.method == "POST":
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token") or ""
            if not hmac.compare_digest(sent.encode(), session.get("csrf", secrets.token_hex()).encode()):
                abort(400, "Your form expired. Go back, reload the page and try again.")

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(32)
        return session["csrf"]

    @app.context_processor
    def template_globals():
        def projects_for_switcher():
            if not g.user:
                return []
            if g.user["role"] == "admin":
                return admin.project_choices()
            ids = services.led_project_ids(g.user)
            if not ids:
                return []
            marks = ", ".join("?" for _ in ids)
            return db.query(f"SELECT id, name, status FROM projects WHERE id IN ({marks}) "
                            "ORDER BY status = 'archived', name COLLATE NOCASE", ids)

        globals_ = dict(csrf_token=csrf_token, projects_for_switcher=projects_for_switcher,
                        label=lambda v: services.LABELS.get(v, v),
                        CATEGORIES=services.CATEGORIES, STATUSES=services.STATUSES,
                        password_min_length=auth.password_min_length(),
                        notifications=[], notification_count=0, pending_users_count=0,
                        is_team_leader=False)
        if g.user and g.user["role"] == "admin":
            from . import stats
            globals_["notifications"] = stats.contributions({"review": "pending"}, limit=5)
            globals_["notification_count"] = db.one(
                "SELECT COUNT(*) AS n FROM contributions WHERE deleted_at IS NULL AND review_status = 'pending'")["n"]
            globals_["pending_users_count"] = db.one(
                "SELECT COUNT(*) AS n FROM users WHERE account_status = 'pending'")["n"]
        elif g.user:
            from . import stats
            led = services.led_project_ids(g.user)
            globals_["is_team_leader"] = bool(led)
            if led:
                marks = ", ".join("?" for _ in led)
                globals_["notifications"] = stats.contributions(
                    {"review": "pending", "projects": led}, limit=5)
                globals_["notification_count"] = db.one(
                    f"""SELECT COUNT(*) AS n FROM contributions WHERE deleted_at IS NULL
                        AND review_status = 'pending' AND project_id IN ({marks})""", led)["n"]
                # pending_users_count stays 0: account approvals are admin-only.
        return globals_

    @app.after_request
    def security_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(services.Invalid)
    def invalid_input(error):
        # g.db is closed without committing, so a half-finished change is discarded.
        if "db" in g:
            g.db.rollback()
        if request.headers.get("X-Requested-With") == "fetch":
            return {"ok": False, "error": str(error)}, 400
        flash(str(error), "error")
        return redirect(request.referrer or url_for("auth.home"))

    def error_page(error):
        if isinstance(error, SecurityError):   # untrusted Host: no URLs can be built
            return "Untrusted host name.", 400, {"Content-Type": "text/plain"}
        if request.headers.get("X-Requested-With") == "fetch":
            return {"ok": False, "error": error.description}, error.code
        return render_template("error.html", error=error), error.code

    for code in (400, 403, 404, 405, 413):
        app.register_error_handler(code, error_page)

    return app
