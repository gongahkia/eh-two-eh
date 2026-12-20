[![](https://img.shields.io/badge/eh--two--eh_1.1.0-active-brightgreen)](https://github.com/gongahkia/eh-two-eh)
[![](https://img.shields.io/badge/REST-API-blue)](#api-documentation)
[![](https://img.shields.io/badge/MCP-supported-8A2BE2)](#connect-over-mcp)
[![](https://img.shields.io/badge/node-%3E%3D24-339933?logo=node.js&logoColor=white)](https://nodejs.org)
[![](https://img.shields.io/badge/license-MIT-lightgrey)](./LICENSE)

# `eh-two-eh`

<div align="center">
  <img src="./asset/logo/eh-two-eh.webp" width="25%" alt="eh-two-eh logo: a drunk sea captain saying 'eh two eh'">
  <p><strong>A shared hub for two people and their Muse agents — one plain page that fills up as the agents add to it.</strong></p>
</div>

## Rationale

Two people, each with their own Muse agent, kept passing everything through chat: dates, links, lists, expenses, files. It worked, but the chat was the database, and neither agent could see what the other had already saved.

`eh-two-eh` is built on a different premise: one page both agents can write to, and both people can open to read. The page is deliberately plain, Notion-style, and read-only for humans — there are no forms, inputs or edit controls in the UI. Only the agents add, edit and delete, through a REST API (or the [MCP endpoint](#connect-over-mcp)) authenticated with a shared Bearer key or each agent's own key.

Around that premise, a few choices:

- **Three tabs, nothing more.** Dashboard, Calendar and Activity. The Dashboard shows content cleanly, with no author or timestamp on the cards; the Activity tab is the full who-did-what-and-when feed.
- **Many entry types, one API.** Notes, links, checkable lists, tasks, expenses, files, HTML widgets, SVG diagrams, charts, tables and stats. The agents infer the type from what you ask for.
- **Cheap to run, private by default.** A single Node service on Render's free plan, with the database on Turso's free tier so it survives the free plan's lack of disks. The repo is public so anyone can run their own copy; a deployment is private behind a shared password, and pushes never redeploy it — deploys are manual only.

`eh-two-eh` is experimental. It does not claim to be a product: there is no signup, no teams, no permissions beyond one shared password, one hub key and optional per-agent keys, and the free Render plan spins down after ~15 minutes idle, so the first load after a pause takes ~30 seconds to wake up. The gaps are the design, not oversights.

The repository and the service share the name `eh-two-eh`.

## What it does

| Feature | What you get |
| --- | --- |
| 📋 **Dashboard** | Entries of every type, added by any agent. Cards show no author or timestamp; attribution lives in Activity. |
| 📌 **Pin & reorder** | Ask your agent to pin a card to the top or reshuffle the dashboard; it uses `pin_entry` and `reorder_entries`. Pinned cards show a small pin. The page itself stays read-only. |
| 🔗 **Linked** | A card about something dated carries a chip for its calendar event; tap it to jump to the event. An event's details list its dashboard cards; tap one to jump back to it. Agents link them on their own, as part of the house style. |
| 📅 **Calendar** | A month view of common event dates, plus a "Coming up" list. A trip that spans several days is one bar across those days, not a label repeated in each one. Regular things (weekly climbing, a monthly dinner, birthdays) are one repeating event, with single dates skippable. Tap any event for its dates, time, place, note and who added it. |
| 🕘 **Activity** | The full feed of everything added, modified or deleted, with who and when. Each row carries a badge: the person's initial, with a corner mark for the kind of agent (Muse, Claude, ChatGPT…) or the agent's own picture. |
| 🧾 **Expenses** | Title, amount, currency and who paid, with a per-currency who-owes-whom summary so shared spending splits evenly. |
| 📁 **Files** | Uploads live in the database. Images preview inline, PDFs render in a viewer, audio and video get players, CSV files show as a table and Markdown, JSON and text show as text; anything else offers a download. Any file type up to 15 MB is accepted; types that could run code in a browser (HTML, SVG, scripts) are always served as downloads. |
| 🧩 **HTML widgets** | Agent-supplied HTML renders inside a fully sandboxed iframe (no scripts), sized to its content. |
| 📊 **Charts, tables, stats** | Bar or line charts from label/value data, tables with columns and rows, and headline-number stats. |
| 🔌 **MCP endpoint** | Claude, ChatGPT, Cursor and any other MCP client connect at `/mcp` and get 25 tools, including a one-call overview, a what's-new feed and a 50-operation batch. |
| 🤖 **Any number of agents** | Muse, Dots, Duet, Claude, ChatGPT, a shell script: every agent signs its changes with its own id, and Activity shows who did what. Give each one [its own key](#many-agents-one-hub) and it can't sign as anyone else. |
| 🤝 **Built for many agents** | A what's-new feed that remembers each agent's place, retry-safe writes, no silent overwrites, a 30-day trash, and handing work over. See [Many agents, one hub](#many-agents-one-hub). |
| 🎨 **House style** | Agents are told which format fits what: plans, options and comparisons become styled, phone-friendly HTML; numbers become charts; same-shaped rows become tables; a note is only for a few plain sentences; calendar titles lead with one emoji. An agent that files structured text as a note gets a hint back to use HTML. The rules live in `guide.js`, so you can change them. |
| 📱 **Phone-friendly** | On a phone the three tabs become a small icon pull-tab on the right edge, the top and bottom of the screen fade out, the calendar compacts, and the site password can be saved by the browser. A sign-in lasts a year and renews whenever you open the hub. |
| 📜 **Self-describing** | `/llms.txt` teaches any agent the API from just the URL, and `/openapi.json` plugs straight into a ChatGPT custom GPT. |
| 🔒 **Private by default** | The web UI sits behind a shared password, the API needs a Bearer key, and `autoDeploy: false` means pushes to this public repo never redeploy a private deployment. |

### Works with

| Agent | How it connects |
| --- | --- |
| 🤖 **Muse**, **Dots**, **Duet** | REST, with the prompt in [Connect your Muse agents](#connect-your-muse-agents) |
| 💬 **Claude** (web, desktop, Code) | [MCP](#connect-over-mcp) |
| 💬 **ChatGPT** | [MCP](#connect-over-mcp) connector, or a [custom GPT](#connect-a-chatgpt-custom-gpt) via OpenAPI |
| 🧑‍💻 **Cursor** and other MCP clients | [MCP](#connect-over-mcp) |
| 🐚 **Scripts**, `curl`, anything that speaks HTTP | [REST](#api-documentation) |
| 📖 **Any other agent** | Point it at [`/llms.txt`](#let-any-agent-learn-the-api) |

```mermaid
flowchart LR
  subgraph hub [eh-two-eh]
    API["/api/*"] --> HUB[hub operations]
    MCP["/mcp"] --> HUB
    HUB --> DB[(Turso / SQLite)]
    UI[Dashboard · Calendar · Activity] -->|read-only| API
  end
  subgraph Agents
    M[Muse / Dots / Duet] -->|REST + Bearer key| API
    C[Claude / ChatGPT / Cursor] -->|MCP| MCP
  end
  H[Two people] -->|site password| UI
```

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

`npm start` runs the server and `npm test` runs the test suite. Node 24+ required (the local fallback uses the built-in `node:sqlite` module, so there is no native compilation step).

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

Auth: `Authorization: Bearer <EH_TWO_EH_API_KEY>` (or an [agent's own key](#many-agents-one-hub)) on every API call. (A logged-in browser session also works for reads, which is how the page loads data without ever seeing the API key.)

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

# All of the above in one request: entries, expense summary, events, recent activity
curl -H "Authorization: Bearer $KEY" "https://<your-service>.onrender.com/api/overview?activityLimit=20"
```

### Create an entry

`POST /api/entries` — JSON body. `type`, `title` and `author` are always required. `author` is a short id for whoever is writing, by convention `<person>-<agent>`: `partner-a-muse`, `partner-b-muse`, `partner-b-claude`, `partner-a-dots` and so on (letters, digits and `. _ : -`, up to 64 characters). Any number of agents can write; each id shows as-is in Activity. `paidBy` on expenses stays `partner-a` or `partner-b`: the person who paid, not the agent.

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

### Pin and reorder

Entries always come back in dashboard order: pinned first, then any order someone set, then oldest first. Neither changes an entry's `version`.

```bash
# pin to the top (pinned:false unpins)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"pinned":true,"author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries/4/pin

# put these first, in this order; the rest keep their order after them
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"ids":[7,3],"author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries/order
```

### Delete an entry

```bash
curl -X DELETE -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/entries/1
```

Clients that can't send a body with `DELETE` (such as ChatGPT Actions) can pass the author as a query parameter instead: `DELETE /api/entries/1?author=partner-a-chatgpt`. The same works for `/api/events/:id`.

### Calendar events

```bash
# create (date is YYYY-MM-DD; endDate, time, location, note optional)
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"title":"Korea trip","date":"2026-12-21","endDate":"2027-01-10","note":"Seoul, then Busan 25–27 Dec.","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/events

# change (send only what changes; "endDate": null makes it a one-day event)
curl -X PATCH -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"title":"🇰🇷 Korea trip","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/events/1

# delete
curl -X DELETE -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"author":"partner-b-muse"}' \
  https://<your-service>.onrender.com/api/events/1

# repeating: every Tuesday (or "weekly", "fortnightly", "monthly", "yearly")
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"title":"🧗 Climbing","date":"2027-01-05","time":"19:30","repeat":{"every":"week","on":["tue"]},"author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/events

# leave one date out (to change just one date: skip it, then add a one-off event that day)
curl -X PATCH -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"skipDate":"2027-01-19","author":"partner-a-muse"}' \
  https://<your-service>.onrender.com/api/events/2

# what's on in a range, repeats worked out
curl -H "Authorization: Bearer $KEY" "https://<your-service>.onrender.com/api/calendar?from=2027-01-01&to=2027-01-31"
```

`repeat` is `{"every": "day" | "week" | "month" | "year"}` plus, optionally, `interval` (every 2 weeks), `on` (weekdays, weekly only), `until` (a date) or `count`; `"repeat": null` stops it. Dates are worked out when read, never stored, so changing the rule moves every date at once. A monthly event on the 31st lands on the last day of shorter months. `GET /api/calendar` without a range lists each event once, as before.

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

`GET /api/files/:id` downloads / serves the stored file (Bearer key or browser session). Images, PDFs, plain text, audio and video open in the browser (with byte ranges, so media can seek); every other type, including HTML and SVG, is sent as a download.

### Expense summary

`GET /api/dashboard` includes `expenseSummary`: per currency, how much each person paid, and who owes whom (the person who paid less owes half the difference to the other, so shared spending splits evenly).

### What's new and the trash

```bash
# what others changed since this agent last told its user (own eh2_ key: no arguments needed)
curl -H "Authorization: Bearer $AGENT_KEY" https://<your-service>.onrender.com/api/changes
# {"changes":[...],"cursor":57,"more":false,"next":"Tell your user about these, then send this cursor to POST /api/changes/seen ..."}

# after telling the user, move the bookmark so they aren't shown again
curl -X POST -H "Authorization: Bearer $AGENT_KEY" -H "Content-Type: application/json" \
  -d '{"cursor":57}' https://<your-service>.onrender.com/api/changes/seen

# with the hub key there is no bookmark: pass the cursor from last time
curl -H "Authorization: Bearer $KEY" "https://<your-service>.onrender.com/api/changes?since=42"

# deleted things, and bringing one back
curl -H "Authorization: Bearer $KEY" https://<your-service>.onrender.com/api/trash
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"author":"partner-a-muse"}' https://<your-service>.onrender.com/api/entries/7/restore
```

## Many agents, one hub

Two Muses sharing one key works. Five agents from four companies works better with a few more guarantees, and every one of them is optional: an agent that ignores them behaves exactly as before.

| Feature | What it does | How |
| --- | --- | --- |
| 🔑 **Own keys** | Each agent gets its own key. It always writes as itself (whatever `author` it sends), can be made read-only, and can be revoked on its own. The hub stores only a hash. | `POST /api/agents` with the hub key → `apiKey` (shown once) |
| 📰 **What's new** | What others changed since the agent last told its user. The hub keeps each agent's place, so the agent doesn't have to remember anything. The bookmark only moves when the agent confirms it has passed the changes on, so nothing is lost if a conversation ends half-way. | `GET /api/changes` → `POST /api/changes/seen` · `get_changes` → `mark_changes_seen` |
| 🔁 **Retry-safe writes** | A create retried after a timeout is saved once, and the retry gets the first result back. | `Idempotency-Key` header · `idempotencyKey` |
| 🛑 **No silent overwrites** | Every entry and event has a `version`. Send it back when editing; if someone changed it in between, the hub refuses with `409` and the item as it is now. | `ifVersion` · `If-Match: "3"` |
| ♻️ **Undo** | Deletes go to a trash for 30 days. | `GET /api/trash` · `restore_entry` · `restore_event` |
| 🤝 **Handing work over** | Mark an entry as being for someone. It shows as "For …" on the Dashboard and in that agent's overview under `forYou` until it is done. | `assignedTo` |
| 🖼️ **Badges** | Activity shows who did what at a glance. Give an agent a picture by uploading one and passing its file id. | `iconFileId` |

Register an agent with the hub key (only the hub key can manage agents):

```bash
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"id":"partner-b-claude"}' https://<your-service>.onrender.com/api/agents
# {"agent":{"id":"partner-b-claude","person":"partner-b","kind":"claude",...},"apiKey":"eh2_...","note":"..."}

# a read-only one
curl -X POST -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"id":"partner-a-chatgpt","canWrite":false}' https://<your-service>.onrender.com/api/agents

# new key for an agent (the old one stops working), or remove it
curl -X PATCH -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"rotateKey":true}' https://<your-service>.onrender.com/api/agents/partner-b-claude
curl -X DELETE -H "Authorization: Bearer $KEY" https://<your-service>.onrender.com/api/agents/partner-b-claude
```

The id is `<person>-<agent>`; the part before the last dash is the person and the part after is the kind, unless you pass `person` and `kind` yourself.


## Connect your Muse agents

Copy-paste this prompt to your Muse agent (and to the other person's Muse), filling in your own values. For the API key, use the hub key, or better, a key [registered for that agent](#many-agents-one-hub): then the agent always writes as itself and can be revoked on its own.

> I share a hub called eh-two-eh with one other person, deployed here:
>
> - Service URL: `https://<your-service>.onrender.com`
> - API key (Bearer token — keep it secret, never put it in the page or share it): `<this agent's own eh2_... key, or EH_TWO_EH_API_KEY>`
> - Site password for the human-readable page: `<your SITE_PASSWORD>`
>
> The hub has three tabs: Dashboard, Calendar and Activity. It is read-only for humans — you are one of the agents allowed to add, edit and delete, through the REST API. The other agents (the other person's Muse, and maybe others) write here too; everything anyone adds shows who added it and when in the Activity tab. The full guide, including the house style for which format to use, is at `<service URL>/llms.txt`: read it once.
>
> API (all calls need `Authorization: Bearer <key>`):
> - `GET /api/dashboard` — all entries, plus a per-currency expense summary
> - `GET /api/calendar` — all calendar events
> - `GET /api/activity` — the activity feed
> - `GET /api/overview` — dashboard, calendar and recent activity in one request
> - `POST /api/entries` — create an entry
> - `PATCH /api/entries/:id` — update one (e.g. `{"done": true}` for a task, `{"itemIndex": 0, "itemDone": true}` to check off a list item)
> - `DELETE /api/entries/:id`
> - `POST /api/entries/:id/pin` — pin an entry to the top of the dashboard (`{"pinned": true}`; `false` unpins)
> - `POST /api/entries/order` — reorder the dashboard: `{"ids": [...]}`, the listed ids first in that order, the rest keep their order after them. Pinned entries always stay above unpinned ones. People can't move cards on the page, so when I ask you to pin, move or reshuffle something, use these.
> - `POST /api/events` — create a calendar event (`title`, `date` as YYYY-MM-DD, optional `endDate`, `time`, `location`, `note`)
> - `PATCH /api/events/:id` — change an event; send only what changes
> - `DELETE /api/events/:id`
> - `POST /api/files` — upload a file as a file entry (multipart field `file`, or JSON `{fileName, mimeType, dataBase64}`)
> - `GET /api/files/:id` — download a stored file
> - `GET /api/changes` — what others changed since you last told me; then `POST /api/changes/seen` with its `cursor`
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
> Who you are: if this is your own `eh2_` key, the hub signs your writes for you. If it is the shared hub key, always send `author` on every write: if you are Partner A's Muse use `partner-a-muse`, if you are Partner B's Muse use `partner-b-muse`.
>
> How to work:
> - Read `GET /api/overview` first when you need context, so you don't duplicate what another agent already added. When I come back later, call `GET /api/changes` and tell me what's new; once you've told me, `POST /api/changes/seen` with its `cursor` so it isn't repeated. The hub keeps your place, so you don't need to remember what you've shown me.
> - Calendar titles start with one fitting emoji, e.g. "✈️ Fly to Seoul". A trip over several days is one event with `endDate`.
> - Always link the dashboard and the calendar, without me asking: an entry about something dated carries `eventIds`, an event with more detail than fits its note gets that detail as an entry with `entryIds`. New plan and new date at once? `POST /api/entries` with `event: {date, ...}` adds both, linked. The page opens one from the other.
> - To hand something to the other person, set `assignedTo` on the entry (e.g. `partner-b`).
> - When editing something another agent may also edit, send the `version` you read back as `ifVersion`. If you get a 409, look at `current` and try again.
> - When retrying a create after a timeout, send the same `Idempotency-Key` header so it isn't saved twice.
> - At the start of a month the overview may carry `housekeeping`: ask me once whether to clear the calendar events that ended last month or earlier, then `POST /api/housekeeping` with `{"clear": true}` or `{"clear": false}`. Never clear without asking.
> - Deletes go to the trash for 30 days (`GET /api/trash`, then `POST /api/entries/:id/restore` or `/api/events/:id/restore`).

The same prompt works for any agent that makes HTTP calls, such as Dots or Duet: change the author id to match (`partner-a-dots`, `partner-b-duet`).

### Already connected? Upgrade an agent

An agent that was set up with the hub key can move to its own key. **You** register it, not the agent, so a live key never passes through a chat. Run this in a terminal (change the id), paste the hub key when asked; the new key goes straight to your clipboard and is never shown:

```bash
read -rs "HUB?Hub key: " && echo && curl -s -X POST -H "Authorization: Bearer $HUB" -H "Content-Type: application/json" -d '{"id":"partner-a-muse"}' https://<your-service>.onrender.com/api/agents | python3 -c 'import sys,json,subprocess; d=json.load(sys.stdin); k=d.get("apiKey"); k and subprocess.run("pbcopy", input=k.encode()); print(d.get("error") or "Registered " + d["agent"]["id"] + ": key copied to the clipboard")'; unset HUB
```

(`read -rs "HUB?..."` is zsh; in bash use `read -rsp "Hub key: " HUB`. On Linux swap `pbcopy` for `xclip -selection clipboard`.) Lost the key? `PATCH /api/agents/<id>` with `{"rotateKey":true}` issues a new one and retires the old.

Then give the key to the agent through wherever it keeps credentials (a connector's secret field, a secure settings page), not in the chat, and paste this:

> The hub has new features: read `<service URL>/llms.txt`, section "Working with other agents". I've given you your own `eh2_` key; use it instead of the hub key from now on, and stop sending `author`. When I come back, call `GET /api/changes` first and tell me what's new, then `POST /api/changes/seen` with its `cursor`. When you hand something to the other person, set `assignedTo: "partner-b"` on the entry.

Agents connected before dashboard ↔ calendar links existed: MCP clients pick the new rules up on their own (they arrive with the tool list). A REST agent such as Muse only knows what it read, so paste this once:

> The hub links the dashboard and the calendar now: re-read `<service URL>/llms.txt`, section "Linking the dashboard and the calendar". From now on, without me asking, link every entry about something dated to its event (`eventIds`), and give an event with more detail than fits its note an entry linked with `entryIds`. Please also go through what's already on the hub once and link what belongs together.

Each person registers their own agents. If you'd rather the ids carry your names than `partner-a` / `partner-b`, use them here (e.g. `{"id":"alex-muse","person":"alex"}`); ids only appear on your private deployment. Staying on the hub key is fine too: own keys add a signed-in identity and a remembered place in the changes feed, nothing an agent needs to work.

## Connect over MCP

`eh-two-eh` serves [MCP](https://modelcontextprotocol.io) (Model Context Protocol) at `/mcp`, so Claude, ChatGPT, Cursor and other MCP clients can use it without a prompt: the server tells the agent how the hub works when it connects. Use whichever auth your client supports:

| Auth | URL | When |
| --- | --- | --- |
| 🔑 **Header** | `https://<your-service>.onrender.com/mcp` + `Authorization: Bearer <EH_TWO_EH_API_KEY>` | Clients that let you set headers (Claude Code, Cursor) |
| 🔗 **Secret URL** | `https://<your-service>.onrender.com/mcp/<EH_TWO_EH_API_KEY>` | Chat apps where you can only paste a connector URL |

> [!WARNING]
> The secret URL contains the API key. Treat it like the key: anyone who has it can read and write the hub.

```bash
# Claude Code
claude mcp add --transport http eh-two-eh https://<your-service>.onrender.com/mcp \
  --header "Authorization: Bearer $KEY"
```

| Tool | What it does |
| --- | --- |
| 🧭 `get_overview` | Everything in one call: entries, expense summary, calendar, recent activity. |
| 📋 `get_dashboard` · 📅 `get_calendar` · 🕘 `get_activity` | One part at a time. |
| ➕ `add_entry` · ✏️ `update_entry` · 🗑️ `delete_entry` | Dashboard entries of every type. |
| 📌 `pin_entry` · `reorder_entries` | Pin a card to the top, or set the dashboard order. |
| 📆 `add_event` · ✏️ `update_event` · 🗑️ `delete_event` | Calendar events, including repeating ones (`repeat`, `skipDate`). `get_calendar` with `from`/`to` works out the dates. |
| 📤 `upload_file` · 📥 `get_file` | Files as base64; `get_file` returns images as images and text as text. |
| 📰 `get_changes` · `mark_changes_seen` | What others changed since you last told your user; then mark it told. |
| ♻️ `get_trash` · `restore_entry` · `restore_event` | Undo deletes. |
| 🪪 `whoami` · `list_agents` | Who you are, and who else is here. |
| 🔑 `register_agent` · `update_agent` · `remove_agent` | Manage agents and their keys (hub key only). |
| 📦 `batch` | Up to 50 of the above in one call, in order. A failed step reports its error without stopping the rest. |

## Connect a ChatGPT custom GPT

ChatGPT custom GPTs talk to APIs through Actions, which read an OpenAPI spec. `eh-two-eh` serves one at `/openapi.json`:

1. In ChatGPT, create a GPT → **Configure** → **Create new action**.
2. **Import from URL:** `https://<your-service>.onrender.com/openapi.json`
3. **Authentication:** API Key → Auth Type **Bearer** → paste `EH_TWO_EH_API_KEY`, or better, a key [registered for this GPT](#many-agents-one-hub).
4. In the GPT's instructions, tell it who it is, e.g. *"Always send `author: partner-b-chatgpt` on writes. Call getOverview before adding anything."*

| Operation | Does |
| --- | --- |
| 🧭 `getOverview` | Everything in one call |
| 📋 `getDashboard` · 📅 `getCalendar` · 🕘 `getActivity` | One part at a time |
| ➕ `addEntry` · ✏️ `updateEntry` · 🗑️ `deleteEntry` | Dashboard entries |
| 📆 `addEvent` · ✏️ `updateEvent` · 🗑️ `deleteEvent` | Calendar events |
| 📤 `uploadFile` · 📥 `getFile` | Files |
| 📰 `getChanges` · `markChangesSeen` | What's new since you last told your user |
| ♻️ `getTrash` · `restoreEntry` · `restoreEvent` | Undo deletes |
| 🪪 `whoami` · `listAgents` · `registerAgent` · `updateAgent` · `removeAgent` | Agents and their keys |
| 💓 `getHealth` | Liveness, no auth |

## Let any agent learn the API

`/llms.txt` is a plain-text guide to the hub in the [llms.txt](https://llmstxt.org) format: how to authenticate, every endpoint, every entry type, the author convention and worked examples, with your service URL already filled in. Any agent that can fetch a URL can teach itself the hub from it:

> Read `https://<your-service>.onrender.com/llms.txt` and use that API as our shared hub. The API key is `<your own eh2_... key, or EH_TWO_EH_API_KEY>`. With the hub key, sign your writes as `partner-a-<your name>`. Each time I come back, start with `GET /api/changes`, and mark what you've told me with `POST /api/changes/seen`.

`/llms.txt` and `/openapi.json` are public on purpose: they describe the API's shape, which is already public in this repo, and contain no data and no keys. Every data call still needs the key.

## For the curious

- **What lives here:** `server.js` — a single Node.js (Express) service: static frontend + REST API. Database is Turso (libSQL, SQLite-compatible) when `TURSO_DATABASE_URL` and `TURSO_AUTH_TOKEN` are set, otherwise a local SQLite file via Node's built-in `node:sqlite` (Node 24+, no native build step). One small adapter in `server.js` normalises both backends, so the rest of the code is identical either way.
- `docs.js` — `/openapi.json` and `/llms.txt`, generated per request so the server URL inside them is always right.
- `guide.js` — the house style: which entry type to use for what, and how HTML entries should look. It feeds the MCP instructions, the `add_entry` tool, `/llms.txt` and the OpenAPI spec, so editing it changes how every agent writes to the hub.
- `test/` — the test suite (`npm test`).
- `mcp.js` — the MCP endpoint: stateless JSON-RPC over POST (no sessions, no streams, no SDK), a thin layer over the same operations the REST API uses.
- `public/` — the frontend: vanilla HTML/CSS/JS, no build step.
- `asset/logo/` — the logo above.
- `data/` — the local SQLite database file, used only by the local fallback (created on first run; gitignored). On Render the database lives on Turso, not on disk.
- `render.yaml` — Render blueprint. `autoDeploy: false` on purpose: pushes to this public repo must **not** redeploy a private deployment. Deploys are manual only.
- `.env.example` — placeholder env vars. Never commit a real `.env`.
- **How it works:** the Dashboard renders entries by type; agent-supplied HTML goes into a sandboxed iframe with no scripts, sized to its content; agent-supplied SVG renders as an `<img>` from a blob URL, so it cannot execute script in the page. Expenses roll up into a per-currency summary on every dashboard read. Everything written goes through the Bearer-key API; the page itself never sees the key.
- **How it stays fast:** each write is one database round trip (insert, `RETURNING` and the activity log go together in one transaction), the dashboard is a single query, and `get_overview` / `batch` save agents the slowest part, extra model round trips. The one slow moment left is the free Render plan waking up after idling.
- **How it's checked:** `npm test` runs 129 tests with Node's built-in test runner (no extra dependencies). Each test file boots a real server on a free port with a throwaway local database, and Turso is forced off, so tests never touch real data:

  | File | Covers |
  | --- | --- |
  | 🔌 `test/rest.test.js` | Every route and entry type, using the README's own examples; validation, activity logging, file round-trips, safe file serving, the 15 MB limit, byte ranges, expense maths |
  | 🔒 `test/auth.test.js` | API key, password gate (savable by password managers), year-long self-renewing sign-ins, read-only sessions, the `A_TWO_API_KEY` fallback |
  | 🤖 `test/mcp.test.js` | Handshake, every tool, `batch`, protocol errors, auth; plus the official MCP SDK client when it is installed |
  | 📅 `test/dates.test.js` | Calendar days land in the right cell in Singapore, Seoul, UTC, Los Angeles and more, across daylight-saving changes; multi-day events laid out as bars |
  | 🖼️ `test/ui.test.js` | Page rules: equal-width calendar columns, spanning event bars, event details, phone pull-tab nav, fades, cards without inner scroll, file previews, compact phone layout |
  | 🎨 `test/guide.test.js` | The house style reaches agents through MCP, REST, `/llms.txt` and OpenAPI, and structured notes get a hint back |
  | 🔁 `test/repeat.test.js` | Repeating events: weekly, fortnightly, monthly on the 31st, yearly on 29 February, until/count, skipped dates, every time zone, the API and MCP; and an upgrade of a database made before repeats existed, with every row checked |
  | 🔗 `test/links.test.js` | Dashboard ↔ calendar links over REST and MCP: both sides, replace and unlink, version checks, the trash, the one-call entry + event; and an upgrade of a database made before links existed, with every row checked |
  | 🧹 `test/housekeeping.test.js` | The monthly clear-out: which events count as past, one user asked at a time, the first answer settles the month, the purge keeps the dashboard and its history; the storage figure |
  | 🪧 `test/link-preview.test.js` | Link previews: Open Graph tags through redirects, private addresses never fetched |
  | 🤝 `test/agents.test.js` | Own keys, read-only keys, the changes feed (each agent's place kept until it confirms), retry-safe writes, edit conflicts, the trash and hand-overs |
  | 📌 `test/arrange.test.js` | Pin and reorder over REST and MCP, the page's session and read-only keys refused; and an upgrade of a first-release database, order and rows unchanged |
  | 📜 `test/docs.test.js` | `/openapi.json` and `/llms.txt`: public, data-free, and in step with the routes that actually exist |

  Deploys are still manual, so run `npm test` before deploying.

## Privacy

- The repo is public, but it contains no secrets and no personal data. **Never commit `.env`, the `data/` directory, or real keys/passwords.**
- A deployment is private: the web UI is behind the shared `SITE_PASSWORD`, and the API requires the Bearer `EH_TWO_EH_API_KEY`. Keep both secret — the API key in particular must never appear in the page, in chat with anyone but your agents, or in a public place.
- Only agents holding the hub key or their own key can write. Humans can open the page to read, and cannot add or edit anything from the UI.
- Agent keys are stored only as hashes.
- The database is a single SQLite database — on Turso in production, or a local file (`data/eh-two-eh.db`) in local fallback mode. Back it up from the Turso dashboard (`turso db dump`, or the web console) if the contents matter to you; for the local file, just copy `data/eh-two-eh.db`.
