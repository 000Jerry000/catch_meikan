"""Accounts, login and the guard that runs before every request."""

import hmac
import re
import secrets
import time

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import now

bp = Blueprint("auth", __name__)

PUBLIC = {"auth.login", "auth.register", "static"}
MIN_PASSWORD = 10
NO_USER_HASH = generate_password_hash(secrets.token_hex(16))    # same work for unknown emails


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@bp.app_context_processor
def template_globals():
    pending = 0
    if g.get("user") and g.user["is_admin"]:
        pending = g.db.execute("SELECT COUNT(*) FROM users WHERE status = 'pending'").fetchone()[0]
    return {"csrf_token": csrf_token, "user": g.get("user"), "pending_users": pending}


@bp.before_app_request
def guard():
    """Everything needs an active account except PUBLIC; every POST needs the CSRF token."""
    g.user = None
    if "uid" in session:
        g.user = g.db.execute("SELECT * FROM users WHERE id = ? AND session_version = ? AND status = 'active'",
                              (session["uid"], session.get("v"))).fetchone()
        if g.user is None:
            session.clear()
    if request.method == "POST":
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf", "")
        if not hmac.compare_digest(sent.encode(), session.get("csrf", "").encode()) or not sent:
            abort(400, "This page was open too long. Go back, reload it and try again.")
    if g.user is None and request.endpoint not in PUBLIC:
        return redirect(url_for("auth.login"))


# ---------------------------------------------------------------- limits

def too_many(key, limit, seconds):
    g.db.execute("DELETE FROM attempts WHERE at < ?", (time.time() - 3600,))
    return g.db.execute("SELECT COUNT(*) FROM attempts WHERE key = ? AND at > ?",
                        (key, time.time() - seconds)).fetchone()[0] >= limit


def count_attempt(*keys):
    for key in keys:
        g.db.execute("INSERT INTO attempts (key, at) VALUES (?, ?)", (key, time.time()))


# ---------------------------------------------------------------- accounts

def check_account(name, email, password):
    """Problems with the details of a new account, or None."""
    if not name.strip() or len(name) > 80:
        return "Enter your name (up to 80 characters)."
    if len(email) > 200 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        return "Enter a valid email address."
    return check_password(password)


def check_password(password):
    if len(password) < MIN_PASSWORD:
        return f"Use a password with at least {MIN_PASSWORD} characters."
    if len(password) > 200:
        return "Use a password with at most 200 characters."


def create_user(db, name, email, password, is_admin=False):
    """Returns False if the email is already registered."""
    status = "active" if is_admin else "pending"
    added = db.execute(
        "INSERT INTO users (email, name, password_hash, is_admin, status, created_at, approved_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (email) DO NOTHING",
        (email.lower(), name.strip(), generate_password_hash(password), int(is_admin), status, now(), now() if is_admin else None))
    return added.rowcount == 1


def set_password(db, email, password):
    """Also ends every session of that user."""
    changed = db.execute("UPDATE users SET password_hash = ?, session_version = session_version + 1 WHERE email = ?",
                         (generate_password_hash(password), email.lower()))
    return changed.rowcount == 1


# ---------------------------------------------------------------- pages

@bp.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("directory.index"))
    if request.method == "GET":
        return render_template("login.html", email="")

    email, password = request.form.get("email", "").strip().lower(), request.form.get("password", "")[:200]
    by_user, by_ip = f"login:{request.remote_addr}:{email}", f"login:{request.remote_addr}"
    if too_many(by_user, 5, 900) or too_many(by_ip, 30, 900):
        flash("Too many failed attempts. Wait 15 minutes and try again.", "error")
        return render_template("login.html", email=email), 429

    user = g.db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if not check_password_hash(user["password_hash"] if user else NO_USER_HASH, password) or not user:
        count_attempt(by_user, by_ip)
        flash("The email or password is not correct.", "error")
        return render_template("login.html", email=email), 401
    if user["status"] == "pending":
        flash("Your account is waiting for approval by the administrator.", "info")
        return render_template("login.html", email=email), 403
    if user["status"] == "suspended":
        flash("Your account is suspended. Contact the administrator.", "error")
        return render_template("login.html", email=email), 403

    g.db.execute("DELETE FROM attempts WHERE key = ?", (by_user,))
    g.db.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (now(), user["id"]))
    session.clear()
    session.permanent = True
    session["uid"], session["v"] = user["id"], user["session_version"]
    return redirect(url_for("directory.index"))


@bp.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("directory.index"))
    if request.method == "GET":
        return render_template("register.html", form={}, min_password=MIN_PASSWORD)

    form = request.form
    name, email, password = form.get("name", ""), form.get("email", "").strip(), form.get("password", "")
    key = f"register:{request.remote_addr}"
    problem = check_account(name, email, password)
    if not problem and password != form.get("password2"):
        problem = "The two passwords are not the same."
    if not problem and too_many(key, 10, 3600):
        problem = "Too many sign-ups from this address. Try again in an hour."
    if problem:
        flash(problem, "error")
        return render_template("register.html", form=form, min_password=MIN_PASSWORD), 400
    count_attempt(key)
    create_user(g.db, name, email, password)
    # Same answer if the email already exists, so this page does not reveal who has an account.
    flash("Request sent. You can log in once the administrator has approved your account.", "success")
    return redirect(url_for("auth.login"))


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
