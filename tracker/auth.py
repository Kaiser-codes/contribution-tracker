"""Setup, login, registration, profile and access control."""
import ipaddress
import re
import secrets
import time
from functools import wraps

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from flask import (Blueprint, abort, current_app, flash, g, redirect, render_template,
                   request, session, url_for)

from . import db, services
from .services import Invalid

bp = Blueprint("auth", __name__)
hasher = PasswordHasher()   # Argon2id
DUMMY_HASH = hasher.hash("not-a-real-password")
MAX_ATTEMPTS, WINDOW_SECONDS = 5, 15 * 60


# ---------- access control ----------
def load_user():
    g.user = None
    if session.get("user_id"):
        user = db.one("SELECT * FROM users WHERE id = ?", (session["user_id"],))
        # Checked on every request, so deactivation and password resets take effect at once.
        if user and user["account_status"] == "active" and user["session_version"] == session.get("version"):
            g.user = user
        else:
            session.clear()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not g.user:
            return redirect(url_for("auth.login"))
        return view(*args, **kwargs)
    return wrapped


def has_admin():
    return db.one("SELECT 1 FROM users WHERE role = 'admin'") is not None


# ---------- account helpers ----------
PASSWORD_MIN_LENGTHS = (7, 8, 9)


def password_min_length():
    """Admin-configurable minimum password length (Settings), clamped to 7–9."""
    try:
        value = int(db.get_setting("password_min_length", "8"))
    except (TypeError, ValueError):
        return 8
    return value if value in PASSWORD_MIN_LENGTHS else 8


def check_password_rules(password):
    minimum = password_min_length()
    if not minimum <= len(password) <= 128:
        raise Invalid(f"Use a password between {minimum} and 128 characters.")


def account_values(form, ignore_user_id=0):
    full_name = services.text(form, "full_name", "Full name", True, 100)
    username = services.text(form, "username", "Username", True, 40)
    # A name typed as the username ("Dummy Two") is valid input, not an
    # error: spaces become underscores instead of failing the pattern.
    username = re.sub(r"\s+", "_", username)
    if not re.fullmatch(r"[\w.\-]{3,40}", username, flags=re.UNICODE):
        raise Invalid("Username needs 3-40 letters, numbers, dots, dashes or underscores "
                      "(spaces become underscores).")
    email = services.email_value(form)
    if db.one("SELECT 1 FROM users WHERE username = ? AND id != ?", (username, ignore_user_id)):
        raise Invalid("That username is taken.")
    if email and db.one("SELECT 1 FROM users WHERE email = ? AND id != ?", (email, ignore_user_id)):
        raise Invalid("That email already has an account.")
    return dict(full_name=full_name, username=username, email=email)


def create_user(form, role, status):
    values = account_values(form)
    password = form.get("password", "")
    check_password_rules(password)
    return db.insert("users", **values, password_hash=hasher.hash(password), role=role,
                     account_status=status, created_at=db.now(), updated_at=db.now())


def set_password(user, password):
    check_password_rules(password)
    db.update("users", user["id"], password_hash=hasher.hash(password),
              session_version=user["session_version"] + 1, updated_at=db.now())


def start_session(user):
    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    session["version"] = user["session_version"]


def _is_local_request():
    try:
        return ipaddress.ip_address(request.remote_addr or "").is_loopback
    except ValueError:
        return False


# ---------- routes ----------
@bp.route("/")
def home():
    if not has_admin():
        return redirect(url_for("auth.setup"))
    if not g.user:
        return redirect(url_for("auth.login"))
    return redirect(url_for("admin.dashboard" if g.user["role"] == "admin" else "member.dashboard"))


