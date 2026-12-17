"""Administrator pages: user management and data gathering."""

import re
import subprocess
import sys
import threading
from datetime import datetime, timedelta

from flask import Blueprint, Response, abort, flash, g, jsonify, redirect, render_template, request, url_for

from . import db as store

bp = Blueprint("admin", __name__, url_prefix="/admin")

MODES = {"login": "Meikan login", "new": "Get new people", "all": "Update everyone", "ids": "Update chosen profiles"}
HEARTBEAT_LIMIT = 90        # seconds without a sign of life before a job counts as interrupted
WORKER_LIMIT = 45           # the same for an idle gathering computer, see worker.py


@bp.before_request
def admins_only():
    if not g.user["is_admin"]:
        abort(403)


# ---------------------------------------------------------------- users

@bp.get("/users")
def users():
    rows = g.db.execute("SELECT * FROM users ORDER BY is_admin DESC, LOWER(name)").fetchall()
    return render_template("users.html", pending=[r for r in rows if r["status"] == "pending"],
                           members=[r for r in rows if r["status"] != "pending"])


@bp.post("/users/<int:user_id>/<action>")
def change_user(user_id, action):
    target = g.db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone() or abort(404)
    if target["is_admin"]:
        abort(403, "Administrator accounts can only be changed on the server.")
    needs = {"approve": "pending", "decline": "pending", "suspend": "active", "restore": "suspended", "delete": target["status"]}
    if action not in needs:
        abort(404)
    if target["status"] != needs[action]:
        flash(f"{target['name']} was already changed. The list is now up to date.", "info")
        return redirect(url_for("admin.users"))
    if action in ("approve", "restore"):
        g.db.execute("UPDATE users SET status = 'active', approved_at = COALESCE(approved_at, ?) WHERE id = ?", (store.now(), user_id))
    elif action == "suspend":
        g.db.execute("UPDATE users SET status = 'suspended', session_version = session_version + 1 WHERE id = ?", (user_id,))
    else:
        g.db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    done = {"approve": "can now log in", "decline": "was declined", "suspend": "is suspended and logged out",
            "restore": "can log in again", "delete": "was deleted"}[action]
    flash(f"{target['name']} ({target['email']}) {done}.", "success")
    return redirect(url_for("admin.users"))


# ---------------------------------------------------------------- data gathering

def silent(since, seconds):
    return not since or datetime.fromisoformat(since) < store.clock() - timedelta(seconds=seconds)


def active_job():
    """The waiting or running job, if any. A job whose process died is closed here."""
    job = g.db.execute("SELECT * FROM jobs WHERE active = 1").fetchone()
    if job and job["state"] == "running" and silent(job["heartbeat_at"], HEARTBEAT_LIMIT):
        g.db.execute("UPDATE jobs SET active = NULL, state = 'interrupted', finished_at = ?, "
                     "message = 'The gathering process ended unexpectedly.' WHERE id = ? AND active = 1", (store.now(), job["id"]))
        return None
    return job


def job_status(job):
    log = [f"{r['at'][11:]}  {r['message']}" for r in g.db.execute(
        "SELECT * FROM (SELECT * FROM job_log WHERE job_id = ? ORDER BY id DESC LIMIT 200) AS recent ORDER BY id", (job["id"],))]
    return {"id": job["id"], "title": MODES[job["mode"]], "running": job["active"] == 1, "phase": job["phase"],
            "done": job["done"], "total": job["total"], "saved": job["saved"], "stopping": bool(job["stop_requested"]), "log": log}


