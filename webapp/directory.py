"""The main page: search, filter, sort and save profiles."""

import re
import unicodedata
from urllib.parse import unquote, urlencode

from flask import Blueprint, abort, g, jsonify, redirect, render_template, request, url_for

from . import db as store
from .db import CONTACTS

bp = Blueprint("directory", __name__)

PER_PAGE = 30
CONTACT_LABELS = {
    "email": "Email", "phone": "Phone", "line": "LINE", "chatwork": "ChatWork", "x": "X", "facebook": "Facebook",
    "instagram": "Instagram", "youtube": "YouTube", "tiktok": "TikTok", "company_website": "Website",
}
AREAS = """北海道 青森県 岩手県 宮城県 秋田県 山形県 福島県 茨城県 栃木県 群馬県 埼玉県 千葉県 東京都 神奈川県
新潟県 富山県 石川県 福井県 山梨県 長野県 岐阜県 静岡県 愛知県 三重県 滋賀県 京都府 大阪府 兵庫県 奈良県 和歌山県
鳥取県 島根県 岡山県 広島県 山口県 徳島県 香川県 愛媛県 高知県 福岡県 佐賀県 長崎県 熊本県 大分県 宮崎県 鹿児島県 沖縄県""".split()
AREA_ORDER = {a: i for i, a in enumerate(AREAS)}

# Filter groups, in page order. Within a group any choice may match, except "has", where all must.
GROUPS = {"role": "Job", "service": "Service", "area": "Area", "industry": "Industry", "has": "Contact available"}
SORTS = {
    "newest": ("Newest on Meikan", lambda p: -p["id"]),
    "oldest": ("Longest on Meikan", lambda p: p["id"]),
    "name": ("Name", lambda p: (p["name"], p["id"])),
    "area": ("Area, north to south", lambda p: (AREA_ORDER.get(p["area"], 99), p["id"])),
    "role": ("Job field", lambda p: (p["role"], p["id"])),
    "contacts": ("Most contact options", lambda p: (-len(p["keys"]["has"]), p["id"])),
    "updated": ("Recently updated", lambda p: ([-ord(c) for c in p["scraped_at"]], p["id"])),
}


# ---------------------------------------------------------------- reading profiles

def plain(text):
    return unicodedata.normalize("NFKC", text).casefold()


def split(value, sep=" | "):
    return [v.strip() for v in value.split(sep) if v.strip()]


def tree_of(value):
    """'A: x / y | B' -> [('A', ['x', 'y']), ('B', [])]"""
    out = []
    for part in split(value):
        head, _, rest = part.partition(":")
        out.append((head.strip(), split(rest, " / ")))
    return out


def tree_keys(tree):
    return {k for head, items in tree for k in (head, *(f"{head}: {i}" for i in items))}


def shorten(link):
    return unquote(re.sub(r"^https?://(www\.)?", "", link)).rstrip("/")


def contact_links(row):
    """[{label, text, href}] in display order; href is None when the value is not something to open."""
    out = []
    for column, label in CONTACT_LABELS.items():
        for value in split(row[column]):
            href, text = None, value
            if re.match(r"https?://", value):
                href, text = value, shorten(value)
            elif column == "email":
                href = f"mailto:{value}"
            elif column == "phone":
                href = "tel:" + re.sub(r"[^\d+]", "", unicodedata.normalize("NFKC", value))
            out.append({"kind": column, "label": label, "text": text, "href": href})
    return out


cache = (None, [])      # (version, people): shared by all requests, so never change these people


def load_people(db):
    """Everyone on Meikan. Read from the database again only after a change."""
    global cache
    version = (store.cloud_url() or str(store.data_dir()), store.get_setting(db, "profiles_version"))
    if cache[0] != version:
        cache = (version, [prepare(dict(r)) for r in db.execute("SELECT * FROM profiles WHERE on_site = 1")])
    return cache[1]


def saved_ids(db, user_id):
    return {r["profile_id"] for r in db.execute("SELECT profile_id FROM saved WHERE user_id = ?", (user_id,))}


def prepare(p):
    """Adds what the page and the filters need to one profile."""
    p["jobs"], p["fields"], p["services"] = tree_of(p["role"]), tree_of(p["industries"]), split(p["purposes"])
    p["keys"] = {
        "role": tree_keys(p["jobs"]), "industry": tree_keys(p["fields"]), "service": set(p["services"]),
        "area": {p["area"]} if p["area"] else set(), "has": {c for c in CONTACT_LABELS if p[c]},
    }
    p["contacts"] = contact_links(p)
    p["text"] = plain(" ".join(p[c] for c in ("name", "role", "area", "industries", "purposes", "company_website", *CONTACTS)))
    return p


# ---------------------------------------------------------------- filtering