@bp.route("/setup", methods=["GET", "POST"])
def setup():
    """First administrator. Only while none exists, and only from this computer."""
    if has_admin():
        abort(404)
    if current_app.config["PRODUCTION"] or not _is_local_request():
        abort(403, "Create the first administrator on the server with: python manage.py create-admin")
    if request.method == "POST":
        db.get_db().execute("BEGIN IMMEDIATE")   # two simultaneous setups cannot both win
        if has_admin():
            abort(404)
        user_id = create_user(request.form, "admin", "active")
        services.log("admin_created", "user", user_id, "First administrator created", actor_id=user_id)
        db.get_db().commit()
        start_session(db.one("SELECT * FROM users WHERE id = ?", (user_id,)))
        flash("Administrator created. Welcome!", "success")
        return redirect(url_for("admin.dashboard"))
    return render_template("account_form.html", mode="setup")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if not has_admin():
        return redirect(url_for("auth.setup"))
    if request.method == "POST":
        approval = db.get_setting("require_approval", "1") == "1"
        code = services.text(request.form, "invite_code", "Invitation code", maximum=40)
        person = None
        if code:
            person = db.one("SELECT * FROM contributors WHERE invite_code = ? AND user_id IS NULL", (code,))
            if not person:
                raise Invalid("That invitation code is not valid.")
        # The role is fixed here; anything the browser sends about roles is ignored.
        status = "pending" if approval and not person else "active"
        user_id = create_user(request.form, "contributor", status)
        if person:
            db.update("contributors", person["id"], user_id=user_id, invite_code=None, updated_at=db.now())
        services.log("user_registered", "user", user_id,
                     f"{request.form['full_name'].strip()} registered", actor_id=user_id)
        db.get_db().commit()
        flash("Account created. An administrator must approve it before you can sign in."
              if status == "pending" else "Account created. You can sign in now.", "success")
        return redirect(url_for("auth.login"))
    return render_template("account_form.html", mode="register")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if not has_admin():
        return redirect(url_for("auth.setup"))
    if request.method == "POST":
        identifier = (request.form.get("username") or "").strip()[:254]
        password = (request.form.get("password") or "")[:128]
        keys = (f"ip:{request.remote_addr}", f"name:{identifier.lower()}")
        connection = db.get_db()
        connection.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (time.time() - WINDOW_SECONDS,))
        for key, limit in zip(keys, (MAX_ATTEMPTS * 4, MAX_ATTEMPTS)):
            if db.one("SELECT COUNT(*) AS n FROM login_attempts WHERE key = ?", (key,))["n"] >= limit:
                connection.commit()
                flash("Too many failed attempts. Wait 15 minutes and try again.", "error")
                return render_template("account_form.html", mode="login"), 429
        user = db.one("SELECT * FROM users WHERE username = ? OR email = ?", (identifier, identifier))
        try:
            hasher.verify(user["password_hash"] if user else DUMMY_HASH, password)
            valid = user is not None
        except (Argon2Error, InvalidHashError):
            valid = False
        if not valid:
            for key in keys:
                db.insert("login_attempts", key=key, attempted_at=time.time())
            connection.commit()
            flash("Wrong username or password.", "error")
            return render_template("account_form.html", mode="login"), 401
        if user["account_status"] != "active":
            connection.commit()
            flash({"pending": "Your account is still waiting for approval."}.get(
                user["account_status"], "This account is not active."), "error")
            return render_template("account_form.html", mode="login"), 403
        connection.execute("DELETE FROM login_attempts WHERE key = ?", (keys[1],))
        db.update("users", user["id"], last_login_at=db.now())
        connection.commit()
        start_session(user)
        return redirect(url_for("auth.home"))
    return render_template("account_form.html", mode="login")


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/forgot-password")
def forgot_password():
    return render_template("forgot.html")


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        if request.form.get("action") == "password":
            try:
                hasher.verify(g.user["password_hash"], request.form.get("current_password", "")[:128])
            except (Argon2Error, InvalidHashError):
                raise Invalid("Your current password is wrong.")
            set_password(g.user, request.form.get("password", ""))
            session["version"] = g.user["session_version"] + 1
            flash("Password changed.", "success")
        else:
            values = account_values(request.form, g.user["id"])
            db.update("users", g.user["id"], **values, updated_at=db.now())
            db.get_db().execute("UPDATE contributors SET full_name = ?, username = ?, updated_at = ? "
                                "WHERE user_id = ?",
                                (values["full_name"], values["username"], db.now(), g.user["id"]))
            flash("Profile saved.", "success")
        db.get_db().commit()
        return redirect(url_for("auth.profile"))
    return render_template("profile.html")
