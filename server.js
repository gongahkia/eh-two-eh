// eh-two-eh — a shared hub for two people and any number of AI agents.
// Single Node service: serves the static frontend, a REST API and an MCP
// endpoint, all backed by SQLite. Read-only for humans; only agents write.
//
// Database: Turso (libSQL) when TURSO_DATABASE_URL + TURSO_AUTH_TOKEN are
// set — this is how it survives on Render Free, which has no persistent
// disk. Otherwise it falls back to a local SQLite file via Node's built-in
// node:sqlite. Both backends go through one small adapter below, so the
// rest of the code is backend-agnostic.
'use strict';

const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const express = require('express');
const cookieParser = require('cookie-parser');
const multer = require('multer');
const { suggestType } = require('./guide');
const { mountMcp } = require('./mcp');
const { mountDocs } = require('./docs');

const PORT = Number(process.env.PORT || 3000);
const DATA_DIR = process.env.DATA_DIR || path.join(__dirname, 'data');
// A_TWO_API_KEY is the pre-rename name; the live deployment still sets it.
const API_KEY = process.env.EH_TWO_EH_API_KEY || process.env.A_TWO_API_KEY || '';
const SITE_PASSWORD = process.env.SITE_PASSWORD || '';
const COOKIE_NAME = 'eh-two-eh-auth';
const TURSO_URL = process.env.TURSO_DATABASE_URL || '';
const TURSO_TOKEN = process.env.TURSO_AUTH_TOKEN || '';
const USE_TURSO = !!(TURSO_URL && TURSO_TOKEN);

if (!API_KEY) console.warn('[eh-two-eh] WARNING: EH_TWO_EH_API_KEY is not set — API auth is disabled until it is.');
if (!SITE_PASSWORD) console.warn('[eh-two-eh] WARNING: SITE_PASSWORD is not set — the UI gate is disabled until it is.');
if (!USE_TURSO) console.log('[eh-two-eh] No Turso credentials set — using local SQLite file. Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN to use Turso.');

// --- database layer -------------------------------------------------------
// One async interface over both backends:
//   db.exec(sql)                 — run statements that return nothing (schema)
//   db.get(sql, ...args)         — first row, or undefined
//   db.all(sql, ...args)         — all rows (plain objects, column names as keys)
//   db.batch(stmts, mode)        — run [{sql, args}] in ONE transaction and ONE
//                                  network round trip; returns rows per statement
// On Turso every call is a network round trip, so each hub operation below is
// written to need at most one read plus one batch. RETURNING gives back the
// written row without a second SELECT.
function makeLocalDb() {
  const { DatabaseSync } = require('node:sqlite'); // built into Node 24, no native build needed
  fs.mkdirSync(DATA_DIR, { recursive: true });
  const raw = new DatabaseSync(path.join(DATA_DIR, 'eh-two-eh.db'));
  raw.exec('PRAGMA journal_mode = WAL');
  const cache = new Map();
  const stmt = (sql) => { let s = cache.get(sql); if (!s) { s = raw.prepare(sql); cache.set(sql, s); } return s; };
  return {
    exec: async (sql) => raw.exec(sql),
    get: async (sql, ...args) => stmt(sql).get(...args),
    all: async (sql, ...args) => stmt(sql).all(...args),
    batch: async (stmts) => {
      raw.exec('BEGIN');
      try {
        const out = stmts.map(({ sql, args = [] }) => stmt(sql).all(...args));
        raw.exec('COMMIT');
        return out;
      } catch (err) {
        raw.exec('ROLLBACK');
        throw err;
      }
    },
  };
}

function makeTursoDb() {
  const { createClient } = require('@libsql/client');
  const client = createClient({ url: TURSO_URL, authToken: TURSO_TOKEN });
  return {
    exec: async (sql) => { await client.executeMultiple(sql); },
    get: async (sql, ...args) => (await client.execute({ sql, args })).rows[0],
    all: async (sql, ...args) => (await client.execute({ sql, args })).rows,
    batch: async (stmts, mode = 'write') =>
      (await client.batch(stmts.map(({ sql, args = [] }) => ({ sql, args })), mode)).map((r) => r.rows),
  };
}

const db = USE_TURSO ? makeTursoDb() : makeLocalDb();

