#!/usr/bin/env python3
"""
freelance-meikan.com profile exporter.

Workflow:
  1. python scraper.py login    -> opens Chrome, you log in by hand, session is saved
  2. python scraper.py run      -> walks every 目的で探す item, opens each profile once,
                                   reveals the contacts, writes freelancers.csv
  (python scraper.py recon saves sample pages to ./recon/ for debugging)

`run` is resumable: finished purposes and profiles already in the CSV are skipped.
"""

import argparse
import csv
import json
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

BASE = "https://freelance-meikan.com"
HERE = Path(__file__).resolve().parent
PROFILE_DIR = HERE / "browser_profile"   # persistent Chrome profile (keeps your login)
RECON_DIR = HERE / "recon"
LISTINGS_FILE = HERE / "listings.json"     # profile IDs found under each purpose
CSV_FILE = HERE / "freelancers.csv"
TEST_CSV_FILE = HERE / "freelancers_test.csv"   # written by `run --ids`

DELAY = (2.0, 4.0)            # random pause between page loads, seconds
MAX_CONSECUTIVE_FAILS = 5

SELECTORS = {
    "name": "h1.profile-hero__name",
    "avatar": ".profile-hero__photo img.avatar",
    "role_category": ".profile-hero__jobs .job-summary__category",
    "role_types": ".profile-hero__jobs .job-summary__type",
    "purposes": "a.filter-links__link[href*='purpose=']",
    "next_page": "a.pagination__step--next",
    "area": ".profile-hero__facts .fact:has(> dt:text-is('活動エリア')) .fact__value",
    "industries": ".profile-hero__tags .industry-groups",
    "company": "#company-body",
    "contacts": "#contacts-body",
    "reveal": "#contacts-body [data-contacts-reveal]:not([hidden])",   # not the 所在地 button in 会社情報
}

SITE_HOSTS = {"freelance-meikan.com", "www.freelance-meikan.com"}
ALL = "(all freelancers)"     # the unfiltered list, for people listed under no purpose
CHANNEL_COLUMNS = {            # contact type on the site -> CSV column
    "email": "email", "phone": "phone", "line": "line", "chatwork": "chatwork", "twitter": "x",
    "facebook": "facebook", "instagram": "instagram", "youtube": "youtube", "tiktok": "tiktok",
}
SNS_HOSTS = (
    "twitter.com", "x.com", "instagram.com", "facebook.com", "fb.com", "linkedin.com",
    "youtube.com", "youtu.be", "tiktok.com", "note.com", "lin.ee", "line.me", "threads.net",
    "github.com", "qiita.com", "zenn.dev",
)
NON_SITE_HOSTS = (  # external links that are never a "company website"
    "google.com", "googleapis.com", "gstatic.com", "googletagmanager.com", "doubleclick.net",
    "apple.com", "play.google.com", "wa.me",
)

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
URL_RE = re.compile(r"https?://[^\s<>\"'、。）)]+")
TOTAL_RE = re.compile(r"([\d,]+)\s*名のフリーランス")
PROFILE_HREF_RE = re.compile(r"^/freelance/(\d+)/?$")

CSV_FIELDS = ["id", "profile_url", "avatar_url", "name", "role", "area", "industries", "purposes", "company_website",
              *CHANNEL_COLUMNS.values(), "contact_status", "contacts_text", "scraped_at"]


class StopRun(Exception):
    """The site refused us or the session ended: stop instead of retrying."""


# ---------------------------------------------------------------- helpers

def pause():
    time.sleep(random.uniform(*DELAY))


def log(msg):
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def open_browser(p, headless=False):
    ctx = p.chromium.launch_persistent_context(
        str(PROFILE_DIR),
        headless=headless,
        viewport={"width": 1280, "height": 900},
        locale="ja-JP",
    )
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.set_default_timeout(30000)
    return ctx, page


def goto(page, url):
    resp = page.goto(url, wait_until="domcontentloaded")
    try:
        page.wait_for_load_state("networkidle", timeout=10000)
    except PWTimeout:
        pass
    return resp


def looks_logged_out(page):
    if "/login" in urlparse(page.url).path:
        return True
    # guest header shows a ログイン button; logged-in header does not
    return page.locator(".site-header--guest, a.header-button--login").count() > 0


