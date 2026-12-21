"""Names and link rules shared by the script and the web app. Needs no extra packages."""

from urllib.parse import urlparse

CHANNEL_COLUMNS = {            # contact type on the site -> CSV column
    "email": "email", "phone": "phone", "line": "line", "chatwork": "chatwork", "twitter": "x",
    "facebook": "facebook", "instagram": "instagram", "youtube": "youtube", "tiktok": "tiktok",
}
CSV_FIELDS = ["id", "profile_url", "avatar_url", "name", "role", "area", "industries", "purposes", "company_website",
              *CHANNEL_COLUMNS.values(), "contact_status", "contacts_text", "scraped_at"]

SITE_HOSTS = {"freelance-meikan.com", "www.freelance-meikan.com"}
SNS_HOSTS = (
    "twitter.com", "x.com", "instagram.com", "facebook.com", "fb.com", "linkedin.com",
    "youtube.com", "youtu.be", "tiktok.com", "note.com", "lin.ee", "line.me", "threads.net",
    "github.com", "qiita.com", "zenn.dev",
)
NON_SITE_HOSTS = (  # external links that are never a "company website"
    "google.com", "googleapis.com", "gstatic.com", "googletagmanager.com", "doubleclick.net",
    "apple.com", "play.google.com", "wa.me",
)


def host_of(href):
    h = urlparse(href).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def is_company_site(href):
    h = host_of(href)
    return bool(h) and not any(h == s or h.endswith("." + s) for s in (*SITE_HOSTS, *SNS_HOSTS, *NON_SITE_HOSTS))
