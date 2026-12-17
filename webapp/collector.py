"""Runs one data-gathering job: python -m webapp.collector JOB_ID

Started by the Data page, or by `manage.py worker` when the app is in the cloud. It reads pages with the functions in scraper.py, saves profiles to the
database, reports progress in the jobs table, and stops when asked to or when the program that started it goes away.
"""

import os
import random
import sys
import threading
import time
from urllib.parse import urljoin

import scraper
from playwright.sync_api import sync_playwright

from . import db as store

RETRY_WAIT = 15
LOGIN_WAIT = 10 * 60
RECONNECT = (1, 3, 8, 15, 30)       # pauses when the cloud database cannot be reached


CLOSED = "Stopped because the program that runs the gathering was closed."


class Stopped(Exception):
    """Ends the job early; the text is shown to the administrator."""


class Collector:
    def __init__(self, job_id):
        self.db = store.connect(RECONNECT)
        self.id = job_id
        self.job = self.db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        self.parent = os.getppid()

    # ------------------------------------------------------------ reporting

    def update(self, **values):
        self.db.execute(f"UPDATE jobs SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?", (*values.values(), self.id))

    def phase(self, text, **values):
        """Does not hide the 'Stopping' text once a stop was requested."""
        self.db.execute("UPDATE jobs SET phase = ? WHERE id = ? AND stop_requested = 0", (text, self.id))
        if values:
            self.update(**values)

    def log(self, message):
        self.db.execute("INSERT INTO job_log (job_id, at, message) VALUES (?, ?, ?)", (self.id, store.now(), message))

    def set_login(self, state):
        store.set_setting(self.db, "meikan_login", state)
        store.set_setting(self.db, "meikan_login_at", store.now())

    def heartbeat(self):
        db = store.connect(RECONNECT)
        while True:
            db.execute("UPDATE jobs SET heartbeat_at = ? WHERE id = ?", (store.now(), self.id))
            time.sleep(5)

    # ------------------------------------------------------------ pace and page checks

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while True:
            job = self.db.execute("SELECT active, stop_requested FROM jobs WHERE id = ?", (self.id,)).fetchone()
            if job["stop_requested"]:
                raise Stopped("Stopped by the administrator.")
            if not job["active"]:
                raise Stopped("Interrupted, for example because the computer was asleep.")
            if os.getppid() != self.parent:
                raise Stopped(CLOSED)
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(1, left))

    def open(self, page, url):
        """Returns False if the page does not exist."""
        self.wait(random.uniform(*scraper.DELAY))
        response = scraper.goto(page, url)
        if response is not None and response.status == 404:
            return False
        if scraper.looks_logged_out(page):
            self.set_login("expired")
            raise Stopped("The Meikan login has expired. Press “Log in to Meikan”, then start again.")
        scraper.check_page(response, page)
        return True

    # ------------------------------------------------------------ jobs

    def run(self):
        threading.Thread(target=self.heartbeat, daemon=True).start()
        state, message = "stopped", ""
        try:
            with sync_playwright() as p:
                context, page = scraper.open_browser(p, headless=self.job["mode"] != "login")
                try:
                    message = self.login(page) if self.job["mode"] == "login" else self.gather(page)
                finally:
                    try:
                        context.close()
                    except Exception:       # the browser is already gone
                        pass
            state = "finished"
        except (Stopped, scraper.StopRun) as e:
            message = str(e)
        except KeyboardInterrupt:
            message = CLOSED
        except Exception as e:
            message = self.explain(e)
        self.log(message)
        self.update(active=None, state=state, phase=message, message=message, finished_at=store.now())

    def explain(self, error):
        first_line = str(error).strip().splitlines()[0] if str(error).strip() else type(error).__name__
        if "ProcessSingleton" in str(error) or "already in use" in str(error):
            return "The gathering browser is already open in another window. Close it and try again."
        if self.job["mode"] == "login" and "has been closed" in str(error):
            return "The login window was closed before the login was finished."
        if "XServer" in str(error) or "DISPLAY" in str(error):
            return "The login window needs a screen, and this computer has none."
        print(type(error).__name__, error, file=sys.stderr, flush=True)
        return f"Unexpected error: {first_line}"

    def login(self, page):
        self.phase("Log in to Meikan in the Chrome window that just opened on the gathering computer")
        scraper.goto(page, f"{scraper.BASE}/login")
        deadline = time.monotonic() + LOGIN_WAIT
        while time.monotonic() < deadline:
            self.wait(1.5)
            try:
                on_site = page.url.startswith(scraper.BASE) and page.locator(".site-header").count()
                if on_site and not scraper.looks_logged_out(page):
                    self.set_login("ok")
                    return "Logged in to Meikan."
            except Exception:
                if page.is_closed():
                    raise Stopped("The login window was closed before the login was finished.") from None
        raise Stopped("Nobody logged in within 10 minutes.")

    def gather(self, page):
        self.phase("Checking the Meikan login")
        self.open(page, f"{scraper.BASE}/freelance")
        self.set_login("ok")
        # The 目的で探す items, in the site's order: the order used in the purposes column.
        self.services = page.eval_on_selector_all(scraper.SELECTORS["purposes"], "els => els.map(a => a.textContent.trim())")

        if self.job["mode"] == "ids":
            todo = [int(i) for i in self.job["ids"].split()]
        else:
            listed = self.read_list(page)
            since = self.job["since"] if self.job["mode"] == "all" else ""
            have = {r["id"] for r in self.db.execute("SELECT id FROM profiles WHERE scraped_at >= ?", (since,))}
            todo = sorted(listed - have)
            self.log(f"{len(listed)} people on Meikan, {len(todo)} to open")
        return self.read_profiles(page, todo)

    def read_list(self, page):
        """Every profile ID on the site. People who have left are hidden from the directory."""
        ids, url, n, total = set(), f"{scraper.BASE}/freelance", 0, 0
        while url:
            for attempt in (1, 2, 3):
                try:
                    if not self.open(page, url):
                        raise RuntimeError("HTTP 404")
                    break
                except (Stopped, scraper.StopRun):
                    raise
                except Exception as e:
                    if attempt == 3:
                        raise Stopped(f"The list page {url} could not be read.") from e
                    self.log("A list page did not load, trying again")
                    self.wait(RETRY_WAIT * attempt)
            n += 1
            ids |= scraper.ids_on_page(page)
            match = scraper.TOTAL_RE.search(page.inner_text("body"))
            total = int(match[1].replace(",", "")) if match else total
            self.phase("Reading the list of people", done=min(len(ids), total), total=total)
            following = page.locator(scraper.SELECTORS["next_page"])
            url = urljoin(scraper.BASE, following.first.get_attribute("href")) if following.count() and n < 2000 else None
        if not ids:
            raise Stopped("The list of people was empty. The site's layout may have changed.")
        if len(ids) == total:       # only trust a complete list to say who has left
            gone = [r["id"] for r in self.db.execute("SELECT id FROM profiles WHERE on_site = 1") if r["id"] not in ids]
            store.set_on_site(self.db, gone, 0)
            store.set_on_site(self.db, ids, 1)
            if gone:
                self.log(f"No longer on Meikan, now hidden: {len(gone)}")
        return ids

    def services_of(self, page):
        """対応業務 on the profile: the same items as the 目的で探す lists the person appears in."""
        for row in page.locator(".profile-hero__tags .tag-row").element_handles():
            label, value = row.query_selector("dt"), row.query_selector("dd")
            if label and value and label.text_content().strip() == "対応業務":
                offered = [s.strip() for s in value.text_content().split("｜") if s.strip()]
                return sorted(offered, key=lambda s: self.services.index(s) if s in self.services else 999)
        return []

    def read_profiles(self, page, todo):
        saved, fails, failed = 0, 0, []
        for k, pid in enumerate(todo):
            self.phase("Reading profiles", done=k, total=len(todo))
            try:
                if not self.open(page, f"{scraper.BASE}/freelance/{pid}"):
                    store.set_on_site(self.db, [pid], 0)
                    self.log(f"{pid}: not on Meikan")
                    continue
                row = scraper.extract_profile(page, pid, self.services_of(page))
                if not row["name"]:
                    raise RuntimeError("no name on the page")
                store.save_profiles(self.db, [row])
                saved, fails = saved + 1, 0
                self.update(saved=saved)
                self.log(f"{pid}: {row['name']}")
            except (Stopped, scraper.StopRun):
                raise
            except Exception as e:
                fails += 1
                failed.append(pid)
                self.log(f"{pid}: failed ({str(e).splitlines()[0] if str(e) else type(e).__name__})")
                if fails >= scraper.MAX_CONSECUTIVE_FAILS:
                    raise Stopped(f"{fails} profiles failed in a row. Try again later.") from e
                self.wait(RETRY_WAIT * fails)
        self.update(done=len(todo), total=len(todo))
        if failed:
            return f"Finished: {saved} saved, {len(failed)} failed ({', '.join(map(str, failed))})."
        return f"Finished: {saved} saved." if todo else "Finished: nobody new to add."


if __name__ == "__main__":
    Collector(int(sys.argv[1])).run()
