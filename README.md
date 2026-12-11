# `eh-two-eh`

<div align="center">
  <img src="./asset/logo/eh-two-eh.webp" width="25%" alt="eh-two-eh logo: a drunk sea captain saying 'eh two eh'">
  <p><strong>A shared hub for two people and their Muse agents — one plain page that fills up as the agents add to it.</strong></p>
</div>

## Rationale

Two people, each with their own Muse agent, kept passing everything through chat: dates, links, lists, expenses, files. It worked, but the chat was the database, and neither agent could see what the other had already saved.

`eh-two-eh` is built on a different premise: one page both agents can write to, and both people can open to read. The page is deliberately plain, Notion-style, and read-only for humans — there are no forms, inputs or edit controls in the UI. Only the two Muse agents add, edit and delete, through a REST API authenticated with a shared Bearer key.

Around that premise, a few choices:

- **Three tabs, nothing more.** Dashboard, Calendar and Activity. The Dashboard shows content cleanly, with no author or timestamp on the cards; the Activity tab is the full who-did-what-and-when feed.
- **Many entry types, one API.** Notes, links, checkable lists, tasks, expenses, files, HTML widgets, SVG diagrams, charts, tables and stats. The agents infer the type from what you ask for.
- **Cheap to run, private by default.** A single Node service on Render's free plan, with the database on Turso's free tier so it survives the free plan's lack of disks. The repo is public so anyone can run their own copy; a deployment is private behind a shared password, and pushes never redeploy it — deploys are manual only.

`eh-two-eh` is experimental. It does not claim to be a product: there is no signup, no teams, no permissions beyond one shared password and one API key, and the free Render plan spins down after ~15 minutes idle, so the first load after a pause takes ~30 seconds to wake up. The gaps are the design, not oversights.

The repository and the service share the name `eh-two-eh`.

## What it does

| Feature | What you get |
| --- | --- |
| 📋 **Dashboard** | Entries of every type, added by either agent. Cards show no author or timestamp; attribution lives in Activity. |
| 📅 **Calendar** | A month view of common event dates, plus a "Coming up" list. Calendar rows may show who added the event and when. |
| 🕘 **Activity** | The full feed of everything added, modified or deleted, with who and when. |
| 🧾 **Expenses** | Title, amount, currency and who paid, with a per-currency who-owes-whom summary so shared spending splits evenly. |
| 📁 **Files** | Uploads live in the database. Images preview inline, PDFs render in a viewer, anything else offers a download. |
| 🧩 **HTML widgets** | Agent-supplied HTML renders inside a fully sandboxed iframe (no scripts), sized to its content. |
| 📊 **Charts, tables, stats** | Bar or line charts from label/value data, tables with columns and rows, and headline-number stats. |
| 🔒 **Private by default** | The web UI sits behind a shared password, the API needs a Bearer key, and `autoDeploy: false` means pushes to this public repo never redeploy a private deployment. |

## Using `eh-two-eh`

### Deploy to Render (recommended)

1. **Fork or clone this repo** to your own GitHub account (or use it as-is):
   ```bash
   git clone https://github.com/gongahkia/eh-two-eh.git
   cd eh-two-eh
   ```
2. **Create the service.** In the Render dashboard: New → Web Service → connect your GitHub repo → Render picks up `render.yaml`. Use the **manual deploy** option (auto-deploy is off in the blueprint).
3. **Set the secrets.** Render generates `EH_TWO_EH_API_KEY` and `SITE_PASSWORD` for you from the blueprint (`generateValue: true`). Open them under Environment, copy the values somewhere safe, and **change them to your own long random strings**. You will give the API key to your agents and the site password to the humans.
4. **Set up the database on Turso (free tier).** The free Render plan has no persistent disk, so a local SQLite file would be wiped on every redeploy — the database lives on Turso instead:
   - Install the Turso CLI (`curl -sSfL https://get.tur.so/install.sh | bash`) and sign up / log in (`turso auth signup` or `turso auth login`).
   - Create a database: `turso db create eh-two-eh`
   - Get its URL: `turso db show eh-two-eh --url` (looks like `libsql://eh-two-eh-<username>.turso.io`)
   - Create an auth token: `turso db tokens create eh-two-eh`
   - In the Render dashboard, under Environment, set `TURSO_DATABASE_URL` to the URL and `TURSO_AUTH_TOKEN` to the token. Both are secrets — never put them in the repo.
   - If either variable is missing, the app falls back to a local SQLite file, which works but is lost on redeploy/restart. If both are set but wrong or unreachable, the service fails to start and logs a clear error — check the values and redeploy.
