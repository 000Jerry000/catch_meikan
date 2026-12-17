"""SQLite storage: users, profiles, saved profiles and data-gathering jobs."""

import csv
import io
import os
import sqlite3
from datetime import datetime
from pathlib import Path

import scraper

ROOT = Path(__file__).resolve().parent.parent
CONTACTS = list(scraper.CHANNEL_COLUMNS.values())
PROFILE_COLUMNS = scraper.CSV_FIELDS            # the CSV columns are the profile columns
TEXT_COLUMNS = [c for c in PROFILE_COLUMNS if c != "id"]

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'suspended')),
    session_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    approved_at TEXT,
    last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS attempts (key TEXT NOT NULL, at REAL NOT NULL);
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
    id INTEGER PRIMARY KEY,
    active INTEGER UNIQUE,                      -- 1 while running, else NULL: one job at a time
    mode TEXT NOT NULL,                         -- login, new, all, ids
    ids TEXT NOT NULL DEFAULT '',
    since TEXT NOT NULL,                        -- mode all: profiles gathered after this are done
    state TEXT NOT NULL DEFAULT 'running',      -- running, finished, stopped, interrupted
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
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def now():
    return datetime.now().isoformat(timespec="seconds")


def data_dir():
    path = Path(os.environ.get("MEIKAN_DATA") or ROOT / "data")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def connect():
    db = sqlite3.connect(data_dir() / "meikan.db", timeout=15, isolation_level=None)  # autocommit
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init():
    path = data_dir() / "meikan.db"
    path.touch(mode=0o600)
    db = connect()
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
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
        host = scraper.host_of(link)
        owner = next((c for c, hosts in LINK_HOSTS.items()
                      if any(host == h or host.endswith("." + h) for h in hosts)), None)
        target = owner or ("company_website" if scraper.is_company_site(link) else column)
        if target != column and not row.get(target):
            row[target], row[column] = link, ""
    return row


def save_profile(db, row):
    """Insert or update one profile. Only the columns present in `row` are touched."""
    row = fix_misplaced_links({c: row[c] for c in PROFILE_COLUMNS if c in row})
    if not row.get("avatar_url"):
        row.pop("avatar_url", None)             # older exports have no avatar: keep the known one
    columns = list(row)
    updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c != "id")
    db.execute(f"INSERT INTO profiles ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "
               f"ON CONFLICT (id) DO UPDATE SET {updates}, on_site = 1", [row[c] for c in columns])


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
    db.execute("BEGIN IMMEDIATE")
    try:
        for row in fresh:
            save_profile(db, row)
        db.execute("COMMIT")
    except Exception:
        db.execute("ROLLBACK")
        raise
    return len(fresh), len(rows) - len(fresh)


def export_csv(db):
    out = io.StringIO(newline="")
    w = csv.writer(out, quoting=csv.QUOTE_ALL)
    w.writerow(PROFILE_COLUMNS)
    w.writerows(tuple(r) for r in db.execute(
        f"SELECT {', '.join(PROFILE_COLUMNS)} FROM profiles WHERE on_site = 1 ORDER BY id"))
    return "\ufeff" + out.getvalue()