class Filters:
    def __init__(self, args, saved_people=()):
        self.saved_people = saved_people
        self.q = args.get("q", "").strip()[:200]
        self.saved = args.get("saved") == "1"
        self.sort = args.get("sort") if args.get("sort") in SORTS else "newest"
        self.chosen = {g: list(dict.fromkeys(args.getlist(g)))[:100] for g in GROUPS}
        self.terms = plain(self.q).split()
        # A heading plus some of its items means just those items, so drop the heading.
        self.wanted = {g: {v for v in vs if not any(o.startswith(f"{v}: ") for o in vs)} for g, vs in self.chosen.items()}

    def __bool__(self):
        return bool(self.q or self.saved or any(self.chosen.values()))

    def fits(self, person, group):
        wanted = self.wanted[group]
        if not wanted:
            return True
        return wanted <= person["keys"][group] if group == "has" else bool(wanted & person["keys"][group])

    def fits_basics(self, person):
        if self.saved and person["id"] not in self.saved_people:
            return False
        return all(t in person["text"] for t in self.terms)

    def url(self, page=1, without=None):
        """Link to this page with the same filters, optionally without one (group, value)."""
        items = [(g, v) for g, vs in self.chosen.items() for v in vs if (g, v) != without]
        items += [("q", self.q)] if self.q and without != ("q", self.q) else []
        items += [("saved", "1")] if self.saved and without != ("saved", "1") else []
        items += [("sort", self.sort)] if self.sort != "newest" else []
        items += [("page", page)] if page > 1 else []
        return url_for("directory.index") + (f"?{urlencode(items)}" if items else "")

    def chips(self):
        out = [("q", self.q, f"“{self.q}”")] if self.q else []
        out += [("saved", "1", "Saved")] if self.saved else []
        for group, values in self.chosen.items():
            for v in values:
                out.append((group, v, f"Has {CONTACT_LABELS.get(v, v)}" if group == "has" else v.partition(": ")[2] or v))
        return [{"text": text, "remove": self.url(without=(group, v))} for group, v, text in out]


def search(people, filters):
    """Matching people, plus how many people each filter choice would give."""
    matches, counts = [], {g: {} for g in GROUPS}
    for p in people:
        if not filters.fits_basics(p):
            continue
        misses = [g for g in GROUPS if not filters.fits(p, g)]
        if not misses:
            matches.append(p)
        for g in GROUPS:
            if not misses or (misses == [g] and g != "has"):    # fits everything outside this group
                for key in p["keys"][g]:
                    counts[g][key] = counts[g].get(key, 0) + 1
    return sorted(matches, key=SORTS[filters.sort][1]), counts


def choices(people, counts):
    """Every possible choice per group, most common first, as [{key, label, count, items}]."""
    overall = {g: {} for g in GROUPS}
    for p in people:
        for g in GROUPS:
            for key in p["keys"][g]:
                overall[g][key] = overall[g].get(key, 0) + 1
    out = {}
    for g, totals in overall.items():
        def option(key, label):
            return {"key": key, "label": label, "count": counts[g].get(key, 0), "items": []}
        tops = sorted((k for k in totals if ": " not in k), key=lambda k: (k == "その他", -totals[k], k))
        if g == "has":
            tops = [c for c in CONTACT_LABELS if c in totals]
        out[g] = [option(k, CONTACT_LABELS.get(k, k) if g == "has" else k) for k in tops]
        for top in out[g]:
            children = sorted((k for k in totals if k.startswith(f"{top['key']}: ")), key=lambda k: (-totals[k], k))
            top["items"] = [option(k, k.partition(": ")[2]) for k in children]
    return out


# ---------------------------------------------------------------- pages

@bp.get("/")
def index():
    saved = saved_ids(g.db, g.user["id"])
    filters = Filters(request.args, saved)
    people = load_people(g.db)
    matches, counts = search(people, filters)
    pages = max(1, -(-len(matches) // PER_PAGE))
    page = min(max(1, request.args.get("page", 1, type=int)), pages)
    shown = matches[(page - 1) * PER_PAGE:page * PER_PAGE]
    return render_template(
        "directory.html", filters=filters, groups=GROUPS, choices=choices(people, counts), sorts=SORTS,
        people=shown, found=len(matches), everyone=len(people), page=page, pages=pages,
        first=(page - 1) * PER_PAGE + 1, saved=saved, saved_total=sum(p["id"] in saved for p in people))


@bp.post("/saved/<int:profile_id>")
def toggle_saved(profile_id):
    if not g.db.execute("SELECT 1 FROM profiles WHERE id = ?", (profile_id,)).fetchone():
        abort(404)
    key = (g.user["id"], profile_id)
    removed = g.db.execute("DELETE FROM saved WHERE user_id = ? AND profile_id = ?", key).rowcount
    if not removed:
        g.db.execute("INSERT INTO saved (user_id, profile_id) VALUES (?, ?) ON CONFLICT DO NOTHING", key)
    if request.headers.get("X-CSRF-Token"):
        total = g.db.execute("SELECT COUNT(*) FROM saved JOIN profiles p ON p.id = profile_id AND p.on_site = 1 "
                             "WHERE user_id = ?", key[:1]).fetchone()[0]
        return jsonify(saved=not removed, total=total)
    return redirect(url_for("directory.index"))