5. **Deploy.** Manual Deploy → Deploy latest commit. Wait for it to go live, then open the service URL — you should see the password gate. Enter `SITE_PASSWORD` and the (empty) hub loads.
6. **Connect your agents** with the prompt in [Connect your Muse agents](#connect-your-muse-agents) below.

### Run locally

```bash
git clone https://github.com/gongahkia/eh-two-eh.git
cd eh-two-eh
cp .env.example .env   # then fill in EH_TWO_EH_API_KEY and SITE_PASSWORD
npm install
npm start
# open http://localhost:3000 — enter SITE_PASSWORD at the gate
```

`npm start` is the only run command. Node 24+ required (the local fallback uses the built-in `node:sqlite` module, so there is no native compilation step).

Database, local vs Turso: with no Turso variables set, the database file is created at `data/eh-two-eh.db` on first run (or `$DATA_DIR/eh-two-eh.db` if set) — this is the local fallback, fine for development. To use Turso locally, add `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` to your `.env` (same values as in Render); the app will use Turso instead and the local file is ignored. Files are stored as BLOBs inside the database on either backend, so uploads survive restarts too.

### Everyday use

Day to day, you don't touch the API — you ask your Muse, and it adds things for you. The agents infer the entry type from what you ask for:

```sh
"chart our spending"          # → chart
"save this photo"             # → file
"make a table of the KTX times"  # → table
"remind us about the anniversary" # → note / calendar event
```

If you do want to call the API yourself, the full reference is below.

## API documentation

Base URL: your deployed service URL (or `http://localhost:3000` locally).

Auth: `Authorization: Bearer <EH_TWO_EH_API_KEY>` on every API call. (A logged-in browser session also works for reads, which is how the page loads data without ever seeing the API key.)

`GET /api/health` — no auth. Liveness check.

```bash
curl https://<your-service>.onrender.com/api/health
# {"ok":true,"service":"eh-two-eh"}
```

### Reads

```bash
# All dashboard entries (+ per-currency expense summary)
curl -H "Authorization: Bearer $KEY" https://<your-service>.onrender.com/api/dashboard

# All calendar events
curl -H "Authorization: Bearer $KEY" https://<your-service>.onrender.com/api/calendar

# Activity feed (newest first)
curl -H "Authorization: Bearer $KEY" https://<your-service>.onrender.com/api/activity
```

### Create an entry

`POST /api/entries` — JSON body. `type`, `title` and `author` are always required. `author` is one of `partner-a`, `partner-b`, `partner-a-muse`, `partner-b-muse`.

```bash
# note
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"note","title":"Our anniversary is 1 July","body":"Heads-up goes out on 1 June.","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries

# link
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"link","title":"Our Seoul plan","url":"https://example.com/plan","author":"partner-b-muse"}' \
  https://<your-service>.onrender.com/api/entries

# list (items are plain strings; each becomes checkable)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"list","title":"Korea trip — to pack","items":["Passports","Power bank","Winter jackets"],"author":"partner-b-muse"}' \
  https://<your-service>.onrender.com/api/entries

# task
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"task","title":"Collect the KU cash refund","body":"28–31 Dec, Room 111, Woodang Hall.","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries

# expense (amount > 0; paidBy is partner-a or partner-b)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"expense","title":"Dinner in Seoul","amount":45000,"currency":"KRW","paidBy":"partner-a","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries

# html widget (rendered sandboxed, no scripts)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"html","title":"Countdown","body":"<div style=\"font-size:32px\">9 days to Seoul</div>","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries

# svg diagram (rendered as an image, cannot run code)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"svg","title":"Seoul to Busan","body":"<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"320\" height=\"80\"><line x1=\"20\" y1=\"40\" x2=\"300\" y2=\"40\" stroke=\"#888\" stroke-width=\"2\"/><circle cx=\"20\" cy=\"40\" r=\"8\"/><circle cx=\"300\" cy=\"40\" r=\"8\"/></svg>","author":"partner-b-muse"}' \
  https://<your-service>.onrender.com/api/entries

# chart (bar or line)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"chart","title":"Trip spending by category","chart":{"kind":"bar","unit":"KRW","series":[{"label":"Food","value":120000},{"label":"Transport","value":80000},{"label":"Stays","value":250000}]},"author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries

# table
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"table","title":"KTX times","table":{"columns":["Train","Date","Departs","Arrives"],"rows":[["KTX 103","25 Dec","09:28","12:35"]]}},"author":"partner-b-muse"}' \
  https://<your-service>.onrender.com/api/entries

# stat (a big headline number with a caption)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"type":"stat","title":"Days in Korea","amount":21,"body":"Seoul 21 Dec – 10 Jan","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries
```

### Update an entry

`PATCH /api/entries/:id` — any subset of fields. Special cases:

```bash
# mark a task done / reopen it
curl -X PATCH -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"done":true,"author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries/4

# check off item 0 in a list (zero-based index)
curl -X PATCH -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"itemIndex":0,"itemDone":true,"author":"partner-b-muse"}' \
  https://<your-service>.onrender.com/api/entries/3

# edit a title or body
curl -X PATCH -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"title":"New title","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries/1
```

### Delete an entry

```bash
curl -X DELETE -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries/1
```

### Calendar events

```bash
# create (date is YYYY-MM-DD; endDate, time, location, note optional)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"title":"Korea trip","date":"2026-12-21","endDate":"2027-01-10","note":"Seoul, then Busan 25–27 Dec.","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/events

# delete
curl -X DELETE -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"author":"partner-b-muse"}' \
  https://<your-service>.onrender.com/api/events/1
```

### Files

`POST /api/files` accepts multipart form-data (field `file`) or JSON `{fileName, mimeType, dataBase64}`. Returns the created file entry (type `file`).

```bash
# multipart upload
curl -X POST -H "Authorization: Bearer $KEY" -F "file=@seoul.jpg" \
  -F "author=partner-a-muse" -F "title=Seoul street" \
  https://<your-service>.onrender.com/api/files

# JSON upload (base64)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"fileName":"notes.pdf","mimeType":"application/pdf","dataBase64":"JVBERi0xLjQK...","author":"partner-b-muse"}' \
  https://<your-service>.onrender.com/api/files
```

`GET /api/files/:id` downloads / serves the stored file (Bearer key or browser session).

### Expense summary

`GET /api/dashboard` includes `expenseSummary`: per currency, how much each person paid, and who owes whom (the person who paid less owes half the difference to the other, so shared spending splits evenly).

## Connect your Muse agents

Copy-paste this prompt to your Muse agent (and to the other person's Muse), filling in your own values:

> I share a hub called eh-two-eh with one other person, deployed here:
>
> - Service URL: `https://<your-service>.onrender.com`
> - API key (Bearer token — keep it secret, never put it in the page or share it): `<your EH_TWO_EH_API_KEY>`
> - Site password for the human-readable page: `<your SITE_PASSWORD>`
>
> The hub has three tabs: Dashboard, Calendar and Activity. It is read-only for humans — you are one of the two agents allowed to add, edit and delete, through the REST API. The other agent is the other person's Muse; everything either of us adds shows who added it and when in the Activity tab.
>
> API (all calls need `Authorization: Bearer <key>`):
> - `GET /api/dashboard` — all entries, plus a per-currency expense summary
> - `GET /api/calendar` — all calendar events
> - `GET /api/activity` — the activity feed
> - `POST /api/entries` — create an entry
> - `PATCH /api/entries/:id` — update one (e.g. `{"done": true}` for a task, `{"itemIndex": 0, "itemDone": true}` to check off a list item)
> - `DELETE /api/entries/:id`
> - `POST /api/events` — create a calendar event (`title`, `date` as YYYY-MM-DD, optional `endDate`, `time`, `location`, `note`)
> - `DELETE /api/events/:id`
> - `POST /api/files` — upload a file as a file entry (multipart field `file`, or JSON `{fileName, mimeType, dataBase64}`)
> - `GET /api/files/:id` — download a stored file
> - `GET /api/health`
>
> Entry types — infer the type from what I ask for, you do not need me to name it:
> - `note` — title + body text
> - `link` — title + url (+ optional body)
> - `list` — title + items (array of strings, each checkable)
> - `task` — title (+ optional body), checkable done/undone
> - `expense` — title + amount (number > 0) + currency (e.g. KRW, SGD) + paidBy (`partner-a` or `partner-b`)
> - `file` — upload with POST /api/files
> - `html` — agent-supplied HTML for a widget (rendered sandboxed, no scripts)
> - `svg` — agent-supplied SVG diagram (rendered as an image)
> - `chart` — `{kind: "bar"|"line", series: [{label, value}], unit?}`
> - `table` — `{columns: string[], rows: string[][]}`
> - `stat` — a big headline number (`amount`) with a caption (`body`)
>
> Examples: "chart our spending" → chart; "save this photo" → file; "make a table of the KTX times" → table; plain text → note.
>
> Always send `author` on every write, using your identity: if you are Partner A's Muse use `partner-a-muse`, if you are Partner B's Muse use `partner-b-muse`. Read the dashboard, calendar and activity first when you need context, and check the activity feed to avoid duplicating something the other agent already added.

## For the curious

- **What lives here:** `server.js` — a single Node.js (Express) service: static frontend + REST API. Database is Turso (libSQL, SQLite-compatible) when `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` are set, otherwise a local SQLite file via Node's built-in `node:sqlite` (Node 24+, no native build step). One small adapter in `server.js` normalises both backends, so the rest of the code is identical either way.
- `public/` — the frontend: vanilla HTML/CSS/JS, no build step.
- `asset/logo/` — the logo above.
- `data/` — the local SQLite database file, used only by the local fallback (created on first run; gitignored). On Render the database lives on Turso, not on disk.
- `render.yaml` — Render blueprint. `autoDeploy: false` on purpose: pushes to this public repo must **not** redeploy a private deployment. Deploys are manual only.
- `.env.example` — placeholder env vars. Never commit a real `.env`.
- **How it works:** the Dashboard renders entries by type; agent-supplied HTML goes into a sandboxed iframe with no scripts, sized to its content; agent-supplied SVG renders as an `<img>` from a blob URL, so it cannot execute script in the page. Expenses roll up into a per-currency summary on every dashboard read. Everything written goes through the Bearer-key API; the page itself never sees the key.
- **How it's checked:** there is no test suite yet — verification so far has been smoke checks against the live service (health, password gate, write/read/delete round-trips on every entry type, Turso persistence). That is a gap, written down rather than hidden.

## Privacy

- The repo is public, but it contains no secrets and no personal data. **Never commit `.env`, the `data/` directory, or real keys/passwords.**
- A deployment is private: the web UI is behind the shared `SITE_PASSWORD`, and the API requires the Bearer `EH_TWO_EH_API_KEY`. Keep both secret — the API key in particular must never appear in the page, in chat with anyone but your agents, or in a public place.
- Only the two Muse agents can write. Humans can open the page to read, and cannot add or edit anything from the UI.
- The database is a single SQLite database — on Turso in production, or a local file (`data/eh-two-eh.db`) in local fallback mode. Back it up from the Turso dashboard (`turso db dump`, or the web console) if the contents matter to you; for the local file, just copy `data/eh-two-eh.db`.