const SCHEMA = `
  CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL,
    body TEXT,
    url TEXT,
    items TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    amount REAL,
    currency TEXT,
    paid_by TEXT,
    chart_json TEXT,
    table_json TEXT,
    file_id INTEGER REFERENCES files(id) ON DELETE SET NULL
  );
  CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size INTEGER NOT NULL,
    data BLOB NOT NULL,
    created_at TEXT NOT NULL
  );
  CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    date TEXT NOT NULL,
    end_date TEXT,
    time TEXT,
    location TEXT,
    note TEXT,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL
  );
  CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    description TEXT NOT NULL,
    created_at TEXT NOT NULL
  );
`;

// Authors are free-form agent ids, so any number of agents can write. The
// original four ids stay valid, so existing Muse setups keep working.
const LEGACY_AUTHORS = ['partner-a', 'partner-b', 'partner-a-muse', 'partner-b-muse'];
const AUTHOR_RE = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$/;
const isAuthor = (a) => typeof a === 'string' && AUTHOR_RE.test(a);
const AUTHOR_HINT = 'author must be a short id naming who is writing, e.g. partner-a-muse, partner-b-claude, partner-a-dots '
  + '(letters, digits, . _ : -, at most 64 characters)';
const PAYERS = ['partner-a', 'partner-b'];
const ENTRY_TYPES = ['note', 'link', 'list', 'task', 'expense', 'file', 'html', 'svg', 'chart', 'table', 'stat'];
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

const now = () => new Date().toISOString();

// Largest file the hub stores. Files live in the database (Turso's free tier
// has limited space), so one long phone video shouldn't fill it.
const MAX_FILE_MB = 15;
const MAX_FILE_BYTES = MAX_FILE_MB * 1024 * 1024;
const tooBig = (bytes) => new HubError(413, `file too large: ${(bytes / 1024 / 1024).toFixed(1)} MB; the hub stores files up to ${MAX_FILE_MB} MB. Compress it, or save a link to it instead.`);

// --- auth helpers ---------------------------------------------------------
// Constant-time string comparison, so response timing leaks nothing.
function safeEqual(a, b) {
  const ha = crypto.createHash('sha256').update(String(a)).digest();
  const hb = crypto.createHash('sha256').update(String(b)).digest();
  return crypto.timingSafeEqual(ha, hb);
}
// The site-password session cookie is an HMAC of the password, so the server
// never stores session state and the password itself never leaves the server.
const SESSION_TOKEN = crypto.createHmac('sha256', SITE_PASSWORD || 'eh-two-eh-no-password').update('eh-two-eh-session').digest('hex');
function hasSession(req) {
  return !!SITE_PASSWORD && safeEqual(req.cookies[COOKIE_NAME] || '', SESSION_TOKEN);
}
function isApiKey(key) {
  return !!API_KEY && safeEqual(key || '', API_KEY);
}
function hasApiKey(req) {
  const h = req.get('Authorization') || '';
  return h.startsWith('Bearer ') && isApiKey(h.slice(7));
}
// API calls accept the Bearer key OR a logged-in browser session, so the
// page can read data without the API key ever being exposed to the browser.
function requireApiAuth(req, res, next) {
  if (hasApiKey(req) || hasSession(req)) return next();
  return res.status(401).json({ error: 'unauthorized' });
}
// Write operations are agent-only: Bearer key required.
function requireApiKey(req, res, next) {
  if (hasApiKey(req)) return next();
  return res.status(401).json({ error: 'unauthorized — a Bearer API key is required for writes' });
}

// Express 4 does not catch rejections from async handlers, so wrap them.
const ah = (fn) => (req, res, next) => Promise.resolve(fn(req, res, next)).catch(next);

// --- hub operations -------------------------------------------------------
// Everything the REST API and the MCP endpoint can do lives here, so both
// surfaces behave identically. Bad input throws a HubError with a status.
class HubError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}
const bad = (msg) => new HubError(400, msg);

const ACTIVITY_SQL = 'INSERT INTO activity (actor, action, description, created_at) VALUES (?, ?, ?, ?)';
const activityStmt = (actor, action, description) => ({ sql: ACTIVITY_SQL, args: [actor, action, description, now()] });