@bp.get("/data")
def data():
    job = active_job()
    stats = g.db.execute("SELECT COUNT(*) FILTER (WHERE on_site = 1) AS people, COUNT(*) FILTER (WHERE on_site = 1 AND email != '') AS email, "
                         "COUNT(*) FILTER (WHERE on_site = 0) AS gone, MAX(scraped_at) AS latest FROM profiles").fetchone()
    history = g.db.execute("SELECT * FROM jobs WHERE active IS NULL ORDER BY id DESC LIMIT 10").fetchall()
    unfinished = next((h for h in history if h["mode"] == "all"), None)
    if unfinished and unfinished["state"] == "finished":
        unfinished = None
    in_cloud = bool(store.cloud_url())
    connected = (job and job["state"] == "running") or not silent(store.get_setting(g.db, "worker_seen_at"), WORKER_LIMIT)
    return render_template("data.html", in_cloud=in_cloud, connected=connected, job=job_status(job) if job else None, stats=stats, history=history, modes=MODES,
                           session_state=store.get_setting(g.db, "meikan_login"),
                           session_checked=store.get_setting(g.db, "meikan_login_at"), unfinished=unfinished)


@bp.get("/data/status")
def status():
    active_job()
    job = g.db.execute("SELECT * FROM jobs WHERE id = ?", (request.args.get("job", type=int),)).fetchone() or abort(404)
    return jsonify(job_status(job))


@bp.post("/data/start")
def start():
    mode, ids, since = request.form.get("mode"), "", store.now()
    if mode not in MODES:
        abort(400)
    if mode == "ids":
        # Accept numbers and profile links, but not stray digits inside other text.
        found = re.findall(r"(?:^|[\s,、]|/freelance/)(\d{1,7})(?=$|[\s,、/?#])", request.form.get("ids", ""))
        ids = " ".join(dict.fromkeys(found))
        if not ids:
            flash("Enter at least one profile number or link.", "error")
            return redirect(url_for("admin.data"))
    if mode == "all" and request.form.get("continue"):
        last = g.db.execute("SELECT since FROM jobs WHERE mode = 'all' ORDER BY id DESC LIMIT 1").fetchone()
        since = last["since"] if last else since
    active_job()
    try:
        job_id = g.db.execute(
            "INSERT INTO jobs (active, mode, ids, since, state, phase, started_by, started_at, heartbeat_at) "
            "VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (mode, ids, since, *(("queued", "Waiting for the gathering computer") if store.cloud_url() else ("running", "Starting")),
             g.user["name"], store.now(), store.now())).fetchall()[0]["id"]
    except store.integrity_error():
        flash("A job is already running. Wait for it or stop it first.", "error")
        return redirect(url_for("admin.data"))
    if not store.cloud_url():       # in the cloud, worker.py picks the job up
        launch(job_id)
    return redirect(url_for("admin.data"))


def launch(job_id):
    """Run a job in its own process. Also used by worker.py."""
    with (store.data_dir() / "collector.log").open("ab") as out:
        process = subprocess.Popen([sys.executable, "-m", "webapp.collector", str(job_id)],
                                   cwd=store.ROOT, stdin=subprocess.DEVNULL, stdout=out, stderr=out)
    threading.Thread(target=process.wait, daemon=True).start()
    return process


@bp.post("/data/stop")
def stop():
    g.db.execute("UPDATE jobs SET active = NULL, state = 'stopped', message = 'Cancelled before it started.', finished_at = ? "
                 "WHERE active = 1 AND state = 'queued'", (store.now(),))
    g.db.execute("UPDATE jobs SET stop_requested = 1, phase = 'Stopping after this page' WHERE active = 1")
    return redirect(url_for("admin.data"))


@bp.post("/data/import")
def import_file():
    upload = request.files.get("file")
    try:
        saved, skipped = store.import_csv(g.db, (upload.read() if upload else b"").decode("utf-8-sig"))
    except UnicodeDecodeError:
        flash("This file is not a UTF-8 CSV file.", "error")
    except ValueError as e:
        flash(str(e), "error")
    else:
        kept = f" {skipped} were skipped because newer data is already here." if skipped else ""
        flash(f"Imported {saved} profiles.{kept}", "success")
    return redirect(url_for("admin.data"))


@bp.get("/data/export")
def export_file():
    name = f"freelancers_{store.clock():%Y%m%d}.csv"
    return Response(store.export_csv(g.db), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={name}"})
