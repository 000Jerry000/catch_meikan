"""Run with: python -m unittest discover tests

Set TEST_DATABASE_URL to an empty Postgres database to run the same tests there. It is wiped every time.
"""

import io
import os
import re
import tempfile
import unittest
from unittest import mock

from webapp import admin, auth, create_app, db, directory, worker

PASSWORD = "correct horse battery"


def person(pid, **values):
    row = {c: "" for c in db.PROFILE_COLUMNS}
    return {**row, "id": pid, "name": f"Person {pid}", "role": "エンジニア: PMO", "area": "東京都",
            "profile_url": f"https://freelance-meikan.com/freelance/{pid}", "scraped_at": "2026-12-17T10:00:00", **values}


class WebTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cloud = os.environ.get("TEST_DATABASE_URL", "")
        patch = mock.patch.dict(os.environ, MEIKAN_DATA=folder.name, DATABASE_URL=self.cloud)
        patch.start()
        self.addCleanup(patch.stop)
        self.db = db.connect()
        self.addCleanup(self.db.close)
        if self.cloud:
            self.db.execute("DROP SCHEMA public CASCADE")
            self.db.execute("CREATE SCHEMA public")
        db.init()
        self.app = create_app()
        auth.create_user(self.db, "Admin", "admin@example.com", PASSWORD, is_admin=True)
        launch = mock.patch.object(admin, "launch")
        self.launch = launch.start()
        self.addCleanup(launch.stop)

    def post(self, client, url, **data):
        page = client.get("/login", follow_redirects=True).get_data(as_text=True)
        token = re.search(r'name="csrf" content="([^"]+)"', page)[1]
        return client.post(url, data={"csrf": token, **data})

    def login(self, email, password=PASSWORD):
        client = self.app.test_client()
        return client, self.post(client, "/login", email=email, password=password)

    def register(self, email="new@example.com"):
        return self.post(self.app.test_client(), "/register", name="New", email=email, password=PASSWORD, password2=PASSWORD)

    def user_id(self, email="new@example.com"):
        return self.db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()["id"]

    def member(self):
        self.register()
        self.db.execute("UPDATE users SET status = 'active' WHERE email = 'new@example.com'")
        return self.login("new@example.com")[0]


