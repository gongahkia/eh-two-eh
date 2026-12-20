// eh-two-eh — a shared hub for two people and any number of AI agents.
// Single Node service: serves the static frontend, a REST API and an MCP
// endpoint, all backed by SQLite. Humans read the page; agents write.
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
const net = require('net');
const express = require('express');
const cookieParser = require('cookie-parser');
const multer = require('multer');
const { suggestType } = require('./guide');
const { mountMcp } = require('./mcp');
const { mountDocs } = require('./docs');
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
    webhook_url TEXT, -- unused since webhooks were removed; kept so existing databases match
    webhook_secret TEXT,
    webhook_events TEXT,
    icon_file_id INTEGER,
    cursor INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_seen_at TEXT
  );
  -- Remembered results of writes sent with an idempotency key, so a retried
  -- request returns the first result instead of saving a duplicate.
  CREATE TABLE IF NOT EXISTS idempotency (
    key TEXT PRIMARY KEY,
    status INTEGER NOT NULL,
    response TEXT NOT NULL,
    created_at TEXT NOT NULL
  );
  -- Links between dashboard entries and calendar events (many to many), so a
  -- card can open its event and an event its details. Added after the first
  -- release; a new table, so existing data is untouched.
  CREATE TABLE IF NOT EXISTS entry_events (
    entry_id INTEGER NOT NULL,
    event_id INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (entry_id, event_id)
  );
  CREATE INDEX IF NOT EXISTS entry_events_event ON entry_events (event_id);
  -- The monthly calendar clear-out: one row per month. The first agent shown
  -- the question holds it for a few days (offered_to), and the first decision
  -- recorded settles the month for everyone. Added after the first release.
  CREATE TABLE IF NOT EXISTS housekeeping (
    month TEXT PRIMARY KEY,
    offered_to TEXT,
    offered_at TEXT,
    decision TEXT,
    decided_by TEXT,
    decided_at TEXT,
    cleared INTEGER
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
  ['entries', 'pinned', 'INTEGER NOT NULL DEFAULT 0'], // pinned cards come first
  ['entries', 'position', 'REAL'], // set by reorder; NULL keeps the old id order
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
//   human — the site-password session in the browser: reads only.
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
// Pin and reorder: a key that may write, or the browser session. These two
// are the only writes the page can make. Session writes must be JSON from the
// page's own origin, so another site can't make them with the cookie.
function requireArrange(req, res, next) {
  const k = principalForKey(bearer(req));
  if (k) {
    if (!k.canWrite) return res.status(403).json({ error: 'this key is read-only' });
    req.who = k;
    return next();
  }
  if (!hasSession(req)) return res.status(401).json({ error: 'unauthorized' });
  if (!req.is('application/json')) return res.status(415).json({ error: 'send JSON' });
  const origin = req.get('Origin');
  let sameHost = true;
  if (origin) { try { sameHost = new URL(origin).host === req.get('host'); } catch { sameHost = false; } }
  if (!sameHost) return res.status(403).json({ error: 'cross-origin request refused' });
  req.who = { type: 'human', id: null, canWrite: true };
  return next();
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
// Dashboard order: pinned first, then any order set by reorder, then oldest
// first. Never reordered = every position NULL = plain id order, as before.
const ENTRY_ORDER = 'ORDER BY e.pinned DESC, e.position IS NULL, e.position, e.id';
const MAX_ORDER = 1000;
const EVENT_SELECT = 'SELECT * FROM events WHERE deleted_at IS NULL';
// Links between live entries and live events. A link to something in the
// trash is hidden, and comes back when it is restored.
const LINKS_SQL = `SELECT l.entry_id, l.event_id FROM entry_events l
  JOIN entries e ON e.id = l.entry_id AND e.deleted_at IS NULL
  JOIN events v ON v.id = l.event_id AND v.deleted_at IS NULL ORDER BY l.entry_id, l.event_id`;
const ENTRY_LINKS_SQL = 'SELECT l.event_id AS id FROM entry_events l JOIN events v ON v.id = l.event_id AND v.deleted_at IS NULL WHERE l.entry_id = ? ORDER BY l.event_id';
const EVENT_LINKS_SQL = 'SELECT l.entry_id AS id FROM entry_events l JOIN entries e ON e.id = l.entry_id AND e.deleted_at IS NULL WHERE l.event_id = ? ORDER BY l.entry_id';
const MAX_LINKS = 50;
// eventIds on entries, entryIds on events; only when there are any, so an
// unlinked item looks as it always has.
function withLinks(entries, events, links) {
  const byEntry = new Map(), byEvent = new Map();
  for (const { entry_id: en, event_id: ev } of links) {
    (byEntry.get(Number(en)) || byEntry.set(Number(en), []).get(Number(en))).push(Number(ev));
    (byEvent.get(Number(ev)) || byEvent.set(Number(ev), []).get(Number(ev))).push(Number(en));
  }
  for (const e of entries) if (byEntry.has(e.id)) e.eventIds = byEntry.get(e.id);
  for (const v of events) if (byEvent.has(v.id)) v.entryIds = byEvent.get(v.id);
}
const setLinks = (item, key, rows) => { const ids = rows.map((r) => Number(r.id)); if (ids.length) item[key] = ids; return item; };
// A list of ids to link to: positive integers, at most MAX_LINKS.
function linkIds(v, name) {
  if (v === undefined) return undefined;
  if (v === null) return [];
  if (!Array.isArray(v) || v.length > MAX_LINKS || v.some((x) => !Number.isInteger(Number(x)) || Number(x) < 1)) {
    throw bad(`${name} must be a list of ids (at most ${MAX_LINKS}); [] removes every link`);
  }
  return [...new Set(v.map(Number))];
}
// Every id must be a live event (or entry), or the write is refused.
async function checkLinked(table, ids) {
  if (!ids || !ids.length) return;
  const rows = await db.all(`SELECT id FROM ${table} WHERE deleted_at IS NULL AND id IN (${ids.map(() => '?').join(', ')})`, ...ids);
  const have = new Set(rows.map((r) => Number(r.id)));
  const missing = ids.filter((i) => !have.has(i));
  if (missing.length) throw bad(`no ${table === 'events' ? 'calendar event' : 'dashboard entry'} with id ${missing.join(', ')}; ${table === 'events' ? 'get_calendar' : 'get_dashboard'} lists them`);
}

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
  if (r.pinned) e.pinned = true; // only when pinned, so other entries look as they always have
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

// "gabriel-muse" -> person gabriel, kind muse. Ids without a dash are people.
function splitAuthor(id) {
  const i = String(id).lastIndexOf('-');
  if (i <= 0) return { person: id, kind: 'human' };
  const kind = id.slice(i + 1).toLowerCase();
  if (/^[a-z]$/.test(kind)) return { person: id, kind: 'human' }; // partner-a, partner-b
  return { person: id.slice(0, i), kind };
}

function agentRow(r) {
  const a = {
    id: r.id, person: r.person, kind: r.kind, canWrite: !!r.can_write,
    iconUrl: r.icon_file_id ? `/api/files/${r.icon_file_id}` : null,
    createdAt: r.created_at, lastSeenAt: r.last_seen_at || null,
  };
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
  if (b.pinned !== undefined && typeof b.pinned !== 'boolean') return 'pinned must be true or false';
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

// --- monthly clear-out ------------------------------------------------------
// At the start of each month, events that ended before the 1st (a repeat
// only once it has stopped repeating) can be cleared, if a user says so.
// One agent is asked at a time: whoever is shown the question first holds it
// for OFFER_DAYS; if their user hasn't answered by then, the next agent asks.
const HUB_TZ = process.env.HUB_TIMEZONE || 'Asia/Singapore';
const OFFER_DAYS = 3;
function thisMonth() {
  const p = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone: HUB_TZ, year: 'numeric', month: '2-digit' }).formatToParts(new Date()).map((x) => [x.type, x.value]));
  return `${p.year}-${p.month}`;
}
// Ended before cutoff: no date of it (multi-day ones by their last day) is on or after cutoff.
const isPast = (ev, cutoff) => EhDates.occurrences(ev, cutoff, '9999-12-31', 1).length === 0;
const asker = (who) => (who && who.type === 'agent' ? who.id : 'hub-key');
const canBeAsked = (who) => !!who && (who.type === 'agent' || who.type === 'admin') && who.canWrite;