def check_page(resp, page):
    if resp is not None and resp.status in (401, 403, 429):
        raise StopRun(f"The site refused the request (HTTP {resp.status}).")
    if resp is not None and resp.status >= 400:
        raise RuntimeError(f"HTTP {resp.status}")
    if looks_logged_out(page):
        raise StopRun("Logged out. Run `python scraper.py login`, then `run` again.")


def host_of(href):
    h = urlparse(href).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def is_company_site(href):
    h = host_of(href)
    return bool(h) and not any(h == s or h.endswith("." + s) for s in (*SITE_HOSTS, *SNS_HOSTS, *NON_SITE_HOSTS))


# ---------------------------------------------------------------- ID collection

def ids_on_page(page):
    hrefs = page.eval_on_selector_all("a[href]", "els => els.map(e => e.getAttribute('href'))")
    ids = set()
    for h in hrefs:
        path = urlparse(urljoin(BASE, h)).path if h else ""
        m = PROFILE_HREF_RE.match(path)
        if m:
            ids.add(int(m.group(1)))
    return ids


def walk_listing(page, label, url):
    """Follow 次のページ from `url` to the end and return every profile ID listed."""
    ids, n, total, seen = set(), 0, None, set()
    while url and url not in seen:
        seen.add(url)
        pause()
        check_page(goto(page, url), page)
        n += 1
        ids |= ids_on_page(page)
        if total is None:
            m = TOTAL_RE.search(page.inner_text("body"))
            total = int(m.group(1).replace(",", "")) if m else None
        nxt = page.locator(SELECTORS["next_page"])
        href = nxt.first.get_attribute("href") if nxt.count() else None
        url = urljoin(BASE, href) if href else None
    note = "" if total in (None, len(ids)) else "  <- differs from the site's count"
    log(f"{label}: {len(ids)} people on {n} pages (site says {total}){note}")
    return sorted(ids)


def collect_listings(page, refresh=False):
    """{purpose name: [ids]} for every 目的で探す item plus the unfiltered list. Saved after each one."""
    listings = {}
    if LISTINGS_FILE.exists() and not refresh:
        listings = json.loads(LISTINGS_FILE.read_text(encoding="utf-8"))
    check_page(goto(page, f"{BASE}/freelance"), page)
    purposes = page.eval_on_selector_all(
        SELECTORS["purposes"], "els => els.map(a => [a.textContent.trim(), a.href])")
    if not purposes:
        raise StopRun("Could not find the 目的で探す list on /freelance; the page layout may have changed.")
    todo = [x for x in [*purposes, [ALL, f"{BASE}/freelance"]] if x[0] not in listings]
    log(f"{len(purposes)} purposes on the site, {len(todo)} lists still to read")
    for label, url in todo:
        listings[label] = walk_listing(page, label, url)
        LISTINGS_FILE.write_text(json.dumps(listings, ensure_ascii=False), encoding="utf-8")
    return listings


# ---------------------------------------------------------------- profile extraction

def text_of(page, selector):
    loc = page.locator(selector).first
    return loc.inner_text().strip() if loc.count() else ""


def industries_of(page):
    """得意業界 as 'category: type / type | category: type'."""
    groups = []
    for e in page.locator(f"{SELECTORS['industries']} > p").element_handles():
        text = " ".join((e.text_content() or "").split())
        if "industry-groups__category" in (e.get_attribute("class") or ""):
            groups.append([text, []])
        elif groups:
            groups[-1][1] += [x.strip() for x in text.split("｜") if x.strip()]
    return " | ".join(f"{c}: {' / '.join(ts)}" if ts else c for c, ts in groups)


def reveal_contacts(page):
    """Press 連絡先を表示 and wait for the values. Raises if they do not load."""
    statuses = []

    def on_response(r):
        if re.search(r"/freelance/\d+/contacts", r.url):
            statuses.append(r.status)

    page.on("response", on_response)
    try:
        for button in page.locator(SELECTORS["reveal"]).element_handles():
            if not button.is_visible():
                continue
            button.click()
            try:
                page.wait_for_function(
                    "b => b.hidden || b.textContent.includes('読み込めませんでした')", arg=button, timeout=20000)
                ok = button.evaluate("b => b.hidden")
            except Exception:       # timeout, or the site navigated away (e.g. to login)
                ok = False
            if not ok:
                if any(s in (401, 403, 429) for s in statuses):
                    raise StopRun(f"The site refused to show contacts (HTTP {statuses[-1]}).")
                raise RuntimeError(f"contacts did not load (HTTP {statuses or 'no response'})")
    finally:
        page.remove_listener("response", on_response)