// Entries are read joined with their file's metadata (never the bytes), so
// the whole dashboard is one query.
const ENTRY_SELECT = `SELECT e.*, f.file_name AS f_name, f.mime_type AS f_mime, f.size AS f_size
  FROM entries e LEFT JOIN files f ON f.id = e.file_id`;

function entryRow(r) {
  const e = { id: r.id, type: r.type, title: r.title, author: r.author, createdAt: r.created_at };
  if (r.body != null) e.body = r.body;
  if (r.url != null) e.url = r.url;
  if (r.items != null) e.items = JSON.parse(r.items);
  if (r.type === 'task') e.done = !!r.done;
  if (r.amount != null) e.amount = r.amount;
  if (r.currency != null) e.currency = r.currency;
  if (r.paid_by != null) e.paidBy = r.paid_by;
  if (r.chart_json != null) e.chart = JSON.parse(r.chart_json);
  if (r.table_json != null) e.table = JSON.parse(r.table_json);
  if (r.file_id != null && r.f_name != null) {
    e.file = { id: r.file_id, fileName: r.f_name, mimeType: r.f_mime, size: r.f_size, url: `/api/files/${r.file_id}` };
  }
  return e;
}

function eventRow(r) {
  return {
    id: r.id, title: r.title, date: r.date, endDate: r.end_date || null, time: r.time || null,
    location: r.location || null, note: r.note || null, author: r.author, createdAt: r.created_at,
  };
}

function activityRow(r) {
  return { id: r.id, actor: r.actor, action: r.action, description: r.description, createdAt: r.created_at };
}

function expenseSummary(entries) {
  const byCurrency = {};
  for (const e of entries) {
    if (e.type !== 'expense') continue;
    const c = e.currency || 'SGD';
    byCurrency[c] = byCurrency[c] || { currency: c, partnerAPaid: 0, partnerBPaid: 0 };
    if (e.paidBy === 'partner-a') byCurrency[c].partnerAPaid += e.amount;
    else if (e.paidBy === 'partner-b') byCurrency[c].partnerBPaid += e.amount;
  }
  return Object.values(byCurrency).map((s) => {
    const diff = s.partnerAPaid - s.partnerBPaid;
    const owes = diff > 0.005
      ? { from: 'partner-b', to: 'partner-a', amount: Math.round((diff / 2) * 100) / 100 }
      : diff < -0.005
        ? { from: 'partner-a', to: 'partner-b', amount: Math.round((-diff / 2) * 100) / 100 }
        : null;
    return { ...s, partnerAPaid: Math.round(s.partnerAPaid * 100) / 100, partnerBPaid: Math.round(s.partnerBPaid * 100) / 100, owes };
  });
}

function validateEntryInput(b, isCreate) {
  if (isCreate) {
    if (!b.type || !ENTRY_TYPES.includes(b.type)) return 'type must be one of: ' + ENTRY_TYPES.join(', ');
    if (!b.title || typeof b.title !== 'string') return 'title is required';
    if (!isAuthor(b.author)) return AUTHOR_HINT;
  }
  if (b.author !== undefined && !isAuthor(b.author)) return AUTHOR_HINT;
  if (b.type === 'expense') {
    if (typeof b.amount !== 'number' || !(b.amount > 0)) return 'expense amount must be a number > 0';
    if (!b.currency || typeof b.currency !== 'string') return 'expense currency is required (e.g. KRW, SGD)';
    if (!PAYERS.includes(b.paidBy)) return 'expense paidBy must be partner-a or partner-b';
  }
  if (b.type === 'link' && isCreate && !b.url) return 'link url is required';
  if (b.type === 'chart' && b.chart) {
    if (!['bar', 'line'].includes(b.chart.kind)) return 'chart.kind must be bar or line';
    if (!Array.isArray(b.chart.series) || !b.chart.series.length) return 'chart.series must be a non-empty array of {label, value}';
  }
  if (b.type === 'table' && b.table) {
    if (!Array.isArray(b.table.columns) || !Array.isArray(b.table.rows)) return 'table needs columns (string[]) and rows (string[][])';
  }
  return null;
}