const isEntryOpen = (e) => !(e.type === 'task' && e.done) && !(e.items && e.items.length && e.items.every((i) => i.done));

const hub = {
  ENTRY_TYPES,
  AUTHOR_HINT,

  async dashboard() {
    const [rows, links] = await db.batch([{ sql: `${ENTRY_SELECT} ${ENTRY_ORDER}` }, { sql: LINKS_SQL }], 'read');
    const entries = rows.map(entryRow);
    withLinks(entries, [], links);
    return { entries, expenseSummary: expenseSummary(entries) };
  },

  // events: each event once, as stored (a repeating one carries its rule).
  // With from and to (YYYY-MM-DD), also occurrences: one item per date in
  // that range, repeats worked out, sorted by date.
  async calendar({ from, to } = {}) {
    const [rows, links] = await db.batch([{ sql: `${EVENT_SELECT} ORDER BY date ASC, id ASC` }, { sql: LINKS_SQL }], 'read');
    const events = rows.map(eventRow);
    withLinks([], events, links);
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

  // Dashboard + calendar + recent activity in a single
  // round trip: the one call an agent needs to get its bearings. For an agent
  // key it also says who you are and what is waiting for you.
  async overview(activityLimit = 20, who = null) {
    const n = Math.max(1, Math.min(500, Number(activityLimit) || 20));
    const [entryRows, eventRows, actRows, [top], links] = await db.batch([
      { sql: `${ENTRY_SELECT} ${ENTRY_ORDER}` },
      { sql: `${EVENT_SELECT} ORDER BY date ASC, id ASC` },
      { sql: 'SELECT * FROM activity ORDER BY id DESC LIMIT ?', args: [n] },
      { sql: 'SELECT COALESCE(MAX(id), 0) AS id FROM activity' },
      { sql: LINKS_SQL },
    ], 'read');
    const entries = entryRows.map(entryRow);
    const events = eventRows.map(eventRow);
    withLinks(entries, events, links);
    const out = {
      entries, expenseSummary: expenseSummary(entries), events,
      recentActivity: actRows.map(activityRow), cursor: top.id,
    };
    const ask = await hub.housekeepingNotice(who, out.events);
    if (ask) out.housekeeping = ask;
    if (who && who.type === 'agent') {
      const me = [who.id, who.person].filter(Boolean);
      out.you = { id: who.id, person: who.person, kind: who.kind, canWrite: who.canWrite };
      out.forYou = { entries: entries.filter((e) => me.includes(e.assignedTo) && isEntryOpen(e)) };
    }
    return out;
  },

  // What changed since a cursor (an activity id).
  //
  // With an agent's own key and no since, the hub keeps the agent's place:
  // it returns everything after the agent's bookmark, made by anyone else
  // (includeMine adds the agent's own), and does NOT move the bookmark.
  // The agent moves it with markChangesSeen(cursor) once it has passed the
  // changes on, so nothing is lost if a conversation ends half-way: until
  // then the same changes come back. With the hub key, pass since.
  async changes({ since, limit = 200, includeMine = false } = {}, who = null) {
    const n = Math.max(1, Math.min(500, Number(limit) || 200));
    const own = who && who.type === 'agent';
    let from = Number(since);
    const useBookmark = !(Number.isInteger(from) && from >= 0);
    if (useBookmark) from = own ? ((await db.get('SELECT cursor FROM agents WHERE id = ?', who.id))?.cursor ?? 0) : 0;
    const mine = own && !(includeMine === true || includeMine === 'true');
    const [rows, [top]] = await db.batch([
      { sql: `SELECT * FROM activity WHERE id > ?${mine ? ' AND actor != ?' : ''} ORDER BY id ASC LIMIT ?`, args: mine ? [from, who.id, n + 1] : [from, n + 1] },
      { sql: 'SELECT COALESCE(MAX(id), 0) AS id FROM activity' },
    ], 'read');
    const more = rows.length > n;
    const changes = rows.slice(0, n).map(activityRow);
    if (own && !mine) for (const c of changes) c.mine = c.actor === who.id;
    // cursor: everything up to here has been looked at (including the
    // agent's own changes, which are left out but need no flagging).
    const cursor = more ? changes[changes.length - 1].id : Math.max(from, Number(top.id));
    const out = { changes, cursor, more };
    const ask = await hub.housekeepingNotice(who);
    if (ask) out.housekeeping = ask;
    if (own && useBookmark) out.next = changes.length || cursor > from
      ? 'Tell your user about these, then send this cursor to POST /api/changes/seen (MCP: mark_changes_seen) so they are not shown again.'
      : 'Nothing new.';
    return out;
  },

  // Move an agent's bookmark forward to cursor (never back, never past the
  // newest change).
  async markChangesSeen(cursor, who) {
    if (!who || who.type !== 'agent') throw new HubError(403, 'only an agent\'s own key has a bookmark; with the hub key, keep the cursor yourself and pass it as since');
    const c = Number(cursor);
    if (!Number.isInteger(c) || c < 0) throw bad('cursor must be the cursor from getChanges');
    const [[row]] = await db.batch([{
      sql: 'UPDATE agents SET cursor = MAX(cursor, MIN(?, (SELECT COALESCE(MAX(id), 0) FROM activity))) WHERE id = ? RETURNING cursor',
      args: [c, who.id],
    }]);
    if (!row) throw new HubError(404, 'agent not found');
    return { ok: true, seenUpTo: row.cursor };
  },

  // One round trip: insert ... RETURNING + activity log, as one transaction.
  //
  // eventIds links it to calendar events. event (an object like add_event's
  // input) first adds that event, then links the entry to it: a plan and
  // its date in one call.
  async createEntry(b) {
    const err = validateEntryInput(b, true);
    if (err) throw bad(err);
    let eventIds = linkIds(b.eventIds, 'eventIds') || [];
    if (b.event !== undefined && (b.event === null || typeof b.event !== 'object' || Array.isArray(b.event))) throw bad('event must be an object like add_event takes: {date, endDate?, time?, location?, note?, repeat?, title?}');
    await checkLinked('events', eventIds);
    let event;
    if (b.event) {
      const { entryIds, ...ev } = b.event;
      ({ event } = await hub.createEvent({ title: b.title, ...ev, author: b.author }));
      eventIds = [...new Set([...eventIds, event.id])];
    }
    const items = Array.isArray(b.items) ? b.items.map((t) => ({ text: String(t), done: false })) : null;
    const ts = now();
    const [[row]] = await db.batch([
      {
        sql: `INSERT INTO entries
          (type, title, author, created_at, body, url, items, done, amount, currency, paid_by, chart_json, table_json, assigned_to, pinned)
          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *`,
        args: [b.type, b.title, b.author, now(),
          b.body ?? null, b.url ?? null, items ? JSON.stringify(items) : null,
          b.done ? 1 : 0, b.amount ?? null, b.currency ?? null, b.paidBy ?? null,
          b.chart ? JSON.stringify(b.chart) : null, b.table ? JSON.stringify(b.table) : null, b.assignedTo || null, b.pinned ? 1 : 0],
      },
      {
        sql: `${ACTIVITY_SQL.replace('VALUES (?, ?, ?, ?, ?)', "SELECT ?, 'added', ?, ?, 'entry:' || last_insert_rowid()")}`,
        args: [b.author, `added a ${b.type}: "${b.title}"${b.assignedTo ? ` for ${b.assignedTo}` : ''}`, now()],
      },
      // The new entry has the highest id: the batch is one transaction.
      ...eventIds.map((ev) => ({ sql: 'INSERT OR IGNORE INTO entry_events (entry_id, event_id, created_at) VALUES ((SELECT MAX(id) FROM entries), ?, ?)', args: [ev, ts] })),
    ]);
    const entry = entryRow(row);
    if (eventIds.length) entry.eventIds = eventIds;
    const out = { entry };
    if (event) out.event = { ...event, entryIds: [entry.id] };
    // House style nudge: a long, structured note should have been html.
    const hint = suggestType(b.type, b.body);
    if (hint) out.hint = hint;
    return out;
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
    const relink = linkIds(b.eventIds, 'eventIds');
    await checkLinked('events', relink);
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
    else if (relink && !sets.length) desc = relink.length ? `linked "${row.title}" to ${relink.length === 1 ? 'a calendar event' : `${relink.length} calendar events`}` : `unlinked "${row.title}" from the calendar`;
    const stmts = [];
    const ver = row.version ?? 1;
    if (sets.length || relink) {
      stmts.push({
        sql: `UPDATE entries SET ${[...sets, 'version = version + 1', 'updated_at = ?'].join(', ')} WHERE id = ? AND version = ? AND deleted_at IS NULL`,
        args: [...vals, now(), row.id, ver],
      });
      // changes() is the UPDATE's row count: log only if it applied.
      stmts.push({ sql: `INSERT INTO activity (actor, action, description, created_at, target) SELECT ?, 'updated', ?, ?, ? WHERE changes() > 0`, args: [actor, desc, now(), `entry:${row.id}`] });
      if (relink) {
        // Relink only if this update applied (the version moved on by one).
        const applied = 'EXISTS (SELECT 1 FROM entries WHERE id = ? AND version = ?)';
        stmts.push({ sql: `DELETE FROM entry_events WHERE entry_id = ? AND ${applied}`, args: [row.id, row.id, ver + 1] });
        for (const ev of relink) stmts.push({ sql: `INSERT OR IGNORE INTO entry_events (entry_id, event_id, created_at) SELECT ?, ?, ? WHERE ${applied}`, args: [row.id, ev, now(), row.id, ver + 1] });
      }
    } else {
      stmts.push(activityStmt(actor, 'updated', desc, `entry:${row.id}`));
    }
    stmts.push({ sql: `${ENTRY_SELECT} AND e.id = ?`, args: [row.id] });
    stmts.push({ sql: ENTRY_LINKS_SQL, args: [row.id] });
    const out = await db.batch(stmts);
    const fresh = out[out.length - 2][0];
    if (!fresh) throw new HubError(404, 'entry not found');
    if ((sets.length || relink) && (fresh.version ?? 1) !== ver + 1) throw conflict('this entry', entryRow(fresh));
    return { entry: setLinks(entryRow(fresh), 'eventIds', out[out.length - 1]) };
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

  // Pin or unpin a card. Arrangement, not content: the version is left alone,
  // so it never makes another agent's edit conflict.
  async pinEntry(id, pinned, author) {
    if (typeof pinned !== 'boolean') throw bad('pinned must be true or false');
    if (!isAuthor(author)) throw bad(AUTHOR_HINT);
    const p = pinned ? 1 : 0;
    const [, , [row], links] = await db.batch([
      { sql: 'UPDATE entries SET pinned = ? WHERE id = ? AND deleted_at IS NULL AND pinned != ?', args: [p, Number(id), p] },
      {
        sql: `INSERT INTO activity (actor, action, description, created_at, target)
          SELECT ?, 'updated', ? || ' "' || title || '"', ?, 'entry:' || id FROM entries WHERE id = ? AND changes() > 0`,
        args: [author, pinned ? 'pinned' : 'unpinned', now(), Number(id)],
      },
      { sql: `${ENTRY_SELECT} AND e.id = ?`, args: [Number(id)] },
      { sql: ENTRY_LINKS_SQL, args: [Number(id)] },
    ]);
    if (!row) throw new HubError(404, 'entry not found');
    return { entry: setLinks(entryRow(row), 'eventIds', links) };
  },

  // Put the listed entries first, in that order; the rest keep their order
  // behind them. Pinned cards still come before unpinned ones. Versions are
  // left alone (see pinEntry).
  async reorderEntries(ids, author) {
    if (!Array.isArray(ids) || !ids.length || ids.length > MAX_ORDER || ids.some((x) => !Number.isInteger(Number(x)) || Number(x) < 1)) {
      throw bad(`ids must be a non-empty list of dashboard entry ids (at most ${MAX_ORDER}), in the order they should appear`);
    }
    if (!isAuthor(author)) throw bad(AUTHOR_HINT);
    const want = [...new Set(ids.map(Number))];
    await checkLinked('entries', want);
    const rows = await db.all(`SELECT e.id FROM entries e WHERE e.deleted_at IS NULL ${ENTRY_ORDER}`);
    const order = [...want, ...rows.map((r) => Number(r.id)).filter((i) => !want.includes(i))];
    await db.batch([
      ...order.map((eid, i) => ({ sql: 'UPDATE entries SET position = ? WHERE id = ?', args: [i + 1, eid] })),
      activityStmt(author, 'updated', 'reordered the dashboard'),
    ]);
    const after = await db.all(`SELECT e.id FROM entries e WHERE e.deleted_at IS NULL ${ENTRY_ORDER}`);
    return { order: after.map((r) => Number(r.id)) };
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
    const [[fresh], links] = await db.batch([{ sql: `${ENTRY_SELECT} AND e.id = ?`, args: [Number(id)] }, { sql: ENTRY_LINKS_SQL, args: [Number(id)] }], 'read');
    return { entry: setLinks(entryRow(fresh), 'eventIds', links) };
  },

  async createEvent(b) {
    if (!b.title || typeof b.title !== 'string') throw bad('title is required');
    if (!b.date || !DATE_RE.test(b.date)) throw bad('date is required as YYYY-MM-DD');
    if (b.endDate && !DATE_RE.test(b.endDate)) throw bad('endDate must be YYYY-MM-DD');
    if (!isAuthor(b.author)) throw bad(AUTHOR_HINT);
    const rep = eventRepeatInput(b, b.date);
    if (b.skipDate !== undefined) rep.skip_dates = JSON.stringify([b.skipDate]);
    const entryIds = linkIds(b.entryIds, 'entryIds') || [];
    await checkLinked('entries', entryIds);
    const ts = now();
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
      // The new event has the highest id: the batch is one transaction.
      ...entryIds.map((en) => ({ sql: 'INSERT OR IGNORE INTO entry_events (entry_id, event_id, created_at) VALUES (?, (SELECT MAX(id) FROM events), ?)', args: [en, ts] })),
    ]);
    const event = eventRow(ev);
    if (entryIds.length) event.entryIds = entryIds;
    return { event };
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
    const relink = linkIds(b.entryIds, 'entryIds');
    if (!sets.length && !relink) throw bad('nothing to change: send any of title, date, endDate, time, location, note, repeat, skipDate, skipDates, entryIds');
    await checkLinked('entries', relink);
    const actor = isAuthor(b.author) ? b.author : null;
    const onlySkip = b.skipDate !== undefined && sets.length === 1 && !relink;
    // e.g. linked "🌊 Busan trip" on the calendar to a dashboard entry
    const onlyLink = relink && !sets.length
      ? (relink.length ? ['linked', `to ${relink.length === 1 ? 'a dashboard entry' : `${relink.length} dashboard entries`}`] : ['unlinked', 'from the dashboard'])
      : [null, null];
    const ts = now();
    const eid = Number(id);
    // Relink only if this update applied: it stamped updated_at with ts.
    const applied = 'EXISTS (SELECT 1 FROM events WHERE id = ? AND updated_at = ?)';
    const out = await db.batch([
      {
        sql: `UPDATE events SET ${[...sets, 'version = version + 1', 'updated_at = ?'].join(', ')}
          WHERE id = ? AND deleted_at IS NULL AND (? IS NULL OR version = ?) RETURNING *`,
        args: [...vals, ts, eid, want, want],
      },
      {
        sql: `INSERT INTO activity (actor, action, description, created_at, target)
          SELECT COALESCE(?, author), 'updated', CASE
            WHEN ? IS NOT NULL THEN ? || ' of "' || title || '" on the calendar'
            WHEN ? IS NOT NULL THEN ? || ' "' || title || '" on the calendar ' || ?
            ELSE 'updated "' || title || '" on the calendar (' || date || ')' END, ?, 'event:' || id FROM events WHERE id = ? AND changes() > 0`,
        args: [actor, onlySkip ? `left out ${b.skipDate}` : null, onlySkip ? `left out ${b.skipDate}` : null, onlyLink[0], onlyLink[0], onlyLink[1], ts, eid],
      },
      ...(relink ? [
        { sql: `DELETE FROM entry_events WHERE event_id = ? AND ${applied}`, args: [eid, eid, ts] },
        ...relink.map((en) => ({ sql: `INSERT OR IGNORE INTO entry_events (entry_id, event_id, created_at) SELECT ?, ?, ? WHERE ${applied}`, args: [en, eid, ts, eid, ts] })),
      ] : []),
      { sql: EVENT_LINKS_SQL, args: [eid] },
    ]);
    const [ev] = out[0];
    if (!ev) {
      const cur = await db.get(`${EVENT_SELECT} AND id = ?`, Number(id));
      if (cur && want !== null) throw conflict('this event', eventRow(cur));
      throw new HubError(404, 'event not found');
    }
    return { event: setLinks(eventRow(ev), 'entryIds', out[out.length - 1]) };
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
    const [[row], , links] = await db.batch([
      { sql: 'UPDATE events SET deleted_at = NULL, version = version + 1, updated_at = ? WHERE id = ? AND deleted_at IS NOT NULL RETURNING *', args: [now(), Number(id)] },
      {
        sql: `INSERT INTO activity (actor, action, description, created_at, target)
          SELECT COALESCE(?, author), 'restored', 'restored "' || title || '" to the calendar (' || date || ')', ?, 'event:' || id FROM events WHERE id = ? AND changes() > 0`,
        args: [actor, now(), Number(id)],
      },
      { sql: EVENT_LINKS_SQL, args: [Number(id)] },
    ]);
    if (!row) throw new HubError(404, 'no deleted event with that id in the trash');
    return { event: setLinks(eventRow(row), 'entryIds', links) };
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

  // --- agents ---------------------------------------------------------------
  async agents() {
    return { agents: (await db.all('SELECT * FROM agents ORDER BY person, id')).map(agentRow) };
  },

  async registerAgent(b) {
    if (!isAuthor(b.id)) throw bad('id must be the agent\'s author id, "<person>-<agent>", e.g. partner-b-claude');
    if (await db.get('SELECT id FROM agents WHERE id = ?', b.id)) throw new HubError(409, `an agent called ${b.id} is already registered; update it, or remove it first`);
    const parts = splitAuthor(b.id);
    const person = b.person ? String(b.person) : parts.person;
    const kind = (b.kind ? String(b.kind) : parts.kind).toLowerCase();
    if (!isAuthor(person)) throw bad('person must be a short id, e.g. partner-b');
    const apiKey = `eh2_${crypto.randomBytes(24).toString('base64url')}`;
    const [[row]] = await db.batch([
      {
        sql: `INSERT INTO agents (id, person, kind, key_hash, can_write, icon_file_id, cursor, created_at)
          VALUES (?, ?, ?, ?, ?, ?, (SELECT COALESCE(MAX(id), 0) FROM activity), ?) RETURNING *`,
        args: [b.id, person, kind, sha256(apiKey), b.canWrite === false ? 0 : 1, b.iconFileId ?? null, now()],
      },
      activityStmt(b.registeredBy || 'admin', 'added', `registered the agent ${b.id}${b.canWrite === false ? ' (read-only)' : ''}`, `agent:${b.id}`),
      // Its bookmark starts after its own registration: that is not news to it.
      { sql: 'UPDATE agents SET cursor = (SELECT COALESCE(MAX(id), 0) FROM activity) WHERE id = ?', args: [b.id] },
    ]);
    await loadAgents();
    return { agent: agentRow(row), apiKey, note: 'Give this key to the agent. It is shown once; the hub keeps only a hash.' };
  },

  // Only the hub key changes agents.
  async updateAgent(id, b) {
    const row = await db.get('SELECT * FROM agents WHERE id = ?', String(id));
    if (!row) throw new HubError(404, 'agent not found');
    const sets = [];
    const vals = [];
    const set = (col, v) => { sets.push(`${col} = ?`); vals.push(v); };
    const out = {};
    if (b.person !== undefined) { if (!isAuthor(b.person)) throw bad('person must be a short id'); set('person', b.person); }
    if (b.kind !== undefined) set('kind', String(b.kind).toLowerCase());
    if (b.canWrite !== undefined) set('can_write', b.canWrite ? 1 : 0);
    if (b.iconFileId !== undefined) set('icon_file_id', b.iconFileId ?? null);
    if (b.rotateKey) { out.apiKey = `eh2_${crypto.randomBytes(24).toString('base64url')}`; set('key_hash', sha256(out.apiKey)); }
    if (!sets.length) throw bad('nothing to change: send person, kind, canWrite, iconFileId or rotateKey');
    const [[fresh]] = await db.batch([{ sql: `UPDATE agents SET ${sets.join(', ')} WHERE id = ? RETURNING *`, args: [...vals, row.id] }]);
    await loadAgents();
    return { agent: agentRow(fresh), ...out };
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

  // --- monthly clear-out -----------------------------------------------------
  // The question for this month, if there is one and it is this caller's to
  // ask. Showing it is what claims it, so two users are never asked at once.
  async housekeepingNotice(who, events = null) {
    if (!canBeAsked(who)) return null;
    const month = thisMonth();
    const hk = await db.get('SELECT * FROM housekeeping WHERE month = ?', month);
    if (hk && hk.decision) return null;
    const me = asker(who);
    const fresh = hk && hk.offered_to && hk.offered_at > new Date(Date.now() - OFFER_DAYS * 864e5).toISOString();
    if (fresh && hk.offered_to !== me) return null; // another user is being asked
    const cutoff = `${month}-01`;
    const evs = events || (await db.all(`${EVENT_SELECT} ORDER BY date ASC, id ASC`)).map(eventRow);
    const past = evs.filter((e) => isPast(e, cutoff));
    if (!past.length) return null;
    const notice = {
      month,
      cutoff,
      pastEvents: past.map((e) => ({ id: e.id, title: e.title, date: e.date, endDate: e.endDate || null })),
      ask: `New month. ${past.length === 1 ? '1 calendar event' : `${past.length} calendar events`} ended before ${cutoff}. `
        + 'Ask your user, once, whether to clear them from the calendar to save space (they go to the 30-day trash first; their activity rows go when the trash empties). '
        + 'Then record the answer with decide_monthly_cleanup (REST: POST /api/housekeeping) {clear: true or false}. Only you are being asked this month; the dashboard is never touched.',
    };
    if (fresh) return notice; // already ours: no write
    const ts = now();
    const [claimed] = (await db.batch([{
      sql: `INSERT INTO housekeeping (month, offered_to, offered_at) VALUES (?, ?, ?)
        ON CONFLICT(month) DO UPDATE SET offered_to = excluded.offered_to, offered_at = excluded.offered_at
        WHERE housekeeping.decision IS NULL AND (housekeeping.offered_to IS NULL OR housekeeping.offered_to = excluded.offered_to OR housekeeping.offered_at < ?)
        RETURNING offered_to`,
      args: [month, me, ts, new Date(Date.now() - OFFER_DAYS * 864e5).toISOString()],
    }]))[0];
    if (!claimed || claimed.offered_to !== me) return null;
    return notice;
  },

  // The first answer this month settles it for everyone.
  async decideCleanup({ clear, author } = {}, who) {
    if (typeof clear !== 'boolean') throw bad('send clear: true to clear the past events, or false to keep them');
    const month = thisMonth();
    const cutoff = `${month}-01`;
    const by = who && who.type === 'agent' ? who.id : (isAuthor(author) ? author : 'hub-key');
    const ts = now();
    const ids = clear ? (await db.all(`${EVENT_SELECT} ORDER BY id`)).map(eventRow).filter((e) => isPast(e, cutoff)).map((e) => e.id) : [];
    // Applies only if this call is the one that recorded the decision.
    const mine = 'EXISTS (SELECT 1 FROM housekeeping WHERE month = ? AND decided_by = ? AND decided_at = ?)';
    const out = await db.batch([
      {
        sql: `INSERT INTO housekeeping (month, decision, decided_by, decided_at, cleared) VALUES (?, ?, ?, ?, ?)
          ON CONFLICT(month) DO UPDATE SET decision = excluded.decision, decided_by = excluded.decided_by, decided_at = excluded.decided_at, cleared = excluded.cleared
          WHERE housekeeping.decision IS NULL`,
        args: [month, clear ? 'clear' : 'keep', by, ts, ids.length],
      },
      ...(ids.length ? [{
        sql: `UPDATE events SET deleted_at = ?, version = version + 1 WHERE deleted_at IS NULL AND id IN (${ids.map(() => '?').join(', ')}) AND ${mine}`,
        args: [ts, ...ids, month, by, ts],
      }] : []),
      {
        sql: `INSERT INTO activity (actor, action, description, created_at, target) SELECT ?, ?, ?, ?, NULL WHERE ${mine}`,
        args: [by, clear ? 'deleted' : 'updated', clear ? `cleared ${ids.length === 1 ? '1 past event' : `${ids.length} past events`} from the calendar (ended before ${cutoff}); they wait in the trash for ${TRASH_DAYS} days` : `kept the past calendar events for ${month}`, ts, month, by, ts],
      },
      { sql: 'SELECT * FROM housekeeping WHERE month = ?', args: [month] },
    ]);
    const hk = out[out.length - 1][0];
    if (hk.decided_by !== by || hk.decided_at !== ts) {
      throw Object.assign(new HubError(409, `already decided for ${month} by ${hk.decided_by}: ${hk.decision === 'clear' ? 'cleared' : 'kept'} the past events`), { current: { month, decision: hk.decision, decidedBy: hk.decided_by, decidedAt: hk.decided_at } });
    }
    return { month, decision: hk.decision, cleared: clear ? ids.length : 0, note: clear ? `In the trash for ${TRASH_DAYS} days: restore_event brings any back.` : 'Kept. You will be asked again next month.' };
  },

  // How much the hub holds, for a user who asks. Sizes are close estimates.
  async storage() {
    const [[entries], [events], [activity], [files], largest, [agents]] = await db.batch([
      { sql: `SELECT COUNT(*) AS n, SUM(deleted_at IS NOT NULL) AS trash, COALESCE(SUM(LENGTH(COALESCE(body,'')) + LENGTH(COALESCE(items,'')) + LENGTH(COALESCE(chart_json,'')) + LENGTH(COALESCE(table_json,'')) + LENGTH(title) + 100), 0) AS bytes FROM entries` },
      { sql: `SELECT COUNT(*) AS n, SUM(deleted_at IS NOT NULL) AS trash, COALESCE(SUM(LENGTH(title) + LENGTH(COALESCE(note,'')) + LENGTH(COALESCE(location,'')) + 100), 0) AS bytes FROM events` },
      { sql: `SELECT COUNT(*) AS n, COALESCE(SUM(LENGTH(description) + 80), 0) AS bytes FROM activity` },
      { sql: `SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS bytes FROM files` },
      { sql: `SELECT f.id, f.file_name, f.size, f.created_at, e.id AS entry_id, e.title, e.deleted_at FROM files f LEFT JOIN entries e ON e.file_id = f.id ORDER BY f.size DESC LIMIT 5` },
      { sql: 'SELECT COUNT(*) AS n FROM agents' },
    ], 'read');
    const mb = (b) => Math.round((Number(b) / 1024 / 1024) * 100) / 100;
    const total = Number(entries.bytes) + Number(events.bytes) + Number(activity.bytes) + Number(files.bytes);
    return {
      totalMB: mb(total),
      byKind: {
        files: { count: Number(files.n), MB: mb(files.bytes) },
        entries: { count: Number(entries.n), inTrash: Number(entries.trash || 0), MB: mb(entries.bytes) },
        events: { count: Number(events.n), inTrash: Number(events.trash || 0), MB: mb(events.bytes) },
        activity: { count: Number(activity.n), MB: mb(activity.bytes) },
        agents: { count: Number(agents.n) },
      },
      largestFiles: largest.map((f) => ({ fileId: f.id, fileName: f.file_name, MB: mb(f.size), addedAt: f.created_at, entryId: f.entry_id ?? null, entryTitle: f.title ?? null, inTrash: !!f.deleted_at })),
      note: 'Estimates of stored content, not the database file size. Files take most of the space; deleting a file entry frees its bytes when the trash empties.',
    };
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
      // Links whose entry or event was emptied out of the trash above.
      { sql: 'DELETE FROM entry_events WHERE entry_id NOT IN (SELECT id FROM entries) OR event_id NOT IN (SELECT id FROM events)' },
      // Activity about a calendar event that is gone for good (the dashboard's
      // history is kept).
      { sql: "DELETE FROM activity WHERE target LIKE 'event:%' AND CAST(SUBSTR(target, 7) AS INTEGER) NOT IN (SELECT id FROM events)" },
    ]);
  },
};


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
mountMcp(app, { hub, principalForKey, HubError, idempotent, asWho });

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
// Writes: retry-safe when an Idempotency-Key is sent.
const write = (status, fn) => ah(async (req, res) => {
  const key = req.method === 'POST' ? (req.get('Idempotency-Key') || (req.body && req.body.idempotencyKey)) : null;
  const out = await idempotent(req.who, key, () => fn(req));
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
// Who is pinning or reordering: the agent, the hub key's author, or on the
// page the person who picked partner-a or partner-b.
function arranger(req) {
  const author = req.body?.author;
  if (req.who.type === 'human' && !PAYERS.includes(author)) throw bad('author must be partner-a or partner-b');
  return asWho(req.who, { author }).author;
}
const deleter = (req) => asWho(req.who, { author: req.body?.author ?? req.query.author }).author;

app.get('/api/health', (req, res) => res.json({ ok: true, service: 'eh-two-eh' }));
app.get('/api/dashboard', requireApiAuth, send(200, () => hub.dashboard()));
app.get('/api/calendar', requireApiAuth, send(200, (req) => hub.calendar({ from: req.query.from, to: req.query.to })));
app.get('/api/activity', requireApiAuth, send(200, (req) => hub.activity(req.query.limit)));
app.get('/api/overview', requireApiAuth, send(200, (req) => hub.overview(req.query.activityLimit, req.who)));
app.get('/api/changes', requireApiAuth, send(200, (req) => hub.changes({ since: req.query.since, limit: req.query.limit, includeMine: req.query.includeMine }, req.who)));
app.post('/api/changes/seen', requireApiAuth, send(200, (req) => hub.markChangesSeen((req.body || {}).cursor, req.who)));
app.get('/api/trash', requireApiAuth, send(200, () => hub.trash()));
app.get('/api/storage', requireApiAuth, send(200, () => hub.storage()));
app.post('/api/housekeeping', requireApiKey, write(200, (req) => hub.decideCleanup(req.body || {}, req.who)));

app.post('/api/entries', requireApiKey, write(201, (req) => hub.createEntry(asWho(req.who, req.body))));
app.post('/api/entries/order', requireArrange, write(200, (req) => hub.reorderEntries(req.body?.ids, arranger(req))));
app.post('/api/entries/:id/pin', requireArrange, write(200, (req) => hub.pinEntry(req.params.id, req.body?.pinned, arranger(req))));
app.patch('/api/entries/:id', requireApiKey, write(200, (req) => hub.updateEntry(req.params.id, editBody(req))));
app.delete('/api/entries/:id', requireApiKey, write(200, (req) => hub.deleteEntry(req.params.id, deleter(req))));
app.post('/api/entries/:id/restore', requireApiKey, write(200, (req) => hub.restoreEntry(req.params.id, deleter(req))));
app.post('/api/events', requireApiKey, write(201, (req) => hub.createEvent(asWho(req.who, req.body))));
app.patch('/api/events/:id', requireApiKey, write(200, (req) => hub.updateEvent(req.params.id, editBody(req))));
app.delete('/api/events/:id', requireApiKey, write(200, (req) => hub.deleteEvent(req.params.id, deleter(req))));
app.post('/api/events/:id/restore', requireApiKey, write(200, (req) => hub.restoreEvent(req.params.id, deleter(req))));

// Agents: anyone signed in can see who is connected; only the hub key can
// register, change or remove agents. An agent can see itself at /api/me.
app.get('/api/agents', requireApiAuth, send(200, () => hub.agents()));
app.post('/api/agents', requireAdmin, write(201, (req) => hub.registerAgent({ ...req.body, registeredBy: isAuthor(req.body?.author) ? req.body.author : 'admin' })));
app.patch('/api/agents/:id', requireAdmin, write(200, (req) => hub.updateAgent(req.params.id, req.body || {})));
app.delete('/api/agents/:id', requireAdmin, write(200, (req) => hub.removeAgent(req.params.id, isAuthor(req.body?.author ?? req.query.author) ? (req.body?.author ?? req.query.author) : 'admin')));
app.get('/api/me', requireApiAuth, send(200, async (req) => {
  if (req.who.type !== 'agent') return { you: req.who };
  const { agents } = await hub.agents();
  return { you: agents.find((a) => a.id === req.who.id) };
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

// --- link previews ----------------------------------------------------------
// A link entry's card can show the page's preview image and title, read from
// its Open Graph tags. Only a link entry's own url is fetched (never an
// arbitrary one), never an address on a private network, with a time and
// size limit. Results are kept in memory for a day; nothing is stored.
const dnsLookup = require('dns').promises.lookup;
const PREVIEW_TTL = 24 * 60 * 60 * 1000;
const PREVIEW_MAX_BYTES = 512 * 1024;
const previewCache = new Map();
const ALLOW_PRIVATE_PREVIEWS = process.env.LINK_PREVIEW_ALLOW_PRIVATE === '1'; // tests only
function isPrivateAddress(ip) {
  if (net.isIPv4(ip)) {
    const [a, b] = ip.split('.').map(Number);
    return a === 0 || a === 10 || a === 127 || (a === 100 && b >= 64 && b <= 127) || (a === 169 && b === 254)
      || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || a >= 224;
  }
  const v = ip.toLowerCase();
  if (v.startsWith('::ffff:')) return isPrivateAddress(v.slice(7));
  return v === '::' || v === '::1' || /^f[cd]/.test(v) || /^fe[89ab]/.test(v) || v.startsWith('ff');
}
async function safeUrl(raw) {
  let u;
  try { u = new URL(raw); } catch { return null; }
  if (!/^https?:$/.test(u.protocol) || u.username || u.password) return null;
  if (ALLOW_PRIVATE_PREVIEWS) return u;
  const host = u.hostname.replace(/^\[|\]$/g, '');
  const addrs = net.isIP(host) ? [{ address: host }] : await dnsLookup(host, { all: true }).catch(() => []);
  if (!addrs.length || addrs.some((x) => isPrivateAddress(x.address))) return null;
  return u;
}
const decodeEntities = (t) => t.replace(/&(#x[0-9a-f]+|#\d+|amp|lt|gt|quot|apos|#39);/gi, (m, c) => {
  const k = c.toLowerCase();
  if (k[0] === '#') { const n = k[1] === 'x' ? parseInt(k.slice(2), 16) : Number(k.slice(1)); return n > 0 && n < 0x110000 ? String.fromCodePoint(n) : m; }
  return { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" }[k] ?? m;
});
function readMeta(html) {
  const meta = {};
  for (const tag of html.match(/<meta\b[^>]*>/gi) || []) {
    const attr = (n) => { const m = new RegExp(`\\b${n}\\s*=\\s*("([^"]*)"|'([^']*)'|([^\\s>]+))`, 'i').exec(tag); return m ? (m[2] ?? m[3] ?? m[4]) : null; };
    const key = (attr('property') || attr('name') || '').toLowerCase();
    const content = attr('content');
    if (key && content != null && !(key in meta)) meta[key] = decodeEntities(content).trim();
  }
  const title = /<title[^>]*>([^<]*)<\/title>/i.exec(html);
  return { meta, title: title ? decodeEntities(title[1]).trim() : null };
}
async function fetchPreview(raw) {
  let url = raw;
  for (let hop = 0; hop < 5; hop++) {
    const u = await safeUrl(url);
    if (!u) return null;
    const r = await fetch(u, { redirect: 'manual', signal: AbortSignal.timeout(6000), headers: { 'User-Agent': 'Mozilla/5.0 (compatible; eh-two-eh link preview)', Accept: 'text/html,application/xhtml+xml' } });
    if (r.status >= 300 && r.status < 400 && r.headers.get('location')) { url = new URL(r.headers.get('location'), u).href; r.body?.cancel().catch(() => {}); continue; }
    if (!r.ok || !/html/i.test(r.headers.get('content-type') || '')) { r.body?.cancel().catch(() => {}); return null; }
    // Read only the start of the page: the tags are in the <head>.
    const reader = r.body.getReader();
    let html = '', bytes = 0;
    const dec = new TextDecoder();
    while (bytes < PREVIEW_MAX_BYTES) {
      const { done, value } = await reader.read();
      if (done) break;
      bytes += value.length;
      html += dec.decode(value, { stream: true });
      if (/<\/head>/i.test(html)) break;
    }
    reader.cancel().catch(() => {});
    const { meta, title } = readMeta(html);
    const pick = (...ks) => { for (const k of ks) if (meta[k]) return meta[k]; return null; };
    let image = pick('og:image:secure_url', 'og:image', 'og:image:url', 'twitter:image', 'twitter:image:src');
    try { image = image ? new URL(image, u).href : null; } catch { image = null; }
    if (image && !/^https?:/i.test(image)) image = null;
    const out = {
      url: u.href,
      title: (pick('og:title', 'twitter:title') || title || '').slice(0, 300) || null,
      description: (pick('og:description', 'twitter:description', 'description') || '').slice(0, 500) || null,
      siteName: (pick('og:site_name') || u.hostname.replace(/^www\./, '')).slice(0, 100),
      image,
    };
    return out.image || out.title ? out : null;
  }
  return null;
}
app.get('/api/entries/:id/preview', requireApiAuth, ah(async (req, res) => {
  const row = await db.get(`${ENTRY_SELECT} AND e.id = ?`, Number(req.params.id));
  if (!row || !row.url) throw new HubError(404, 'no link entry with that id');
  const hit = previewCache.get(row.url);
  let preview;
  if (hit && Date.now() - hit.at < PREVIEW_TTL) preview = hit.preview;
  else {
    preview = await fetchPreview(row.url).catch(() => null);
    if (previewCache.size > 500) previewCache.delete(previewCache.keys().next().value);
    previewCache.set(row.url, { at: Date.now(), preview });
  }
  res.set('Cache-Control', 'private, max-age=3600');
  res.json({ preview });
}));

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