def extract_profile(page, pid, purposes=()):
    category = text_of(page, SELECTORS["role_category"])
    types = [t.strip() for t in page.locator(SELECTORS["role_types"]).all_inner_texts() if t.strip()]
    role = f"{category}: {' / '.join(types)}" if category and types else category or " / ".join(types)

    avatar = page.locator(SELECTORS["avatar"]).first

    reveal_contacts(page)
    rows = page.eval_on_selector_all(
        f"{SELECTORS['contacts']} [data-contact-channel]",
        """els => els.map(e => ({
            channel: e.dataset.contactChannel,
            label: e.closest('.contact-list__row')?.querySelector('dt')?.innerText.trim() || e.dataset.contactChannel,
            value: e.textContent.trim(),
            hrefs: [...e.querySelectorAll('a[href]')].map(a => a.href),
        }))""")
    masked = [r for r in rows if "●●●" in r["value"]]
    if masked and page.locator(f"{SELECTORS['contacts']} .contacts-gate__area, "
                               f"{SELECTORS['contacts']} [data-contacts-gate-open]").count():
        status = "locked"
    elif masked:
        raise RuntimeError("contacts are still masked")
    else:
        status = "shown" if rows else "not published"
    rows = [r for r in rows if r not in masked]

    contacts = {column: [] for column in CHANNEL_COLUMNS.values()}
    for r in rows:
        column = CHANNEL_COLUMNS.get(r["channel"])
        if column is None or not r["value"]:
            continue
        text = " ".join(r["value"].split())
        web = [h for h in r["hrefs"] if h.startswith("http")]
        contacts[column] += (EMAIL_RE.findall(text) if column == "email" else web) or [text]

    # Company website: the 会社情報 section first, then any contact row that is not mail/phone/LINE/ChatWork/SNS.
    links = []
    company = page.locator(SELECTORS["company"]).first
    if company.count():
        links += company.evaluate("el => [...el.querySelectorAll('a[href]')].map(a => a.href)")
        links += URL_RE.findall(company.inner_text())
    for r in rows:
        if r["channel"] not in CHANNEL_COLUMNS:
            links += r["hrefs"] + URL_RE.findall(r["value"])
    sites = {h.rstrip("/"): h for h in links if h.startswith("http") and is_company_site(h)}

    return {
        "id": pid,
        "profile_url": f"{BASE}/freelance/{pid}",
        "avatar_url": avatar.evaluate("img => img.src") if avatar.count() else "",
        "name": " ".join(text_of(page, SELECTORS["name"]).split()),
        "role": " ".join(role.split()),
        "area": " ".join(text_of(page, SELECTORS["area"]).split()),
        "industries": industries_of(page),
        "purposes": " | ".join(purposes),
        "company_website": " | ".join(sites.values()),
        **{column: " | ".join(dict.fromkeys(v)) for column, v in contacts.items()},
        "contact_status": status,
        "contacts_text": " | ".join(f"{r['label']}: {' '.join(r['value'].split())}" for r in rows),
        "scraped_at": datetime.now().isoformat(timespec="seconds"),
    }


# ---------------------------------------------------------------- commands

def cmd_login(args):
    with sync_playwright() as p:
        ctx, page = open_browser(p)
        goto(page, BASE)
        input("\nLog in in the browser window, then press Enter here to save the session... ")
        log("Session saved to ./browser_profile")
        ctx.close()


def cmd_recon(args):
    RECON_DIR.mkdir(exist_ok=True)
    with sync_playwright() as p:
        ctx, page = open_browser(p)
        check_page(goto(page, f"{BASE}/freelance"), page)
        (RECON_DIR / "listing_page1.html").write_text(page.content(), encoding="utf-8")
        pause()
        goto(page, f"{BASE}/freelance/page/2")
        (RECON_DIR / "listing_page2.html").write_text(page.content(), encoding="utf-8")
        ids = sorted(ids_on_page(page))[:3]
        for pid in ids:
            pause()
            goto(page, f"{BASE}/freelance/{pid}")
            (RECON_DIR / f"profile_{pid}.html").write_text(page.content(), encoding="utf-8")
            log(f"saved profile {pid}")
        ctx.close()
    log(f"Recon pages saved in {RECON_DIR}")


