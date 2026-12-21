"""Freelancer directory: a private web app on top of the profiles gathered by scraper.py."""

import os
import secrets

from flask import Flask, g, render_template

from . import admin, auth, db, directory


def secret_key():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = db.data_dir() / "secret_key"
    if not path.exists():
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(secrets.token_hex(32))
    return path.read_text()


def create_app(https=False):
    if not db.cloud_url():          # the cloud database is prepared once, by manage.py --cloud
        db.init()
    # On Vercel, files in public/ are served without starting the app.
    app = Flask(__name__, static_folder=db.ROOT / "public" / "static", static_url_path="/static")
    app.config.update(
        SECRET_KEY=secret_key(),
        SESSION_COOKIE_NAME="directory_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=https,
        PERMANENT_SESSION_LIFETIME=12 * 3600,
        MAX_CONTENT_LENGTH=20 * 1024 * 1024,
    )
    if https:       # behind one reverse proxy that terminates HTTPS
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    @app.before_request
    def open_db():
        g.db = db.connect()

    @app.teardown_appcontext
    def close_db(_):
        if "db" in g:
            g.db.close()

    @app.after_request
    def security_headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self' https://freelance-meikan.com; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        if response.mimetype in ("text/html", "application/json", "text/csv"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def show_error(e):
        return render_template("error.html", error=e), e.code

    app.register_blueprint(auth.bp)             # also guards every page: see auth.guard
    app.register_blueprint(directory.bp)
    app.register_blueprint(admin.bp)
    return app