const hub = {
  ENTRY_TYPES,
  AUTHOR_HINT,

  async dashboard() {
    const entries = (await db.all(`${ENTRY_SELECT} ORDER BY e.id ASC`)).map(entryRow);
    return { entries, expenseSummary: expenseSummary(entries) };
  },

  async calendar() {
    return { events: (await db.all('SELECT * FROM events ORDER BY date ASC, id ASC')).map(eventRow) };
  },

  async activity(limit = 500) {
    const n = Math.max(1, Math.min(500, Number(limit) || 500));
    return { activity: (await db.all('SELECT * FROM activity ORDER BY id DESC LIMIT ?', n)).map(activityRow) };
  },

  // Dashboard + calendar + recent activity in a single round trip: the one
  // call an agent needs to get its bearings.
  async overview(activityLimit = 20) {
    const n = Math.max(1, Math.min(500, Number(activityLimit) || 20));
    const [entryRows, eventRows, actRows] = await db.batch([
      { sql: `${ENTRY_SELECT} ORDER BY e.id ASC` },
      { sql: 'SELECT * FROM events ORDER BY date ASC, id ASC' },
      { sql: 'SELECT * FROM activity ORDER BY id DESC LIMIT ?', args: [n] },
    ], 'read');
    const entries = entryRows.map(entryRow);
    return { entries, expenseSummary: expenseSummary(entries), events: eventRows.map(eventRow), recentActivity: actRows.map(activityRow) };
  },

  // One round trip: insert ... RETURNING + activity log, as one transaction.
  async createEntry(b) {
    const err = validateEntryInput(b, true);
    if (err) throw bad(err);
    const items = Array.isArray(b.items) ? b.items.map((t) => ({ text: String(t), done: false })) : null;
    const [[row]] = await db.batch([
      {
        sql: `INSERT INTO entries
          (type, title, author, created_at, body, url, items, done, amount, currency, paid_by, chart_json, table_json)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *`,
        args: [b.type, b.title, b.author, now(),
          b.body ?? null, b.url ?? null, items ? JSON.stringify(items) : null,
          b.done ? 1 : 0, b.amount ?? null, b.currency ?? null, b.paidBy ?? null,
          b.chart ? JSON.stringify(b.chart) : null, b.table ? JSON.stringify(b.table) : null],
      },
      activityStmt(b.author, 'added', `added a ${b.type}: "${b.title}"`),
    ]);
    // House style nudge: a long, structured note should have been html.
    const hint = suggestType(b.type, b.body);
    return hint ? { entry: entryRow(row), hint } : { entry: entryRow(row) };
  },

  // Two round trips: read the current row, then update + log together.
  async updateEntry(id, b) {
    const row = await db.get(`${ENTRY_SELECT} WHERE e.id = ?`, Number(id));
    if (!row) throw new HubError(404, 'entry not found');
    const err = validateEntryInput(b, false);
    if (err) throw bad(err);
    const actor = isAuthor(b.author) ? b.author : row.author;
    const sets = [];
    const vals = [];
    const set = (col, v) => { sets.push(`${col} = ?`); vals.push(v); };
    if (b.title !== undefined) set('title', b.title);
    if (b.body !== undefined) set('body', b.body);
    if (b.url !== undefined) set('url', b.url);
    if (b.amount !== undefined) set('amount', b.amount);
    if (b.currency !== undefined) set('currency', b.currency);
    if (b.paidBy !== undefined) set('paid_by', b.paidBy);
    if (b.chart !== undefined) set('chart_json', JSON.stringify(b.chart));
    if (b.table !== undefined) set('table_json', JSON.stringify(b.table));
    if (b.done !== undefined) set('done', b.done ? 1 : 0);
    let desc = `updated "${row.title}"`;
    if (Array.isArray(b.items)) set('items', JSON.stringify(b.items.map((it) => typeof it === 'string' ? { text: it, done: false } : { text: String(it.text), done: !!it.done })));
    if (Number.isInteger(b.itemIndex) && typeof b.itemDone === 'boolean' && row.items) {
      const items = JSON.parse(row.items);
      if (items[b.itemIndex]) {
        items[b.itemIndex].done = b.itemDone;
        set('items', JSON.stringify(items));
        desc = `${b.itemDone ? 'checked off' : 'unchecked'} "${items[b.itemIndex].text}" in "${row.title}"`;
      }
    }
    if (b.done !== undefined && row.type === 'task') desc = `${b.done ? 'completed' : 'reopened'} the task "${row.title}"`;
    const stmts = [];
    if (sets.length) stmts.push({ sql: `UPDATE entries SET ${sets.join(', ')} WHERE id = ?`, args: [...vals, row.id] });
    stmts.push(activityStmt(actor, 'updated', desc));
    stmts.push({ sql: `${ENTRY_SELECT} WHERE e.id = ?`, args: [row.id] });
    const out = await db.batch(stmts);
    return { entry: entryRow(out[out.length - 1][0]) };
  },

  // One round trip: log (built from the row itself) then delete, in one
  // transaction. If the row is missing, both statements touch nothing.
  async deleteEntry(id, author) {
    const actor = isAuthor(author) ? author : null;
    const [, gone] = await db.batch([
      {
        sql: `INSERT INTO activity (actor, action, description, created_at)
          SELECT COALESCE(?, author), 'deleted', 'deleted a ' || type || ': "' || title || '"', ? FROM entries WHERE id = ?`,
        args: [actor, now(), Number(id)],
      },
      { sql: 'DELETE FROM entries WHERE id = ? RETURNING id', args: [Number(id)] },
    ]);
    if (!gone.length) throw new HubError(404, 'entry not found');
    return { ok: true };
  },

  async createEvent(b) {
    if (!b.title || typeof b.title !== 'string') throw bad('title is required');
    if (!b.date || !DATE_RE.test(b.date)) throw bad('date is required as YYYY-MM-DD');
    if (b.endDate && !DATE_RE.test(b.endDate)) throw bad('endDate must be YYYY-MM-DD');
    if (!isAuthor(b.author)) throw bad(AUTHOR_HINT);
    const [[ev]] = await db.batch([
      {
        sql: `INSERT INTO events (title, date, end_date, time, location, note, author, created_at)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *`,
        args: [b.title, b.date, b.endDate ?? null, b.time ?? null, b.location ?? null, b.note ?? null, b.author, now()],
      },
      activityStmt(b.author, 'added', `added "${b.title}" to the calendar on ${b.date}`),
    ]);
    return { event: eventRow(ev) };
  },

  // One round trip: update, then log from the updated row (no row, no log).
  async updateEvent(id, b) {
    const fields = { title: 'title', date: 'date', endDate: 'end_date', time: 'time', location: 'location', note: 'note' };
    if (b.title !== undefined && (!b.title || typeof b.title !== 'string')) throw bad('title must be a non-empty string');
    if (b.date !== undefined && !DATE_RE.test(String(b.date))) throw bad('date must be YYYY-MM-DD');
    if (b.endDate !== undefined && b.endDate !== null && b.endDate !== '' && !DATE_RE.test(String(b.endDate))) throw bad('endDate must be YYYY-MM-DD, or null to clear it');
    const sets = [];
    const vals = [];
    for (const [k, col] of Object.entries(fields)) {
      if (b[k] === undefined) continue;
      sets.push(`${col} = ?`);
      vals.push(b[k] === '' && k !== 'title' ? null : b[k]);
    }
    if (!sets.length) throw bad('nothing to change: send any of title, date, endDate, time, location, note');
    const actor = isAuthor(b.author) ? b.author : null;
    const [[ev]] = await db.batch([
      { sql: `UPDATE events SET ${sets.join(', ')} WHERE id = ? RETURNING *`, args: [...vals, Number(id)] },
      {
        sql: `INSERT INTO activity (actor, action, description, created_at)
          SELECT COALESCE(?, author), 'updated', 'updated "' || title || '" on the calendar (' || date || ')', ? FROM events WHERE id = ?`,
        args: [actor, now(), Number(id)],
      },
    ]);
    if (!ev) throw new HubError(404, 'event not found');
    return { event: eventRow(ev) };
  },

  async deleteEvent(id, author) {
    const actor = isAuthor(author) ? author : null;
    const [, gone] = await db.batch([
      {
        sql: `INSERT INTO activity (actor, action, description, created_at)
          SELECT COALESCE(?, author), 'deleted', 'deleted "' || title || '" from the calendar (' || date || ')', ? FROM events WHERE id = ?`,
        args: [actor, now(), Number(id)],
      },
      { sql: 'DELETE FROM events WHERE id = ? RETURNING id', args: [Number(id)] },
    ]);
    if (!gone.length) throw new HubError(404, 'event not found');
    return { ok: true };
  },

  // File bytes live in the database (files.data BLOB), so they survive
  // restarts on either backend. One round trip for file + entry + log.
  async storeFile({ fileName, mimeType, buffer, author, title }) {
    if (!fileName || !mimeType) throw bad('fileName and mimeType are required');
    if (typeof fileName !== 'string' || fileName.length > 255 || /[\x00-\x1f]/.test(fileName)) throw bad('fileName must be a plain name of at most 255 characters');
    if (typeof mimeType !== 'string' || !/^[\w.+-]+\/[\w.+-]+$/.test(mimeType)) throw bad('mimeType must look like type/subtype, e.g. image/jpeg');
    if (!buffer || !buffer.length) throw bad('empty file');
    if (buffer.length > MAX_FILE_BYTES) throw tooBig(buffer.length);
    const who = isAuthor(author) ? author : 'partner-a-muse';
    const ts = now();
    const [[f], [row]] = await db.batch([
      { sql: 'INSERT INTO files (file_name, mime_type, size, data, created_at) VALUES (?, ?, ?, ?, ?) RETURNING id', args: [fileName, mimeType, buffer.length, buffer, ts] },
      { sql: `INSERT INTO entries (type, title, author, created_at, file_id) VALUES ('file', ?, ?, ?, last_insert_rowid()) RETURNING *`, args: [title || fileName, who, ts] },
      activityStmt(who, 'added', `uploaded a file: "${fileName}"`),
    ]);
    const entry = entryRow(row);
    entry.file = { id: f.id, fileName, mimeType, size: buffer.length, url: `/api/files/${f.id}` };
    return { entry };
  },

  async getFile(id) {
    const f = await db.get('SELECT * FROM files WHERE id = ?', Number(id));
    if (!f) throw new HubError(404, 'file not found');
    return { id: f.id, fileName: f.file_name, mimeType: f.mime_type, size: f.size, data: Buffer.from(f.data) };
  },
};

