// eh-two-eh — a shared hub for two people and any number of AI agents.
// Single Node service: serves the static frontend, a REST API and an MCP
// endpoint, all backed by SQLite. Humans read the page and post to the
// message board; agents write everything else.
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
const { makeNotifier, checkWebhookUrl } = require('./webhooks');
const EhDates = require('./public/dates.js');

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
  -- One row per registered agent. The key itself is never stored, only its
  -- SHA-256, so a database leak doesn't leak working keys.
  CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    person TEXT,
    kind TEXT,
    key_hash TEXT NOT NULL UNIQUE,
    can_write INTEGER NOT NULL DEFAULT 1,
    webhook_url TEXT,
    webhook_secret TEXT,
    webhook_events TEXT,
    icon_file_id INTEGER,
    cursor INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_seen_at TEXT
  );
  CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author TEXT NOT NULL,
    recipient TEXT,
    body TEXT NOT NULL,
    reply_to INTEGER,
    created_at TEXT NOT NULL
  );
  -- Remembered results of writes sent with an idempotency key, so a retried
  -- request returns the first result instead of saving a duplicate.
  CREATE TABLE IF NOT EXISTS idempotency (
    key TEXT PRIMARY KEY,
    status INTEGER NOT NULL,
    response TEXT NOT NULL,
    created_at TEXT NOT NULL
  );