def load_done(csv_file):
    """IDs already exported. A CSV from an older version of this script is set aside, not reused."""
    if not csv_file.exists():
        return set()
    with csv_file.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames == CSV_FIELDS:
            return {int(r["id"]) for r in reader}
    old = csv_file.with_name(f"freelancers_old_{datetime.now():%Y%m%d_%H%M%S}.csv")
    csv_file.rename(old)
    log(f"the existing CSV has old columns; kept it as {old.name} and starting a new one")
    return set()


def cmd_run(args):
    with sync_playwright() as p:
        ctx, page = open_browser(p, headless=args.headless)
        try:
            check_page(goto(page, f"{BASE}/freelance"), page)
            if args.ids:
                TEST_CSV_FILE.unlink(missing_ok=True)
                scrape_profiles(page, args.ids, {}, csv_file=TEST_CSV_FILE)
            else:
                listings = collect_listings(page, args.refresh_ids)
                ids = sorted({i for v in listings.values() for i in v})
                log(f"{len(ids)} different people in total")
                scrape_profiles(page, ids, listings, args.limit)
        finally:
            ctx.close()


def scrape_profiles(page, ids, listings, limit=None, csv_file=CSV_FILE):
    purposes_of = {}
    for label, members in listings.items():
        if label != ALL:
            for i in members:
                purposes_of.setdefault(i, []).append(label)

    done = load_done(csv_file)
    todo = [i for i in ids if i not in done][:limit]
    log(f"{len(done)} profiles already saved, {len(todo)} to scrape now")

    new_file = not csv_file.exists()
    fails, failed = 0, []
    with csv_file.open("a", newline="", encoding="utf-8-sig" if new_file else "utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, quoting=csv.QUOTE_ALL)
        if new_file:
            w.writeheader()
        for k, pid in enumerate(todo, 1):
            pause()
            try:
                resp = goto(page, f"{BASE}/freelance/{pid}")
                if resp is not None and resp.status == 404:
                    log(f"{k}/{len(todo)} id {pid}: no longer exists, skipped")
                    continue
                check_page(resp, page)
                row = extract_profile(page, pid, purposes_of.get(pid, ()))
                w.writerow(row)
                f.flush()
                fails = 0
                log(f"{k}/{len(todo)} id {pid}: {row['name'] or '?'} | {row['email'] or '-'} | {row['contact_status']}")
            except StopRun:
                raise
            except Exception as e:
                fails += 1
                failed.append(pid)
                log(f"{k}/{len(todo)} id {pid}: ERROR {e}")
                if fails >= MAX_CONSECUTIVE_FAILS:
                    raise StopRun(f"{fails} failures in a row.")
                time.sleep(15 * fails)
    log(f"finished -> {csv_file}")
    if failed:
        log(f"{len(failed)} profiles failed and were NOT saved; run again to retry: {failed}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("login", help="open a browser and log in by hand")
    sub.add_parser("recon", help="save sample listing/profile HTML to ./recon")
    r = sub.add_parser("run", help="scrape all profiles into freelancers.csv")
    r.add_argument("--limit", type=int, help="only scrape N profiles (for testing)")
    r.add_argument("--headless", action="store_true", help="hide the browser window")
    r.add_argument("--refresh-ids", action="store_true", help="read all the lists again from the site")
    r.add_argument("--ids", type=int, nargs="+", help="quick test: only these profile ids, saved to freelancers_test.csv")
    args = ap.parse_args()
    if not args.cmd:
        ap.print_help()
        return
    command = {"login": cmd_login, "recon": cmd_recon, "run": cmd_run}[args.cmd]
    try:
        command(args)
    except StopRun as e:
        sys.exit(f"STOPPED: {e} Everything saved so far is kept; run again to resume.")
    except KeyboardInterrupt:
        sys.exit("Stopped by you. Run again to resume.")


if __name__ == "__main__":
    main()