// --- app ------------------------------------------------------------------
const app = express();
app.disable('x-powered-by');
app.set('trust proxy', 1); // Render terminates TLS; lets req.protocol report https
app.use(cookieParser());
app.use(express.json({ limit: '25mb' }));
app.use(express.urlencoded({ extended: false, limit: '25mb' }));
const upload = multer({ storage: multer.memoryStorage(), limits: { fileSize: MAX_FILE_BYTES } });

// MCP endpoint for any agent that speaks Model Context Protocol (Claude,
// ChatGPT connectors, Cursor, Claude Code, ...). Mounted before the UI gate
// because it has its own key-based auth.
mountMcp(app, { hub, isApiKey, HubError });

// Public, data-free docs for agents: /openapi.json and /llms.txt.
mountDocs(app);

// Password gate page (the only public HTML).
// Labelled for password managers (username + current-password, a real form
// POST that redirects on success), so browsers offer to save and fill it. The
// hub has one shared password; the hidden username names the site.
const GATE_HTML = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>eh-two-eh — sign in</title><style>
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;background:#fff;color:#37352f;margin:0;display:flex;min-height:100vh;align-items:center;justify-content:center}
form{width:100%;max-width:320px;padding:24px;box-sizing:border-box}
label{display:block;font-size:15px}
input{width:100%;box-sizing:border-box;padding:10px 12px;font-size:16px;border:1px solid #ddd;border-radius:4px;margin:12px 0}
button{width:100%;padding:10px 16px;font-size:16px;background:#37352f;color:#fff;border:0;border-radius:4px;cursor:pointer}
.err{color:#b3261e;font-size:14px;min-height:20px}
.vh{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);border:0}
</style></head><body><form id="login" method="post" action="/login">
<label for="password">Enter the shared password to continue.</label>
<div class="err"></div>
<input class="vh" type="text" id="username" name="username" autocomplete="username" value="eh-two-eh" tabindex="-1" aria-hidden="true" readonly>
<input type="password" id="password" name="password" autocomplete="current-password" placeholder="Password" autofocus required>
<button type="submit">Continue</button>
</form></body></html>`;

// A sign-in lasts a year and is renewed every time the page is opened, so
// anyone who uses the hub at least once a year never signs in again. It ends
// only if they clear cookies or SITE_PASSWORD changes.
const SESSION_MS = 365 * 24 * 60 * 60 * 1000;
function setSession(req, res) {
  res.cookie(COOKIE_NAME, SESSION_TOKEN, { httpOnly: true, sameSite: 'lax', secure: req.secure, maxAge: SESSION_MS, path: '/' });
}

app.get('/login', (req, res) => (hasSession(req) ? res.redirect('/') : res.send(GATE_HTML)));
app.post('/login', (req, res) => {
  if (SITE_PASSWORD && safeEqual(req.body.password || '', SITE_PASSWORD)) {
    setSession(req, res);
    return res.redirect('/');
  }
  return res.status(401).send(GATE_HTML.replace('<div class="err"></div>', '<div class="err">Wrong password. Try again.</div>'));
});

// Human UI: everything else on the page requires the session cookie.
app.use((req, res, next) => {
  if (req.path.startsWith('/api/')) return next();
  if (req.path === '/login') return next();
  if (hasSession(req)) {
    if (req.path === '/') setSession(req, res);
    return next();
  }
  if (req.path === '/' || !req.path.includes('.')) return res.redirect('/login');
  return res.status(401).send('unauthorized');
});
app.use(express.static(path.join(__dirname, 'public')));

// --- REST API -------------------------------------------------------------
// Thin wrappers over the hub operations above. Shapes are unchanged from the
// original API, so existing agents (Muse) keep working as-is.
const send = (status, fn) => ah(async (req, res) => res.status(status).json(await fn(req)));

app.get('/api/health', (req, res) => res.json({ ok: true, service: 'eh-two-eh' }));
app.get('/api/dashboard', requireApiAuth, send(200, () => hub.dashboard()));
app.get('/api/calendar', requireApiAuth, send(200, () => hub.calendar()));
app.get('/api/activity', requireApiAuth, send(200, () => hub.activity()));
app.get('/api/overview', requireApiAuth, send(200, (req) => hub.overview(req.query.activityLimit)));
app.post('/api/entries', requireApiKey, send(201, (req) => hub.createEntry(req.body || {})));
app.patch('/api/entries/:id', requireApiKey, send(200, (req) => hub.updateEntry(req.params.id, req.body || {})));
app.delete('/api/entries/:id', requireApiKey, send(200, (req) => hub.deleteEntry(req.params.id, req.body?.author ?? req.query.author)));
app.post('/api/events', requireApiKey, send(201, (req) => hub.createEvent(req.body || {})));
app.patch('/api/events/:id', requireApiKey, send(200, (req) => hub.updateEvent(req.params.id, req.body || {})));
app.delete('/api/events/:id', requireApiKey, send(200, (req) => hub.deleteEvent(req.params.id, req.body?.author ?? req.query.author)));

// File upload: multipart form-data (field "file") OR JSON {fileName, mimeType, dataBase64}.
app.post('/api/files', requireApiKey, upload.single('file'), send(201, (req) => {
  const b = req.body || {};
  if (req.file) {
    return hub.storeFile({ fileName: req.file.originalname, mimeType: req.file.mimetype, buffer: req.file.buffer, author: b.author, title: b.title });
  }
  if (!b.fileName || !b.mimeType || !b.dataBase64) throw bad('send multipart file, or JSON {fileName, mimeType, dataBase64}');
  return hub.storeFile({ fileName: b.fileName, mimeType: b.mimeType, buffer: Buffer.from(b.dataBase64, 'base64'), author: b.author, title: b.title });
}));

// Files are stored whatever their type, but served defensively: they come
// back from the hub's own origin, so a file that ran script (HTML, SVG, XML)
// could act with the viewer's session. Only types a browser shows without
// running code open inline; everything else downloads. Nothing served here
// may run script or be content-sniffed into something that does.
const INLINE_TYPES = /^(image\/(png|jpeg|gif|webp|avif|bmp|heic|heif)|application\/pdf|text\/plain|text\/csv|text\/markdown|application\/json|audio\/[\w.+-]+|video\/[\w.+-]+)$/i;
// Text formats are shown as plain text, never interpreted.
const TEXT_TYPES = /^(text\/plain|text\/csv|text\/markdown|application\/json)$/i;
function fileHeaders(res, f) {
  const inline = INLINE_TYPES.test(f.mimeType);
  const ascii = f.fileName.replace(/[^\x20-\x7e]/g, '_').replace(/["\\]/g, '');
  res.set('Content-Type', TEXT_TYPES.test(f.mimeType) ? 'text/plain; charset=utf-8' : inline ? f.mimeType : 'application/octet-stream');
  res.set('Content-Disposition', `${inline ? 'inline' : 'attachment'}; filename="${ascii}"; filename*=UTF-8''${encodeURIComponent(f.fileName)}`);
  res.set('X-Content-Type-Options', 'nosniff');
  // Chrome's PDF viewer refuses to run inside a sandbox; PDFs can't script the page anyway.
  if (f.mimeType.toLowerCase() !== 'application/pdf') res.set('Content-Security-Policy', "sandbox; default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'");
  res.set('Accept-Ranges', 'bytes');
  // Revalidate each time (cheap: Express sends an ETag, so unchanged files get a 304).
  // A restored or reset database can reuse file ids, so a long cache could show the wrong file.
  res.set('Cache-Control', 'private, no-cache');
}

app.get('/api/files/:id', requireApiAuth, ah(async (req, res) => {
  const f = await hub.getFile(req.params.id);
  fileHeaders(res, f);
  // Byte ranges, so audio and video play and seek (iPhones require this).
  const m = /^bytes=(\d*)-(\d*)$/.exec(req.get('Range') || '');
  if (m && (m[1] || m[2])) {
    const size = f.data.length;
    let start = m[1] ? Number(m[1]) : size - Number(m[2]);
    let end = m[1] && m[2] ? Number(m[2]) : size - 1;
    start = Math.max(0, start);
    end = Math.min(end, size - 1);
    if (start > end || start >= size) {
      res.set('Content-Range', `bytes */${size}`);
      return res.status(416).end();
    }
    res.status(206).set('Content-Range', `bytes ${start}-${end}/${size}`);
    return res.send(f.data.subarray(start, end + 1));
  }
  res.send(f.data);
}));

app.get('/', (req, res) => res.sendFile(path.join(__dirname, 'public', 'index.html')));

// Any error from an async handler lands here as JSON, never a hung request.
app.use((err, req, res, next) => {
  if (res.headersSent) return next(err);
  if (err instanceof HubError) return res.status(err.status).json({ error: err.message });
  if (err && err.type === 'entity.parse.failed') {
    if (req.path.startsWith('/mcp')) return res.status(400).json({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error: body is not valid JSON' } });
    return res.status(400).json({ error: 'invalid JSON body' });
  }
  if (err && err.code === 'LIMIT_FILE_SIZE') return res.status(413).json({ error: tooBig(MAX_FILE_BYTES + 1).message.replace(/^file too large: [\d.]+ MB; /, 'file too large; ') });
  if (err && err.type === 'entity.too.large') return res.status(413).json({ error: `request body too large; files can be up to ${MAX_FILE_MB} MB` });
  console.error('[eh-two-eh] request error:', err && err.message ? err.message : err);
  res.status(500).json({ error: 'internal error' });
});

// --- boot -----------------------------------------------------------------
// Create the schema first, so a bad database (e.g. Turso credentials that
// point nowhere) fails fast with a clear message instead of a half-running
// server that 500s on every request.
async function main() {
  try {
    await db.exec(SCHEMA);
  } catch (err) {
    console.error('[eh-two-eh] FATAL: could not connect to the database. ' +
      (USE_TURSO
        ? 'Check TURSO_DATABASE_URL and TURSO_AUTH_TOKEN — the Turso database must exist and the token must be valid.'
        : 'Check that the data directory is writable.') +
      ` (${err.message})`);
    process.exit(1);
  }
  app.listen(PORT, () => console.log(`[eh-two-eh] listening on http://localhost:${PORT} (database: ${USE_TURSO ? 'turso' : 'local sqlite'})`));
}

main();