`;

// Columns added after the first release. SQLite has no ADD COLUMN IF NOT
// EXISTS, so each is added only when missing; existing data is untouched.
const MIGRATIONS = [
  ['entries', 'version', 'INTEGER NOT NULL DEFAULT 1'],
  ['entries', 'updated_at', 'TEXT'],
  ['entries', 'deleted_at', 'TEXT'],
  ['entries', 'assigned_to', 'TEXT'],
  ['events', 'version', 'INTEGER NOT NULL DEFAULT 1'],
  ['events', 'updated_at', 'TEXT'],
  ['events', 'deleted_at', 'TEXT'],
  ['events', 'repeat', 'TEXT'],
  ['events', 'skip_dates', 'TEXT'],
  ['activity', 'target', 'TEXT'],
];
async function migrate() {
  for (const [table, col, def] of MIGRATIONS) {
    const cols = await db.all(`SELECT name FROM pragma_table_info('${table}')`);
    if (!cols.some((c) => c.name === col)) await db.exec(`ALTER TABLE ${table} ADD COLUMN ${col} ${def}`);
  }
}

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
const TRASH_DAYS = 30;
const MAX_MESSAGE = 4000;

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
// Who is calling. Three kinds:
//   admin — the hub key (EH_TWO_EH_API_KEY). Can do everything, signs with
//           any author id, and registers agents. Existing setups use this.
//   agent — a per-agent key from /api/agents. The hub knows its id, so the
//           author is always that id whatever the request says. May be
//           read-only.
//   human — the site-password session in the browser: reads, and posts to
//           the message board.
// Agent keys are looked up by SHA-256 in an in-memory map, reloaded whenever
// an agent changes, so checking a key costs no database round trip.
const sha256 = (s) => crypto.createHash('sha256').update(String(s)).digest('hex');
let agentsByHash = new Map();
async function loadAgents() {
  const rows = await db.all('SELECT * FROM agents');
  agentsByHash = new Map(rows.map((r) => [r.key_hash, r]));
}
function principalForKey(key) {
  if (!key) return null;
  if (API_KEY && safeEqual(key, API_KEY)) return { type: 'admin', id: null, canWrite: true };
  const a = agentsByHash.get(sha256(key));
  if (!a) return null;
  touchAgent(a);
  return { type: 'agent', id: a.id, person: a.person, kind: a.kind, canWrite: !!a.can_write };
}
function isApiKey(key) { return !!principalForKey(key); }
function bearer(req) {
  const h = req.get('Authorization') || '';
  return h.startsWith('Bearer ') ? h.slice(7) : '';
}
// last_seen_at is written at most once a minute per agent, off the request path.
const lastTouch = new Map();
function touchAgent(a) {
  const t = Date.now();
  if (t - (lastTouch.get(a.id) || 0) < 60000) return;
  lastTouch.set(a.id, t);
  db.batch([{ sql: 'UPDATE agents SET last_seen_at = ? WHERE id = ?', args: [now(), a.id] }]).catch(() => {});
}
// API reads accept a key OR a logged-in browser session, so the page can
// read data without the API key ever being exposed to the browser.
function requireApiAuth(req, res, next) {
  req.who = principalForKey(bearer(req)) || (hasSession(req) ? { type: 'human', id: null, canWrite: false } : null);
  if (req.who) return next();
  return res.status(401).json({ error: 'unauthorized' });
}
// Writes need a key that may write.
function requireApiKey(req, res, next) {
  req.who = principalForKey(bearer(req));
  if (!req.who) return res.status(401).json({ error: 'unauthorized — a Bearer API key is required for writes' });
  if (!req.who.canWrite) return res.status(403).json({ error: 'this key is read-only' });
  return next();
}
function requireAdmin(req, res, next) {
  req.who = principalForKey(bearer(req));
  if (!req.who) return res.status(401).json({ error: 'unauthorized' });
  if (req.who.type !== 'admin') return res.status(403).json({ error: 'only the hub key can manage agents' });
  return next();
}
// An agent key always writes as that agent; the hub key writes as whoever it says.
function asWho(who, body) {
  const b = { ...(body || {}) };
  if (who && who.type === 'agent') b.author = who.id;
  return b;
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

// Every change is logged with a target ("entry:5", "event:3", "message:2"),
// so the changes feed can tell agents exactly what to look at.
const ACTIVITY_SQL = 'INSERT INTO activity (actor, action, description, created_at, target) VALUES (?, ?, ?, ?, ?)';
const activityStmt = (actor, action, description, target = null) => ({ sql: ACTIVITY_SQL, args: [actor, action, description, now(), target] });

// Entries are read joined with their file's metadata (never the bytes), so
// the whole dashboard is one query. Deleted entries wait in the trash.
const ENTRY_FROM = `SELECT e.*, f.file_name AS f_name, f.mime_type AS f_mime, f.size AS f_size
  FROM entries e LEFT JOIN files f ON f.id = e.file_id`;
const ENTRY_SELECT = `${ENTRY_FROM} WHERE e.deleted_at IS NULL`;
const EVENT_SELECT = 'SELECT * FROM events WHERE deleted_at IS NULL';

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
  if (r.assigned_to != null) e.assignedTo = r.assigned_to;
  e.version = r.version ?? 1;
  if (r.updated_at != null) e.updatedAt = r.updated_at;
  if (r.deleted_at != null) e.deletedAt = r.deleted_at;
  return e;
}

function eventRow(r) {
  const e = {
    id: r.id, title: r.title, date: r.date, endDate: r.end_date || null, time: r.time || null,
    location: r.location || null, note: r.note || null, author: r.author, createdAt: r.created_at,
    version: r.version ?? 1,
  };
  // Only repeating events carry these, so a one-off event looks as it always has.
  const repeat = parseJson(r.repeat);
  if (repeat) {
    e.repeat = repeat;
    e.repeatText = EhDates.describeRepeat(repeat, r.date);
    const skips = [...new Set(parseJson(r.skip_dates) || [])].sort();
    if (skips.length) e.skipDates = skips;
  }
  if (r.updated_at != null) e.updatedAt = r.updated_at;
  if (r.deleted_at != null) e.deletedAt = r.deleted_at;
  return e;
}
function parseJson(v) {
  if (v == null || v === '') return null;
  try { return JSON.parse(v); } catch { return null; }
}

// repeat / skipDates input for events. Returns the columns to write.
function eventRepeatInput(b, startKey) {
  const out = {};
  if (b.repeat !== undefined) {
    const { repeat, error } = EhDates.checkRepeat(b.repeat, startKey);
    if (error) throw bad(error);
    out.repeat = repeat ? JSON.stringify(repeat) : null;
  }
  if (b.skipDates !== undefined && b.skipDates !== null) {
    if (!Array.isArray(b.skipDates) || b.skipDates.some((d) => !DATE_RE.test(String(d)))) throw bad('skipDates must be a list of YYYY-MM-DD dates');
    out.skip_dates = b.skipDates.length ? JSON.stringify([...new Set(b.skipDates)].sort()) : null;
  } else if (b.skipDates === null) out.skip_dates = null;
  if (b.skipDate !== undefined && !DATE_RE.test(String(b.skipDate))) throw bad('skipDate must be YYYY-MM-DD: the one date to leave out');
  return out;
}

function activityRow(r) {
  const a = { id: r.id, actor: r.actor, action: r.action, description: r.description, createdAt: r.created_at };
  if (r.target != null) a.target = r.target;
  return a;
}

function messageRow(r) {
  return { id: r.id, author: r.author, to: r.recipient || null, body: r.body, replyTo: r.reply_to || null, createdAt: r.created_at };
}

// "gabriel-muse" -> person gabriel, kind muse. Ids without a dash are people.
function splitAuthor(id) {
  const i = String(id).lastIndexOf('-');
  if (i <= 0) return { person: id, kind: 'human' };
  const kind = id.slice(i + 1).toLowerCase();
  if (/^[a-z]$/.test(kind)) return { person: id, kind: 'human' }; // partner-a, partner-b
  return { person: id.slice(0, i), kind };
}

function agentRow(r, { admin = false } = {}) {
  const a = {
    id: r.id, person: r.person, kind: r.kind, canWrite: !!r.can_write,
    webhook: r.webhook_url ? { events: (r.webhook_events || 'messages').split(',') } : null,
    iconUrl: r.icon_file_id ? `/api/files/${r.icon_file_id}` : null,
    createdAt: r.created_at, lastSeenAt: r.last_seen_at || null,
  };
  if (admin && r.webhook_url) a.webhook.url = r.webhook_url;
  return a;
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
  if (b.assignedTo !== undefined && b.assignedTo !== null && b.assignedTo !== '' && !isAuthor(b.assignedTo)) return 'assignedTo must be a person or agent id, e.g. partner-b or partner-b-muse';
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

// Optional optimistic locking: send ifVersion (or If-Match) with an edit and
// it only applies if nobody changed the item since you read it.
function wantVersion(b) {
  if (b.ifVersion === undefined || b.ifVersion === null || b.ifVersion === '') return null;
  const v = Number(b.ifVersion);
  if (!Number.isInteger(v) || v < 1) throw bad('ifVersion must be the version number you last read');
  return v;
}
const conflict = (what, current) => Object.assign(new HubError(409, `${what} was changed by someone else since version you sent; here is the current one: read it and try again`), { current });

const isEntryOpen = (e) => !(e.type === 'task' && e.done) && !(e.items && e.items.length && e.items.every((i) => i.done));

const hub = {
  ENTRY_TYPES,
  AUTHOR_HINT,

  async dashboard() {
    const entries = (await db.all(`${ENTRY_SELECT} ORDER BY e.id ASC`)).map(entryRow);
    return { entries, expenseSummary: expenseSummary(entries) };
  },

  // events: each event once, as stored (a repeating one carries its rule).
  // With from and to (YYYY-MM-DD), also occurrences: one item per date in
  // that range, repeats worked out, sorted by date.
  async calendar({ from, to } = {}) {
    const events = (await db.all(`${EVENT_SELECT} ORDER BY date ASC, id ASC`)).map(eventRow);
    if (from === undefined && to === undefined) return { events };
    if (!DATE_RE.test(String(from)) || !DATE_RE.test(String(to)) || to < from) throw bad('from and to must both be YYYY-MM-DD, with to on or after from');
    const [fy, fm, fd] = from.split('-').map(Number);
    const [ty, tm, td] = to.split('-').map(Number);
    if ((Date.UTC(ty, tm - 1, td) - Date.UTC(fy, fm - 1, fd)) / 864e5 > 1100) throw bad('from and to can be at most 3 years apart');
    const occurrences = EhDates.expand(events, from, to)
      .filter((e) => (e.endDate || e.date) >= from && e.date <= to)
      .map(({ repeatText, skipDates, ...e }) => e);
    return { events, from, to, occurrences };
  },

  async activity(limit = 500) {
    const n = Math.max(1, Math.min(500, Number(limit) || 500));
    return { activity: (await db.all('SELECT * FROM activity ORDER BY id DESC LIMIT ?', n)).map(activityRow) };
  },

  // Dashboard + calendar + recent activity + recent messages in a single
  // round trip: the one call an agent needs to get its bearings. For an agent
  // key it also says who you are and what is waiting for you.
  async overview(activityLimit = 20, who = null) {
    const n = Math.max(1, Math.min(500, Number(activityLimit) || 20));
    const [entryRows, eventRows, actRows, msgRows, [top]] = await db.batch([
      { sql: `${ENTRY_SELECT} ORDER BY e.id ASC` },
      { sql: `${EVENT_SELECT} ORDER BY date ASC, id ASC` },
      { sql: 'SELECT * FROM activity ORDER BY id DESC LIMIT ?', args: [n] },
      { sql: 'SELECT * FROM messages ORDER BY id DESC LIMIT 20' },
      { sql: 'SELECT COALESCE(MAX(id), 0) AS id FROM activity' },
    ], 'read');
    const entries = entryRows.map(entryRow);
    const out = {
      entries, expenseSummary: expenseSummary(entries), events: eventRows.map(eventRow),
      recentActivity: actRows.map(activityRow), recentMessages: msgRows.map(messageRow).reverse(), cursor: top.id,
    };
    if (who && who.type === 'agent') {
      const me = [who.id, who.person].filter(Boolean);
      out.you = { id: who.id, person: who.person, kind: who.kind, canWrite: who.canWrite };
      out.forYou = {
        entries: entries.filter((e) => me.includes(e.assignedTo) && isEntryOpen(e)),
        messages: out.recentMessages.filter((m) => me.includes(m.to)),
      };
    }
    return out;
  },

  // What changed since a cursor (an activity id). An agent key that sends no
  // cursor gets everything since its own last call, and the hub remembers
  // where it got to, so each call returns only what is new.
  async changes({ since, limit = 200 } = {}, who = null) {
    const n = Math.max(1, Math.min(500, Number(limit) || 200));
    const own = who && who.type === 'agent';
    let from = Number(since);
    if (!Number.isInteger(from) || from < 0) {
      if (own) from = (await db.get('SELECT cursor FROM agents WHERE id = ?', who.id))?.cursor ?? 0;
      else from = 0;
    }
    const rows = await db.all('SELECT * FROM activity WHERE id > ? ORDER BY id ASC LIMIT ?', from, n + 1);
    const more = rows.length > n;
    const changes = rows.slice(0, n).map(activityRow);
    const cursor = changes.length ? changes[changes.length - 1].id : from;
    if (own && cursor !== from) await db.batch([{ sql: 'UPDATE agents SET cursor = MAX(cursor, ?) WHERE id = ?', args: [cursor, who.id] }]);
    if (own) for (const c of changes) c.mine = c.actor === who.id;
    return { changes, cursor, more };
  },

  // One round trip: insert ... RETURNING + activity log, as one transaction.
  async createEntry(b) {
    const err = validateEntryInput(b, true);
    if (err) throw bad(err);
    const items = Array.isArray(b.items) ? b.items.map((t) => ({ text: String(t), done: false })) : null;
    const [[row]] = await db.batch([
      {
        sql: `INSERT INTO entries
          (type, title, author, created_at, body, url, items, done, amount, currency, paid_by, chart_json, table_json, assigned_to)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *`,
        args: [b.type, b.title, b.author, now(),
          b.body ?? null, b.url ?? null, items ? JSON.stringify(items) : null,
          b.done ? 1 : 0, b.amount ?? null, b.currency ?? null, b.paidBy ?? null,
          b.chart ? JSON.stringify(b.chart) : null, b.table ? JSON.stringify(b.table) : null, b.assignedTo || null],
      },
      {
        sql: `${ACTIVITY_SQL.replace('VALUES (?, ?, ?, ?, ?)', "SELECT ?, 'added', ?, ?, 'entry:' || last_insert_rowid()")}`,
        args: [b.author, `added a ${b.type}: "${b.title}"${b.assignedTo ? ` for ${b.assignedTo}` : ''}`, now()],
      },
    ]);
    // House style nudge: a long, structured note should have been html.
    const hint = suggestType(b.type, b.body);
    return hint ? { entry: entryRow(row), hint } : { entry: entryRow(row) };
  },

  // Two round trips: read the current row, then update + log together. The
  // update only applies to the version that was read, so two agents editing
  // at once can't silently overwrite each other.
  async updateEntry(id, b) {
    const row = await db.get(`${ENTRY_SELECT} AND e.id = ?`, Number(id));
    if (!row) throw new HubError(404, 'entry not found');
    const err = validateEntryInput(b, false);
    if (err) throw bad(err);
    const want = wantVersion(b);
    if (want !== null && want !== (row.version ?? 1)) throw conflict('this entry', entryRow(row));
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
    if (b.assignedTo !== undefined) set('assigned_to', b.assignedTo || null);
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
    else if (b.assignedTo !== undefined && sets.length === 1) desc = b.assignedTo ? `handed "${row.title}" to ${b.assignedTo}` : `unassigned "${row.title}"`;
    const stmts = [];
    if (sets.length) {
      stmts.push({
        sql: `UPDATE entries SET ${sets.join(', ')}, version = version + 1, updated_at = ? WHERE id = ? AND version = ? AND deleted_at IS NULL`,
        args: [...vals, now(), row.id, row.version ?? 1],
      });
      // changes() is the UPDATE's row count: log only if it applied.
      stmts.push({ sql: `INSERT INTO activity (actor, action, description, created_at, target) SELECT ?, 'updated', ?, ?, ? WHERE changes() > 0`, args: [actor, desc, now(), `entry:${row.id}`] });
    } else {
      stmts.push(activityStmt(actor, 'updated', desc, `entry:${row.id}`));
    }
    stmts.push({ sql: `${ENTRY_SELECT} AND e.id = ?`, args: [row.id] });
    const out = await db.batch(stmts);
    const fresh = out[out.length - 1][0];
    if (!fresh) throw new HubError(404, 'entry not found');
    if (sets.length && (fresh.version ?? 1) !== (row.version ?? 1) + 1) throw conflict('this entry', entryRow(fresh));
    return { entry: entryRow(fresh) };
  },

  // Deleting moves the entry to the trash for TRASH_DAYS days; restore_entry
  // brings it back. One round trip: log from the row itself, then mark it.
  async deleteEntry(id, author) {
    const actor = isAuthor(author) ? author : null;
    const [, gone] = await db.batch([
      {
        sql: `INSERT INTO activity (actor, action, description, created_at, target)
          SELECT COALESCE(?, author), 'deleted', 'deleted a ' || type || ': "' || title || '"', ?, 'entry:' || id FROM entries WHERE id = ? AND deleted_at IS NULL`,
        args: [actor, now(), Number(id)],
      },
      { sql: 'UPDATE entries SET deleted_at = ?, version = version + 1 WHERE id = ? AND deleted_at IS NULL RETURNING id', args: [now(), Number(id)] },
    ]);
    if (!gone.length) throw new HubError(404, 'entry not found');
    return { ok: true };
  },

  async restoreEntry(id, author) {
    const actor = isAuthor(author) ? author : null;
    const [[row]] = await db.batch([
      { sql: `UPDATE entries SET deleted_at = NULL, version = version + 1, updated_at = ? WHERE id = ? AND deleted_at IS NOT NULL RETURNING id`, args: [now(), Number(id)] },
      {
        sql: `INSERT INTO activity (actor, action, description, created_at, target)
          SELECT COALESCE(?, author), 'restored', 'restored a ' || type || ': "' || title || '"', ?, 'entry:' || id FROM entries WHERE id = ? AND changes() > 0`,
        args: [actor, now(), Number(id)],
      },
    ]);
    if (!row) throw new HubError(404, 'no deleted entry with that id in the trash');
    return { entry: entryRow(await db.get(`${ENTRY_SELECT} AND e.id = ?`, Number(id))) };
  },

  async createEvent(b) {
    if (!b.title || typeof b.title !== 'string') throw bad('title is required');
    if (!b.date || !DATE_RE.test(b.date)) throw bad('date is required as YYYY-MM-DD');
    if (b.endDate && !DATE_RE.test(b.endDate)) throw bad('endDate must be YYYY-MM-DD');
    if (!isAuthor(b.author)) throw bad(AUTHOR_HINT);
    const rep = eventRepeatInput(b, b.date);
    if (b.skipDate !== undefined) rep.skip_dates = JSON.stringify([b.skipDate]);
    const repeatText = rep.repeat ? `, repeating ${EhDates.describeRepeat(JSON.parse(rep.repeat), b.date)}` : '';
    const [[ev]] = await db.batch([
      {
        sql: `INSERT INTO events (title, date, end_date, time, location, note, author, created_at, repeat, skip_dates)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *`,
        args: [b.title, b.date, b.endDate ?? null, b.time ?? null, b.location ?? null, b.note ?? null, b.author, now(), rep.repeat ?? null, rep.repeat ? rep.skip_dates ?? null : null],
      },
      {
        sql: `${ACTIVITY_SQL.replace('VALUES (?, ?, ?, ?, ?)', "SELECT ?, 'added', ?, ?, 'event:' || last_insert_rowid()")}`,
        args: [b.author, `added "${b.title}" to the calendar on ${b.date}${repeatText}`, now()],
      },
    ]);
    return { event: eventRow(ev) };
  },

  // One round trip: update (only the version that was read, if ifVersion was
  // sent), then log from the updated row (no row, no log).
  async updateEvent(id, b) {
    const fields = { title: 'title', date: 'date', endDate: 'end_date', time: 'time', location: 'location', note: 'note' };
    if (b.title !== undefined && (!b.title || typeof b.title !== 'string')) throw bad('title must be a non-empty string');
    if (b.date !== undefined && !DATE_RE.test(String(b.date))) throw bad('date must be YYYY-MM-DD');
    if (b.endDate !== undefined && b.endDate !== null && b.endDate !== '' && !DATE_RE.test(String(b.endDate))) throw bad('endDate must be YYYY-MM-DD, or null to clear it');
    const want = wantVersion(b);
    const sets = [];
    const vals = [];
    for (const [k, col] of Object.entries(fields)) {
      if (b[k] === undefined) continue;
      sets.push(`${col} = ?`);
      vals.push(b[k] === '' && k !== 'title' ? null : b[k]);
    }
    const rep = eventRepeatInput(b, b.date);
    for (const [col, v] of Object.entries(rep)) { sets.push(`${col} = ?`); vals.push(v); }
    // skipDate adds one date to the skip list without resending the rest.
    if (b.skipDate !== undefined) {
      if (b.skipDates !== undefined) throw bad('send skipDate (add one date) or skipDates (the whole list), not both');
      sets.push("skip_dates = json_insert(COALESCE(skip_dates, '[]'), '$[#]', ?)");
      vals.push(b.skipDate);
    }
    if (!sets.length) throw bad('nothing to change: send any of title, date, endDate, time, location, note, repeat, skipDate, skipDates');
    const actor = isAuthor(b.author) ? b.author : null;
    const onlySkip = b.skipDate !== undefined && sets.length === 1;
    const [[ev]] = await db.batch([
      {
        sql: `UPDATE events SET ${sets.join(', ')}, version = version + 1, updated_at = ?
          WHERE id = ? AND deleted_at IS NULL AND (? IS NULL OR version = ?) RETURNING *`,
        args: [...vals, now(), Number(id), want, want],
      },
      {
        sql: `INSERT INTO activity (actor, action, description, created_at, target)
          SELECT COALESCE(?, author), 'updated', COALESCE(? || ' of "' || title || '" on the calendar', 'updated "' || title || '" on the calendar (' || date || ')'), ?, 'event:' || id FROM events WHERE id = ? AND changes() > 0`,
        args: [actor, onlySkip ? `left out ${b.skipDate}` : null, now(), Number(id)],
      },
    ]);
    if (!ev) {
      const cur = await db.get(`${EVENT_SELECT} AND id = ?`, Number(id));
      if (cur && want !== null) throw conflict('this event', eventRow(cur));
      throw new HubError(404, 'event not found');
    }
    return { event: eventRow(ev) };
  },

  async deleteEvent(id, author) {
    const actor = isAuthor(author) ? author : null;
    const [, gone] = await db.batch([
      {
        sql: `INSERT INTO activity (actor, action, description, created_at, target)
          SELECT COALESCE(?, author), 'deleted', 'deleted "' || title || '" from the calendar (' || date || ')', ?, 'event:' || id FROM events WHERE id = ? AND deleted_at IS NULL`,
        args: [actor, now(), Number(id)],
      },
      { sql: 'UPDATE events SET deleted_at = ?, version = version + 1 WHERE id = ? AND deleted_at IS NULL RETURNING id', args: [now(), Number(id)] },
    ]);
    if (!gone.length) throw new HubError(404, 'event not found');
    return { ok: true };
  },

  async restoreEvent(id, author) {
    const actor = isAuthor(author) ? author : null;
    const [[row]] = await db.batch([
      { sql: 'UPDATE events SET deleted_at = NULL, version = version + 1, updated_at = ? WHERE id = ? AND deleted_at IS NOT NULL RETURNING *', args: [now(), Number(id)] },
      {
        sql: `INSERT INTO activity (actor, action, description, created_at, target)
          SELECT COALESCE(?, author), 'restored', 'restored "' || title || '" to the calendar (' || date || ')', ?, 'event:' || id FROM events WHERE id = ? AND changes() > 0`,
        args: [actor, now(), Number(id)],
      },
    ]);
    if (!row) throw new HubError(404, 'no deleted event with that id in the trash');
    return { event: eventRow(row) };
  },

  async trash() {
    const [entries, events] = await db.batch([
      { sql: `${ENTRY_FROM} WHERE e.deleted_at IS NOT NULL ORDER BY e.deleted_at DESC` },
      { sql: 'SELECT * FROM events WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC' },
    ], 'read');
    return { keptForDays: TRASH_DAYS, entries: entries.map(entryRow), events: events.map(eventRow) };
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
      {
        sql: `${ACTIVITY_SQL.replace('VALUES (?, ?, ?, ?, ?)', "SELECT ?, 'added', ?, ?, 'entry:' || last_insert_rowid()")}`,
        args: [who, `uploaded a file: "${fileName}"`, ts],
      },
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

  // --- message board --------------------------------------------------------
  // Humans post from the page, agents through the API. "to" is a person or
  // agent id, or empty for everyone. Agents with a webhook hear about new
  // messages right away (see webhooks.js); others see them in get_changes.
  async postMessage(b) {
    if (!isAuthor(b.author)) throw bad(AUTHOR_HINT);
    const body = typeof b.body === 'string' ? b.body.trim() : '';
    if (!body) throw bad('body is required');
    if (body.length > MAX_MESSAGE) throw bad(`messages can be up to ${MAX_MESSAGE} characters; put longer things in an entry`);
    const to = b.to || null;
    if (to !== null && !isAuthor(to)) throw bad('to must be a person or agent id, or empty for everyone');
    const replyTo = b.replyTo == null ? null : Number(b.replyTo);
    if (replyTo !== null && !(await db.get('SELECT id FROM messages WHERE id = ?', replyTo))) throw bad('replyTo must be the id of an existing message');
    const preview = body.length > 60 ? `${body.slice(0, 57)}...` : body;
    const [[row]] = await db.batch([
      { sql: 'INSERT INTO messages (author, recipient, body, reply_to, created_at) VALUES (?, ?, ?, ?, ?) RETURNING *', args: [b.author, to, body, replyTo, now()] },
      {
        sql: `${ACTIVITY_SQL.replace('VALUES (?, ?, ?, ?, ?)', "SELECT ?, 'posted', ?, ?, 'message:' || last_insert_rowid()")}`,
        args: [b.author, `${to ? `messaged ${to}` : 'posted a message'}: "${preview}"`, now()],
      },
    ]);
    return { message: messageRow(row) };
  },

  async messages({ since, limit = 50 } = {}) {
    const n = Math.max(1, Math.min(200, Number(limit) || 50));
    const from = Number(since);
    const rows = Number.isInteger(from) && from >= 0
      ? await db.all('SELECT * FROM messages WHERE id > ? ORDER BY id ASC LIMIT ?', from, n)
      : (await db.all('SELECT * FROM messages ORDER BY id DESC LIMIT ?', n)).reverse();
    return { messages: rows.map(messageRow) };
  },

  async message(id) {
    const r = await db.get('SELECT * FROM messages WHERE id = ?', Number(id));
    return r ? messageRow(r) : null;
  },

  // --- agents ---------------------------------------------------------------
  async agents({ admin = false } = {}) {
    return { agents: (await db.all('SELECT * FROM agents ORDER BY person, id')).map((r) => agentRow(r, { admin })) };
  },

  async registerAgent(b) {
    if (!isAuthor(b.id)) throw bad('id must be the agent\'s author id, "<person>-<agent>", e.g. partner-b-claude');
    if (await db.get('SELECT id FROM agents WHERE id = ?', b.id)) throw new HubError(409, `an agent called ${b.id} is already registered; update it, or remove it first`);
    const parts = splitAuthor(b.id);
    const person = b.person ? String(b.person) : parts.person;
    const kind = (b.kind ? String(b.kind) : parts.kind).toLowerCase();
    if (!isAuthor(person)) throw bad('person must be a short id, e.g. partner-b');
    const webhookUrl = b.webhookUrl ? checkWebhookUrl(b.webhookUrl) : null;
    const events = normaliseEvents(b.webhookEvents);
    const apiKey = `eh2_${crypto.randomBytes(24).toString('base64url')}`;
    const secret = webhookUrl ? crypto.randomBytes(24).toString('base64url') : null;
    const [[row]] = await db.batch([
      {
        sql: `INSERT INTO agents (id, person, kind, key_hash, can_write, webhook_url, webhook_secret, webhook_events, icon_file_id, cursor, created_at)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, (SELECT COALESCE(MAX(id), 0) FROM activity), ?) RETURNING *`,
        args: [b.id, person, kind, sha256(apiKey), b.canWrite === false ? 0 : 1, webhookUrl, secret, events, b.iconFileId ?? null, now()],
      },
      activityStmt(b.registeredBy || 'admin', 'added', `registered the agent ${b.id}${b.canWrite === false ? ' (read-only)' : ''}`, `agent:${b.id}`),
    ]);
    await loadAgents();
    const out = { agent: agentRow(row, { admin: true }), apiKey, note: 'Give this key to the agent. It is shown once; the hub keeps only a hash.' };
    if (secret) out.webhookSecret = secret;
    return out;
  },

  // Admin can change anything; an agent can change its own webhook.
  async updateAgent(id, b, { admin = false } = {}) {
    const row = await db.get('SELECT * FROM agents WHERE id = ?', String(id));
    if (!row) throw new HubError(404, 'agent not found');
    const sets = [];
    const vals = [];
    const set = (col, v) => { sets.push(`${col} = ?`); vals.push(v); };
    const out = {};
    if (admin) {
      if (b.person !== undefined) { if (!isAuthor(b.person)) throw bad('person must be a short id'); set('person', b.person); }
      if (b.kind !== undefined) set('kind', String(b.kind).toLowerCase());
      if (b.canWrite !== undefined) set('can_write', b.canWrite ? 1 : 0);
      if (b.iconFileId !== undefined) set('icon_file_id', b.iconFileId ?? null);
      if (b.rotateKey) { out.apiKey = `eh2_${crypto.randomBytes(24).toString('base64url')}`; set('key_hash', sha256(out.apiKey)); }
    }
    if (b.webhookUrl !== undefined) {
      const url = b.webhookUrl ? checkWebhookUrl(b.webhookUrl) : null;
      set('webhook_url', url);
      if (url && (!row.webhook_secret || b.rotateWebhookSecret)) { out.webhookSecret = crypto.randomBytes(24).toString('base64url'); set('webhook_secret', out.webhookSecret); }
      if (!url) set('webhook_secret', null);
    } else if (b.rotateWebhookSecret && row.webhook_url) {
      out.webhookSecret = crypto.randomBytes(24).toString('base64url'); set('webhook_secret', out.webhookSecret);
    }
    if (b.webhookEvents !== undefined) set('webhook_events', normaliseEvents(b.webhookEvents));
    if (!sets.length) throw bad(admin ? 'nothing to change' : 'an agent can change its own webhookUrl, webhookEvents and rotateWebhookSecret');
    const [[fresh]] = await db.batch([{ sql: `UPDATE agents SET ${sets.join(', ')} WHERE id = ? RETURNING *`, args: [...vals, row.id] }]);
    await loadAgents();
    return { agent: agentRow(fresh, { admin: true }), ...out };
  },

  async removeAgent(id, by = 'admin') {
    const [gone] = await db.batch([
      { sql: 'DELETE FROM agents WHERE id = ? RETURNING id', args: [String(id)] },
      { sql: `INSERT INTO activity (actor, action, description, created_at, target) SELECT ?, 'deleted', ?, ?, ? WHERE changes() > 0`, args: [by, `removed the agent ${id}; its key no longer works`, now(), `agent:${id}`] },
    ]);
    if (!gone.length) throw new HubError(404, 'agent not found');
    await loadAgents();
    return { ok: true };
  },

  // --- housekeeping ---------------------------------------------------------
  // Empty the trash of anything older than TRASH_DAYS, drop file bytes no
  // entry or agent icon points at, and forget day-old idempotency keys.
  async purge() {
    const cutoff = new Date(Date.now() - TRASH_DAYS * 864e5).toISOString();
    await db.batch([
      { sql: 'DELETE FROM entries WHERE deleted_at IS NOT NULL AND deleted_at < ?', args: [cutoff] },
      { sql: 'DELETE FROM events WHERE deleted_at IS NOT NULL AND deleted_at < ?', args: [cutoff] },
      { sql: `DELETE FROM files WHERE id NOT IN (SELECT file_id FROM entries WHERE file_id IS NOT NULL)
          AND id NOT IN (SELECT icon_file_id FROM agents WHERE icon_file_id IS NOT NULL)` },
      { sql: 'DELETE FROM idempotency WHERE created_at < ?', args: [new Date(Date.now() - 864e5).toISOString()] },
    ]);
  },
};

function normaliseEvents(v) {
  if (v === undefined || v === null || v === '') return 'messages';
  const list = (Array.isArray(v) ? v : String(v).split(',')).map((s) => String(s).trim().toLowerCase()).filter(Boolean);
  for (const e of list) if (!['messages', 'changes'].includes(e)) throw bad('webhookEvents can contain "messages" and "changes"');
  return [...new Set(list)].join(',') || 'messages';
}

// Retry-safe writes. A write sent with an idempotency key (header
// Idempotency-Key, or idempotencyKey in the body / tool args) runs once; a
// retry with the same key gets the first result back instead of a duplicate.
// Keys are per caller and remembered for a day.
async function idempotent(who, key, fn) {
  if (!key) return { status: 0, body: await fn() };
  const k = String(key);
  if (k.length > 200) throw bad('idempotency key is too long (200 characters max)');
  const scoped = `${who && who.id ? who.id : who ? who.type : 'anon'}:${k}`;
  const hit = await db.get('SELECT status, response FROM idempotency WHERE key = ?', scoped);
  if (hit) return { status: hit.status, body: JSON.parse(hit.response), replayed: true };
  const body = await fn();
  await db.batch([{ sql: 'INSERT OR IGNORE INTO idempotency (key, status, response, created_at) VALUES (?, ?, ?, ?)', args: [scoped, 200, JSON.stringify(body), now()] }]);
  return { status: 0, body };
}

// Webhooks: after any write, the notifier reads activity it hasn't sent yet
// and posts it to every agent that asked (see webhooks.js).
const notifier = makeNotifier({
  db, hub,
  agents: () => [...agentsByHash.values()],
  activityRow,
});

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
mountMcp(app, { hub, principalForKey, HubError, idempotent, notifier, asWho });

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
// Always revalidate the page's own files (a cheap 304 when unchanged), so
// everyone gets the new version right after a deploy.
app.use(express.static(path.join(__dirname, 'public'), { setHeaders: (res) => res.setHeader('Cache-Control', 'no-cache') }));

// --- REST API -------------------------------------------------------------
// Thin wrappers over the hub operations above. Shapes are unchanged from the
// original API, so existing agents (Muse) keep working as-is.
const send = (status, fn) => ah(async (req, res) => res.status(status).json(await fn(req)));
// Writes: retry-safe when an Idempotency-Key is sent, and they wake the
// webhook dispatcher afterwards.
const write = (status, fn) => ah(async (req, res) => {
  const key = req.method === 'POST' ? (req.get('Idempotency-Key') || (req.body && req.body.idempotencyKey)) : null;
  const out = await idempotent(req.who, key, () => fn(req));
  notifier.kick();
  if (out.replayed) res.set('Idempotent-Replayed', 'true');
  res.status(out.replayed ? 200 : status).json(out.body);
});
// If-Match: "3" (or W/"3") is the header form of ifVersion.
function editBody(req) {
  const b = asWho(req.who, req.body);
  const m = /^(?:W\/)?"?(\d+)"?$/.exec(req.get('If-Match') || '');
  if (m && b.ifVersion === undefined) b.ifVersion = Number(m[1]);
  return b;
}
const deleter = (req) => asWho(req.who, { author: req.body?.author ?? req.query.author }).author;

// The message board is the one thing humans write. A signed-in browser may
// post as a person (not as a registered agent); the JSON content type and
// same-origin check stop other sites from posting with the cookie.
function requireMessageAuth(req, res, next) {
  const who = principalForKey(bearer(req));
  if (who) {
    if (!who.canWrite) return res.status(403).json({ error: 'this key is read-only' });
    req.who = who;
    return next();
  }
  if (!hasSession(req)) return res.status(401).json({ error: 'unauthorized' });
  const origin = req.get('Origin');
  if (!req.is('application/json') || (origin && new URL(origin).host !== req.get('host'))) return res.status(403).json({ error: 'post messages from the hub page' });
  const author = req.body && req.body.author;
  if (!isAuthor(author)) return res.status(400).json({ error: 'say who is posting: author, e.g. partner-a' });
  if ([...agentsByHash.values()].some((a) => a.id === author)) return res.status(403).json({ error: 'a person cannot post as a registered agent' });
  req.who = { type: 'human', id: author, canWrite: false };
  return next();
}

app.get('/api/health', (req, res) => res.json({ ok: true, service: 'eh-two-eh' }));
app.get('/api/dashboard', requireApiAuth, send(200, () => hub.dashboard()));
app.get('/api/calendar', requireApiAuth, send(200, (req) => hub.calendar({ from: req.query.from, to: req.query.to })));
app.get('/api/activity', requireApiAuth, send(200, (req) => hub.activity(req.query.limit)));
app.get('/api/overview', requireApiAuth, send(200, (req) => hub.overview(req.query.activityLimit, req.who)));
app.get('/api/changes', requireApiAuth, send(200, (req) => hub.changes({ since: req.query.since, limit: req.query.limit }, req.who)));
app.get('/api/trash', requireApiAuth, send(200, () => hub.trash()));

app.post('/api/entries', requireApiKey, write(201, (req) => hub.createEntry(asWho(req.who, req.body))));
app.patch('/api/entries/:id', requireApiKey, write(200, (req) => hub.updateEntry(req.params.id, editBody(req))));
app.delete('/api/entries/:id', requireApiKey, write(200, (req) => hub.deleteEntry(req.params.id, deleter(req))));
app.post('/api/entries/:id/restore', requireApiKey, write(200, (req) => hub.restoreEntry(req.params.id, deleter(req))));
app.post('/api/events', requireApiKey, write(201, (req) => hub.createEvent(asWho(req.who, req.body))));
app.patch('/api/events/:id', requireApiKey, write(200, (req) => hub.updateEvent(req.params.id, editBody(req))));
app.delete('/api/events/:id', requireApiKey, write(200, (req) => hub.deleteEvent(req.params.id, deleter(req))));
app.post('/api/events/:id/restore', requireApiKey, write(200, (req) => hub.restoreEvent(req.params.id, deleter(req))));

app.get('/api/messages', requireApiAuth, send(200, (req) => hub.messages({ since: req.query.since, limit: req.query.limit })));
app.post('/api/messages', requireMessageAuth, write(201, (req) => hub.postMessage({ ...asWho(req.who, req.body), author: req.who.type === 'admin' ? req.body.author : req.who.id })));

// Agents: anyone signed in can see who is connected; only the hub key can
// register, change or remove agents. An agent can see itself and set its
// own webhook through /api/me.
const withDelivery = (a) => ({ ...a, lastWebhook: notifier.status(a.id) });
app.get('/api/agents', requireApiAuth, send(200, async (req) => {
  const { agents } = await hub.agents({ admin: req.who.type === 'admin' });
  return { agents: req.who.type === 'admin' ? agents.map(withDelivery) : agents };
}));
app.post('/api/agents', requireAdmin, write(201, (req) => hub.registerAgent({ ...req.body, registeredBy: isAuthor(req.body?.author) ? req.body.author : 'admin' })));
app.patch('/api/agents/:id', requireAdmin, write(200, (req) => hub.updateAgent(req.params.id, req.body || {}, { admin: true })));
app.delete('/api/agents/:id', requireAdmin, write(200, (req) => hub.removeAgent(req.params.id, isAuthor(req.body?.author ?? req.query.author) ? (req.body?.author ?? req.query.author) : 'admin')));
app.get('/api/me', requireApiAuth, send(200, async (req) => {
  if (req.who.type !== 'agent') return { you: req.who };
  const { agents } = await hub.agents();
  return { you: withDelivery(agents.find((a) => a.id === req.who.id)) };
}));
app.patch('/api/me', requireApiAuth, write(200, (req) => {
  if (req.who.type !== 'agent') throw new HubError(403, 'only an agent key has its own settings; the hub key uses /api/agents/:id');
  return hub.updateAgent(req.who.id, req.body || {}, { admin: false });
}));

// File upload: multipart form-data (field "file") OR JSON {fileName, mimeType, dataBase64}.
app.post('/api/files', requireApiKey, upload.single('file'), write(201, (req) => {
  const b = asWho(req.who, req.body);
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
  if (err && err.type === 'entity.parse.failed') {
    if (req.path.startsWith('/mcp')) return res.status(400).json({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error: body is not valid JSON' } });
    return res.status(400).json({ error: 'invalid JSON body' });
  }
  if (err && err.code === 'LIMIT_FILE_SIZE') return res.status(413).json({ error: tooBig(MAX_FILE_BYTES + 1).message.replace(/^file too large: [\d.]+ MB; /, 'file too large; ') });
  if (err && err.type === 'entity.too.large') return res.status(413).json({ error: `request body too large; files can be up to ${MAX_FILE_MB} MB` });
  if (err instanceof HubError || (Number.isInteger(err && err.status) && err.status >= 400 && err.status < 500)) {
    return res.status(err.status).json(err.current ? { error: err.message, current: err.current } : { error: err.message });
  }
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
    await migrate();
    await loadAgents();
    await notifier.init();
  } catch (err) {
    console.error('[eh-two-eh] FATAL: could not connect to the database. ' +
      (USE_TURSO
        ? 'Check TURSO_DATABASE_URL and TURSO_AUTH_TOKEN — the Turso database must exist and the token must be valid.'
        : 'Check that the data directory is writable.') +
      ` (${err.message})`);
    process.exit(1);
  }
  // Empty the trash of old items now and every six hours.
  const tidy = () => hub.purge().catch((err) => console.error('[eh-two-eh] purge failed:', err.message));
  tidy();
  setInterval(tidy, 6 * 60 * 60 * 1000).unref();
  app.listen(PORT, () => console.log(`[eh-two-eh] listening on http://localhost:${PORT} (database: ${USE_TURSO ? 'turso' : 'local sqlite'})`));
}

main();
