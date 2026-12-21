"""The gathering computer: runs jobs that were started on the Data page of the app in the cloud.

Gathering needs a browser, a screen for the Meikan login and hours of time, which Vercel does not offer.
So this program runs on your own computer, watches the shared database and does the work there.
"""

import time

from . import db as store
from .admin import launch

CHECK_EVERY = 10        # seconds


def next_job():
    """Report that this computer is ready and take the waiting job, if any."""
    db = store.connect()
    try:
        store.set_setting(db, "worker_seen_at", store.now())
        taken = db.execute("UPDATE jobs SET state = 'running', phase = 'Starting', heartbeat_at = ? "
                           "WHERE active = 1 AND state = 'queued' RETURNING id", (store.now(),)).fetchall()
        return taken[0]["id"] if taken else None
    finally:
        db.close()


def work():
    print("Ready. Start jobs on the Data gathering page; keep this window open. Ctrl+C stops it.", flush=True)
    offline = False
    while True:
        try:
            job_id = next_job()
            if offline:
                print(f"{store.clock():%H:%M}  Connected again", flush=True)
            offline = False
        except Exception as e:
            if not offline:
                print(f"{store.clock():%H:%M}  Cannot reach the database, trying again: {str(e).splitlines()[0]}", flush=True)
            job_id, offline = None, True
        if job_id:
            print(f"{store.clock():%H:%M}  Job {job_id} started", flush=True)
            process = launch(job_id)
            try:
                process.wait()
            except KeyboardInterrupt:       # the job gets Ctrl+C too and closes its browser
                process.wait(timeout=30)
                raise
            print(f"{store.clock():%H:%M}  Job {job_id} ended", flush=True)
        time.sleep(CHECK_EVERY)
