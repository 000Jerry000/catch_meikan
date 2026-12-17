"""Storage for users, profiles, saved profiles and data-gathering jobs.

SQLite in data/ by default. When DATABASE_URL is set, as on Vercel, a Postgres database. All SQL in this
app is written for both, with ? placeholders.
"""

import csv
import io
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from profile_fields import CHANNEL_COLUMNS, CSV_FIELDS, host_of, is_company_site

ROOT = Path(__file__).resolve().parent.parent
CONTACTS = list(CHANNEL_COLUMNS.values())
PROFILE_COLUMNS = CSV_FIELDS            # the CSV columns are the profile columns
TEXT_COLUMNS = [c for c in PROFILE_COLUMNS if c != "id"]
JAPAN = timezone(timedelta(hours=9))            # all times are Japan time, wherever the server is

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS users (
    id {{auto_id}},
    email TEXT NOT NULL UNIQUE,                 -- always lower case
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'suspended')),
    session_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS attempts (key TEXT NOT NULL, at DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS attempts_key ON attempts (key, at);
CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY,
    {", ".join(f"{c} TEXT NOT NULL DEFAULT ''" for c in TEXT_COLUMNS)},
    on_site INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS saved (
    user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    profile_id INTEGER NOT NULL REFERENCES profiles (id) ON DELETE CASCADE,
    PRIMARY KEY (user_id, profile_id)
);
CREATE TABLE IF NOT EXISTS jobs (
    id {{auto_id}},
    active INTEGER UNIQUE,                      -- 1 until it ends, then NULL: one job at a time
    mode TEXT NOT NULL,                         -- login, new, all, ids
    ids TEXT NOT NULL DEFAULT '',
    since TEXT NOT NULL,                        -- mode all: profiles gathered after this are done
    state TEXT NOT NULL,                        -- queued, running, finished, stopped, interrupted
    stop_requested INTEGER NOT NULL DEFAULT 0,
    phase TEXT NOT NULL DEFAULT 'Starting',
    done INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    saved INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    started_by TEXT NOT NULL,
    started_at TEXT NOT NULL,
    heartbeat_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS job_log (
    id {{auto_id}},
    job_id INTEGER NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def clock():
    return datetime.now(JAPAN).replace(tzinfo=None)


def now():
    return clock().isoformat(timespec="seconds")


# ---------------------------------------------------------------- connections

def cloud_url():
    """The Postgres address, or None when the data is in the local SQLite file."""
    return os.environ.get("DATABASE_URL") or None


def data_dir():
    path = Path(os.environ.get("MEIKAN_DATA") or ROOT / "data")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


class Postgres:
    """The few sqlite3.Connection methods this app uses, on top of psycopg."""

    def __init__(self, url, retries=()):
        self.url, self.retries, self.raw, self.in_transaction = url, retries, None, False
        self.execute("SELECT 1")

    def open(self):
        import psycopg
        # No prepared statements: cloud databases often sit behind a connection pooler.
        self.raw = psycopg.connect(self.url, autocommit=True, row_factory=named_rows, prepare_threshold=None, connect_timeout=15)

    def execute(self, sql, params=()):
        import psycopg
        for delay in (*self.retries, None):
            try:
                if self.raw is None or self.raw.closed:
                    self.open()
                return self.raw.execute(sql.replace("?", "%s"), params or None)
            except psycopg.OperationalError:    # the connection was lost
                if delay is None or self.in_transaction:
                    raise
                time.sleep(delay)

    def close(self):
        if self.raw is not None:
            self.raw.close()


def named_rows(cursor):
    """Rows that work like sqlite3.Row: row[0], row["name"], dict(row)."""
    names = [c.name for c in cursor.description or ()]
    index = {name: i for i, name in enumerate(names)}

    class Row(tuple):
        def keys(self):
            return names

        def __getitem__(self, key):
            return tuple.__getitem__(self, index[key] if isinstance(key, str) else key)
    return Row


def integrity_error():
    if cloud_url():
        import psycopg
        return psycopg.IntegrityError
    return sqlite3.IntegrityError


def connect(retries=()):
    """`retries`: pauses in seconds before trying again when the cloud database cannot be reached."""
    if cloud_url():
        return Postgres(cloud_url(), retries)
    db = sqlite3.connect(data_dir() / "meikan.db", timeout=15, isolation_level=None)  # autocommit
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


@contextmanager
def transaction(db):
    if isinstance(db, Postgres):
        with db.raw.transaction():
            db.in_transaction = True
            try:
                yield
            finally:
                db.in_transaction = False
        return
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def init():
    """Create missing tables."""
    if cloud_url():
        db = connect()
        db.raw.execute(SCHEMA.replace("{auto_id}", "INTEGER GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY"))
    else:
        (data_dir() / "meikan.db").touch(mode=0o600)
        db = connect()
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA.replace("{auto_id}", "INTEGER PRIMARY KEY"))
    db.close()


def get_setting(db, key, default=""):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db, key, value):
    db.execute("INSERT INTO settings VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))


# ---------------------------------------------------------------- profiles

LINK_HOSTS = {
    "chatwork": ("chatwork.com",), "x": ("x.com", "twitter.com"), "facebook": ("facebook.com", "fb.com"),
    "instagram": ("instagram.com",), "youtube": ("youtube.com", "youtu.be"), "tiktok": ("tiktok.com",),
}


def fix_misplaced_links(row):
    """Some people enter a link in the wrong box on Meikan. Move it if the right field is empty."""
    for column in LINK_HOSTS:
        link = row.get(column, "")
        if not link.startswith("http") or " | " in link:
            continue
        host = host_of(link)
        owner = next((c for c, hosts in LINK_HOSTS.items()
                      if any(host == h or host.endswith("." + h) for h in hosts)), None)
        target = owner or ("company_website" if is_company_site(link) else column)
        if target != column and not row.get(target):
            row[target], row[column] = link, ""
    return row


def save_profiles(db, rows):
    """Insert or update profiles. All rows must have the same columns; only those columns are touched."""
    rows = list({r["id"]: r for r in rows}.values())
    if not rows:
        return
    columns = [c for c in PROFILE_COLUMNS if c in rows[0]]
    updates = [f"{c} = excluded.{c}" for c in columns if c not in ("id", "avatar_url")]
    if "avatar_url" in columns:                 # older exports have no avatar: keep the known one
        updates.append("avatar_url = CASE WHEN excluded.avatar_url = '' THEN profiles.avatar_url ELSE excluded.avatar_url END")
    for start in range(0, len(rows), 100):
        part = [fix_misplaced_links({c: r[c] for c in columns}) for r in rows[start:start + 100]]
        marks = ", ".join(f"({', '.join('?' * len(columns))})" for _ in part)
        db.execute(f"INSERT INTO profiles ({', '.join(columns)}) VALUES {marks} "
                   f"ON CONFLICT (id) DO UPDATE SET {', '.join(updates)}, on_site = 1", [r[c] for r in part for c in columns])
    profiles_changed(db)


def set_on_site(db, ids, value):
    ids = list(ids)
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        db.execute(f"UPDATE profiles SET on_site = ? WHERE on_site != ? AND id IN ({', '.join('?' * len(part))})", [value, value, *part])
    if ids:
        profiles_changed(db)


def profiles_changed(db):
    """Tells every server process to read the profiles again: see directory.load_people."""
    set_setting(db, "profiles_version", secrets.token_hex(8))


def import_csv(db, text):
    """Load a CSV made by scraper.py or the extension. Returns (saved, skipped because we have newer)."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff"), newline=""))
    missing = {"id", "name", "role", "scraped_at"} - set(reader.fieldnames or ())
    if missing:
        raise ValueError(f"This is not a profile export: it has no column {', '.join(sorted(missing))}.")
    rows = []
    for line, raw in enumerate(reader, 2):
        if None in raw or None in raw.values() or not raw["id"].isdigit():
            raise ValueError(f"Row {line} is damaged: its columns do not match the header.")
        row = {c: raw[c].replace(" ; ", " | ") for c in PROFILE_COLUMNS if c in raw}
        rows.append({**row, "id": int(raw["id"])})
    known = dict(db.execute("SELECT id, scraped_at FROM profiles").fetchall())
    fresh = [r for r in rows if r["scraped_at"] >= known.get(r["id"], "")]
    with transaction(db):
        save_profiles(db, fresh)
    return len(fresh), len(rows) - len(fresh)


def export_csv(db):
    out = io.StringIO(newline="")
    w = csv.writer(out, quoting=csv.QUOTE_ALL)
    w.writerow(PROFILE_COLUMNS)
    w.writerows(tuple(r) for r in db.execute(
        f"SELECT {', '.join(PROFILE_COLUMNS)} FROM profiles WHERE on_site = 1 ORDER BY id"))
    return "\ufeff" + out.getvalue()