class Access(WebTest):
    def test_every_page_needs_login(self):
        client = self.app.test_client()
        for rule in self.app.url_map.iter_rules():
            if "GET" in rule.methods and rule.endpoint not in auth.PUBLIC:
                response = client.get(rule.rule)
                self.assertEqual((response.status_code, response.location), (302, "/login"), rule.rule)

    def test_new_user_waits_for_approval(self):
        self.assertEqual(self.register().status_code, 302)
        client, response = self.login("new@example.com")
        self.assertEqual(response.status_code, 403)
        self.assertIn("waiting for approval", response.get_data(as_text=True))
        self.assertEqual(client.get("/").status_code, 302)

        boss, _ = self.login("admin@example.com")
        self.post(boss, f"/admin/users/{self.user_id()}/approve")
        client, response = self.login("new@example.com")
        self.assertEqual(client.get("/").status_code, 200)

    def test_members_cannot_open_or_use_admin_pages(self):
        client = self.member()
        for url in ("/admin/users", "/admin/data", "/admin/data/status", "/admin/data/export"):
            self.assertEqual(client.get(url).status_code, 403, url)
        for url in (f"/admin/users/{self.user_id()}/approve", "/admin/data/start", "/admin/data/stop", "/admin/data/import"):
            self.assertEqual(self.post(client, url, mode="all").status_code, 403, url)
        self.launch.assert_not_called()

    def test_suspending_ends_the_session_at_once(self):
        client = self.member()
        self.assertEqual(client.get("/").status_code, 200)
        boss, _ = self.login("admin@example.com")
        self.post(boss, f"/admin/users/{self.user_id()}/suspend")
        self.assertEqual(client.get("/").status_code, 302)
        self.assertEqual(self.login("new@example.com")[1].status_code, 403)

    def test_new_password_ends_old_sessions(self):
        client = self.member()
        auth.set_password(self.db, "new@example.com", "another long password")
        self.assertEqual(client.get("/").status_code, 302)
        self.assertEqual(self.login("new@example.com")[1].status_code, 401)

    def test_admin_account_cannot_be_changed_on_the_web(self):
        boss, _ = self.login("admin@example.com")
        for action in ("suspend", "delete"):
            self.assertEqual(self.post(boss, f"/admin/users/{self.user_id('admin@example.com')}/{action}").status_code, 403)

    def test_registering_cannot_grant_rights_or_reveal_accounts(self):
        form = dict(name="X", password=PASSWORD, password2=PASSWORD, is_admin="1", status="active")
        taken = self.post(self.app.test_client(), "/register", email="admin@example.com", **form)
        fresh = self.post(self.app.test_client(), "/register", email="x@example.com", **form)
        self.assertEqual((taken.status_code, taken.location), (fresh.status_code, fresh.location))
        user = self.db.execute("SELECT * FROM users WHERE email = 'x@example.com'").fetchone()
        self.assertEqual((user["is_admin"], user["status"]), (0, "pending"))

    def test_posts_need_the_csrf_token(self):
        boss, _ = self.login("admin@example.com")
        self.assertEqual(boss.post("/admin/data/start", data={"mode": "new"}).status_code, 400)
        self.assertEqual(self.app.test_client().post("/login", data={"email": "admin@example.com", "password": PASSWORD}).status_code, 400)

    def test_repeated_wrong_passwords_are_blocked(self):
        codes = [self.login("admin@example.com", "wrong password")[1].status_code for _ in range(6)]
        self.assertEqual(codes, [401] * 5 + [429])
        self.assertEqual(self.login("admin@example.com")[1].status_code, 429)


class Directory(WebTest):
    def setUp(self):
        super().setUp()
        for row in (person(1, purposes="SEO対策 | 翻訳", email="one@example.com", industries="金融: 銀行 / 証券"),
                    person(2, role="エンジニア: プログラマー", area="大阪府", purposes="翻訳", phone="090-1111-2222"),
                    person(3, role="デザイナー: Webデザイナー", purposes="SEO対策", email="three@example.com", phone="0312345678"),
                    person(4, role="セールス", area="北海道", contact_status="not published")):
            db.save_profiles(self.db, [row])
        self.client = self.member()

    def found(self, query):
        page = self.client.get(f"/?{query}").get_data(as_text=True)
        return [int(i) for i in re.findall(r'form id="save-(\d+)"', page)]

    def test_filters(self):
        for query, expected in {
            "": [4, 3, 2, 1], "role=エンジニア": [2, 1], "role=エンジニア&role=エンジニア: PMO": [1],
            "role=エンジニア&role=セールス": [4, 2, 1], "service=SEO対策&service=翻訳": [3, 2, 1],
            "service=翻訳&area=東京都": [1], "has=email&has=phone": [3], "industry=金融": [1], "q=ｏｎｅ＠example": [1],
            "q=person 大阪": [2], "q=%25": [], "area=沖縄県": [], "sort=area": [4, 1, 3, 2], "sort=contacts": [3, 1, 2, 4],
        }.items():
            self.assertEqual(self.found(query), expected, query)

    def test_counts_show_what_a_choice_would_give(self):
        people = directory.load_people(self.db)
        _, counts = directory.search(people, directory.Filters(self.args("area=東京都")))
        self.assertEqual(counts["role"], {"エンジニア": 1, "エンジニア: PMO": 1, "デザイナー": 1, "デザイナー: Webデザイナー": 1})
        self.assertEqual(counts["area"], {"東京都": 2, "大阪府": 1, "北海道": 1})

    def args(self, query):
        with self.app.test_request_context(f"/?{query}") as context:
            return context.request.args

    def test_saved_people_are_private(self):
        self.post(self.client, "/saved/2")
        self.assertEqual(self.found("saved=1"), [2])
        boss, _ = self.login("admin@example.com")
        self.assertIn("Nobody matches", boss.get("/?saved=1").get_data(as_text=True))
        self.post(self.client, "/saved/2")
        self.assertEqual(self.found("saved=1"), [])

    def test_profile_text_cannot_inject_code(self):
        db.save_profiles(self.db, [person(9, name="<script>x</script>", line="javascript:alert(1)", company_website="javascript:alert(2)")])
        page = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("<script>x", page)
        self.assertNotIn('href="javascript', page)


