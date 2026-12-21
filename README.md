# catch_meikan

Exports freelancer profiles from freelance-meikan.com to `freelancers.csv`.
Self-introductions and work history are not collected.

The web app (`webapp/`) puts those profiles behind a login, with filters for approved users and
user management and data gathering for the administrator.

## Web app

Set up once:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements-local.txt && playwright install chromium
python manage.py create-admin              # asks for name, email and password
python manage.py import freelancers.csv    # optional: load profiles gathered earlier
```

Start it with `python manage.py serve`, then open http://127.0.0.1:8000. Ctrl+C stops it.

| Page | Who | What |
|---|---|---|
| `/` | approved users | search, filter, sort and save people |
| `/admin/users` | administrator | approve, decline, suspend, restore and delete accounts |
| `/admin/data` | administrator | Meikan login, gathering jobs with live progress, CSV import and download |

- New people sign up at `/register` and cannot log in until the administrator approves them.
- Filters: choices inside one group widen the result, different groups narrow it. Under
  "Contact available", a person must have everything that is ticked.
- "Get new people" reads the whole list on Meikan, opens only people who are not in the directory yet,
  and hides those who have left. "Update everyone" opens every profile again.
- "Log in to Meikan" opens a Chrome window on the computer that runs the server, so that computer needs a screen.
- A forgotten password, also the administrator's: `python manage.py set-password EMAIL`.
- Everything is stored in `data/` (not in git). Back up that folder, and keep it private.
- `python manage.py serve --host 0.0.0.0` lets other computers on your network connect. Never expose
  that to the internet directly: put it behind an HTTPS reverse proxy such as Caddy and add `--https`.
- Tests: `python -m unittest discover tests`, also on Postgres with `TEST_DATABASE_URL` set to an empty database

## Putting the web app online with Vercel

Vercel runs the website. It cannot run the gathering, which needs a browser and hours of time, so that
stays on your computer:

| Part | Where |
|---|---|
| Website | Vercel (`app.py`, `vercel.json`) |
| Accounts and profiles | a Neon Postgres database, created from the Vercel dashboard |
| Gathering | your computer, with `python manage.py --cloud worker`; jobs are started on the website |

1. **Push the code.** Vercel publishes the `main` branch: `git switch main && git merge meikan-exporter && git push`
2. **Create the project.** Vercel dashboard > Add New > Project > import the GitHub repository. Keep the detected
   settings. Add one environment variable, `SECRET_KEY`, with the output of
   `python -c "import secrets; print(secrets.token_hex(32))"`. Press Deploy. The page shows an error until step 3 is done.
3. **Create the database.** In the project: Storage > Create Database > Neon, region Washington, D.C. (US East), and
   connect it to the project. This adds `DATABASE_URL`. Then Deployments > latest > Redeploy.
4. **Connect your computer.** Create the file `.env.cloud` in this folder (git ignores it) with the database address:
   `DATABASE_URL=postgresql://...`
5. **Fill the database.**
   ```bash
   source .venv/bin/activate
   pip install -r requirements-local.txt
   python manage.py --cloud create-admin
   python manage.py --cloud import freelancers.csv
   ```
6. **Gather** when you want to: run `python manage.py --cloud worker`, then start a job on the Data gathering page.

- Stop the worker when you are not gathering. While it runs, the database cannot go to sleep, which uses up the free plan.
- `vercel.json` sets the region to `iad1` (Washington, D.C.). Keep the website and the database in the same region.
- `SECRET_KEY` and `.env.cloud` are secrets. Changing `SECRET_KEY` logs everybody out.
- A later `git push` to `main` updates the website. Preview deployments use the same database if it is connected to them.

## Gathering without the web app

There are two ways to run it. They follow the same rules and write the same CSV columns, but each
keeps its own progress, so use one of them for a full run.

- **Chrome extension** (`extension/`): runs in your normal Chrome, with your normal login.
- **Python script** (`scraper.py`): runs in its own Chrome window.

## Chrome extension

Install (once, Chrome 116 or newer):

1. Open `chrome://extensions` and turn on **Developer mode** (top right).
2. Press **Load unpacked** and choose the `extension` folder.
3. Pin **Meikan Exporter** from the puzzle-piece menu.

Use:

1. Log in to freelance-meikan.com as usual.
2. Click the Meikan Exporter icon to open the side panel.
3. Optional: open **Quick test**, enter profile numbers or links, and press **Run test**.
4. Press **Start**. The work happens in one background tab; leave that tab open.
5. Press **Download CSV** at any time, also before it has finished.

- **Pause** and **Continue** work at any time. After closing Chrome, open the panel and press **Continue**.
- It stops by itself in the same cases as the Python script.
- Results are kept inside the extension. Removing the extension deletes them, so download the CSV first.
- After changing the code, press the reload icon on the extension's card in `chrome://extensions`.

## Python script: setup (once)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-local.txt
.venv/bin/playwright install chromium
```

## Python script: usage

```bash
.venv/bin/python scraper.py login             # Chrome opens: log in by hand, then press Enter
.venv/bin/python scraper.py run --ids 1 4 5   # quick test, writes freelancers_test.csv
.venv/bin/python scraper.py run               # full run
```

The full run:

1. reads the list behind every 目的で探す item on `/freelance`, plus the unfiltered list, into `listings.json`;
2. opens each person once, even if they are listed under several purposes;
3. presses 連絡先を表示 and writes the row to `freelancers.csv`.

- Stop with Ctrl+C at any time; the next `run` continues where it left off.
- It stops by itself if the login expires, the site refuses a request (HTTP 401/403/429), or 5 profiles fail in a row.
- A profile whose contacts did not load is not saved, so the next `run` retries it.
- `--refresh-ids` reads all the lists again. `--headless` hides the browser window.
- `recon` saves a few sample pages to `./recon/` for debugging.

## CSV columns

| Column | Content |
|---|---|
| `id`, `profile_url`, `name`, `role` | the person |
| `avatar_url` | link to the profile photo; empty if the person has none |
| `area` | 活動エリア |
| `industries` | 得意業界, as `category: type / type`, e.g. `IT・メディア: IT / 広告` |
| `purposes` | every 目的で探す item they are listed under |
| `company_website` | link in 会社情報, or a website listed in 連絡先 |
| `email`, `phone`, `line`, `chatwork`, `x`, `facebook`, `instagram`, `youtube`, `tiktok` | contacts, one column each; empty if the person did not enter it |
| `contact_status` | `shown`, `not published` (the person hides them) or `locked` (the site does not show them to this account) |
| `contacts_text` | all contact rows as plain text |
| `scraped_at` | when the row was saved |

Several values in one field are separated by ` | `.