class Data(WebTest):
    def test_import_and_export(self):
        db.save_profiles(self.db, [person(1, avatar_url="https://freelance-meikan.com/a.jpg")])
        db.save_profiles(self.db, [person(2, name="Newer", scraped_at="2027-01-01T00:00:00")])
        rows = [person(1, name="=Renamed", industries="金融: 銀行 ; サービス: 人材", youtube="https://www.instagram.com/someone/"),
                person(2, name="Older"), person(3, chatwork="https://example.co.jp/")]
        out = io.StringIO()
        writer = db.csv.DictWriter(out, db.PROFILE_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
        self.assertEqual(db.import_csv(self.db, "\ufeff" + out.getvalue()), (2, 1))
        one, two, three = self.db.execute("SELECT * FROM profiles ORDER BY id").fetchall()
        self.assertEqual((one["name"], one["industries"], one["instagram"], one["youtube"], one["avatar_url"]),
                         ("=Renamed", "金融: 銀行 | サービス: 人材", "https://www.instagram.com/someone/", "", "https://freelance-meikan.com/a.jpg"))
        self.assertEqual(two["name"], "Newer")
        self.assertEqual((three["company_website"], three["chatwork"]), ("https://example.co.jp/", ""))
        self.assertEqual(db.import_csv(self.db, db.export_csv(self.db)), (3, 0))

    def test_bad_files_change_nothing(self):
        for text in ("", "a,b\n1,2\n", "id,name,role,scraped_at\n1,A,B,C\n2,A\n", "id,name,role,scraped_at\nx,A,B,C\n"):
            with self.assertRaises(ValueError):
                db.import_csv(self.db, text)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM profiles").fetchone()[0], 0)

    def test_only_one_job_at_a_time(self):
        boss, _ = self.login("admin@example.com")
        self.post(boss, "/admin/data/start", mode="ids", ids="176, https://freelance-meikan.com/freelance/1143 4815、5 x77")
        self.post(boss, "/admin/data/start", mode="all")
        self.assertEqual(self.launch.call_count, 0 if self.cloud else 1)
        self.assertEqual(self.db.execute("SELECT mode, ids FROM jobs").fetchall()[0][1], "176 1143 4815 5")

    @unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "only with a cloud database")
    def test_cloud_jobs_wait_for_the_worker(self):
        boss, _ = self.login("admin@example.com")
        self.post(boss, "/admin/data/start", mode="new")
        self.assertIn("Not connected", boss.get("/admin/data").get_data(as_text=True))
        self.post(boss, "/admin/data/stop")
        self.assertIsNone(worker.next_job())
        self.post(boss, "/admin/data/start", mode="new")
        job = self.db.execute("SELECT state FROM jobs WHERE id = ?", (worker.next_job(),)).fetchone()
        self.assertEqual(job["state"], "running")
        self.assertIsNone(worker.next_job())
        self.assertIn("Connected", boss.get("/admin/data").get_data(as_text=True))

    def test_dead_job_is_closed(self):
        boss, _ = self.login("admin@example.com")
        self.post(boss, "/admin/data/start", mode="new")
        self.db.execute("UPDATE jobs SET state = 'running', heartbeat_at = '2020-01-01T00:00:00'")
        self.assertIn("ended unexpectedly", boss.get("/admin/data").get_data(as_text=True))
        self.post(boss, "/admin/data/start", mode="new")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 2)


if __name__ == "__main__":
    unittest.main()
