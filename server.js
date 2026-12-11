// a-two — a shared hub for two people and their Muse AI agents.
// Single Node service: serves the static frontend and a REST API backed by
// SQLite. Read-only for humans; only the two Muse agents write, via the API.
'use strict';

const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const express = require('express');
const cookieParser = require('cookie-parser');
const multer = require('multer');
const { DatabaseSync } = require('node:sqlite'); // built into Node 24, no native build needed

const PORT = Number(process.env.PORT || 3000);
const DATA_DIR = process.env.DATA_DIR || path.join(__dirname, 'data');
const API_KEY = process.env.A_TWO_API_KEY || '';
const SITE_PASSWORD = process.env.SITE_PASSWORD || '';
const COOKIE_NAME = 'a-two-auth';

if (!API_KEY) console.warn('[a-two] WARNING: A_TWO_API_KEY is not set — API auth is disabled until it is.');
if (!SITE_PASSWORD) console.warn('[a-two] WARNING: SITE_PASSWORD is not set — the UI gate is disabled until it is.');

fs.mkdirSync(DATA_DIR, { recursive: true });
const db = new DatabaseSync(path.join(DATA_DIR, 'a-two.db'));
db.exec('PRAGMA journal_mode = WAL');

db.exec(`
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
`);

const AUTHORS = ['gabriel', 'lexuan', 'gabriel-muse', 'lexuan-muse'];
const ENTRY_TYPES = ['note', 'link', 'list', 'task', 'expense', 'file', 'html', 'svg', 'chart', 'table', 'stat'];

const now = () => new Date().toISOString();
const displayName = (a) =>
  ({ gabriel: 'Gabriel', lexuan: 'Le Xuan', 'gabriel-muse': "Gabriel's Muse", 'lexuan-muse': "Le Xuan's Muse" }[a] || a);

// --- auth helpers ---------------------------------------------------------
// The site-password session cookie is an HMAC of the password, so the server
// never stores session state and the password itself never leaves the server.
function sessionToken() {
  return crypto.createHmac('sha256', SITE_PASSWORD || 'a-two-no-password').update('a-two-session').digest('hex');
}
function hasSession(req) {
  return SITE_PASSWORD && req.cookies[COOKIE_NAME] === sessionToken();
}
function hasApiKey(req) {
  const h = req.get('Authorization') || '';
  return API_KEY && h === `Bearer ${API_KEY}`;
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

// --- activity log ---------------------------------------------------------
function logActivity(actor, action, description) {
  db.prepare('INSERT INTO activity (actor, action, description, created_at) VALUES (?, ?, ?, ?)')
    .run(actor, action, description, now());
}

// --- entry shaping --------------------------------------------------------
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
  if (r.file_id != null) {
    const f = db.prepare('SELECT id, file_name, mime_type, size FROM files WHERE id = ?').get(r.file_id);
    if (f) e.file = { id: f.id, fileName: f.file_name, mimeType: f.mime_type, size: f.size, url: `/api/files/${f.id}` };
  }
  return e;
}

function expenseSummary(entries) {
  const byCurrency = {};
  for (const e of entries) {
    if (e.type !== 'expense') continue;
    const c = e.currency || 'SGD';
    byCurrency[c] = byCurrency[c] || { currency: c, gabrielPaid: 0, lexuanPaid: 0 };
    if (e.paidBy === 'gabriel') byCurrency[c].gabrielPaid += e.amount;
    else if (e.paidBy === 'lexuan') byCurrency[c].lexuanPaid += e.amount;
  }
  return Object.values(byCurrency).map((s) => {
    const diff = s.gabrielPaid - s.lexuanPaid;
    const owes = diff > 0.005
      ? { from: 'lexuan', to: 'gabriel', amount: Math.round((diff / 2) * 100) / 100 }
      : diff < -0.005
        ? { from: 'gabriel', to: 'lexuan', amount: Math.round((-diff / 2) * 100) / 100 }
        : null;
    return { ...s, gabrielPaid: Math.round(s.gabrielPaid * 100) / 100, lexuanPaid: Math.round(s.lexuanPaid * 100) / 100, owes };
  });
}

// --- app ------------------------------------------------------------------
const app = express();
app.use(cookieParser());
app.use(express.json({ limit: '25mb' }));
app.use(express.urlencoded({ extended: false, limit: '25mb' }));
const upload = multer({ storage: multer.memoryStorage(), limits: { fileSize: 25 * 1024 * 1024 } });

// Password gate page (the only public HTML).
const GATE_HTML = `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in</title><style>
body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;background:#fff;color:#37352f;margin:0;display:flex;min-height:100vh;align-items:center;justify-content:center}
form{width:320px;padding:24px}input{width:100%;box-sizing:border-box;padding:8px 10px;font-size:15px;border:1px solid #ddd;border-radius:4px;margin:12px 0}
button{padding:8px 16px;font-size:15px;background:#37352f;color:#fff;border:0;border-radius:4px;cursor:pointer}
.err{color:#b3261e;font-size:14px;min-height:20px}
</style></head><body><form method="post" action="/login">
<div style="font-size:15px">Enter the shared password to continue.</div>
<div class="err">${''}</div>
<input type="password" name="password" placeholder="Password" autofocus required>
<button type="submit">Continue</button>
</form></body></html>`;

app.get('/login', (req, res) => res.send(GATE_HTML.replace('${\'\'}', '')));
app.post('/login', (req, res) => {
  if (SITE_PASSWORD && req.body.password === SITE_PASSWORD) {
    res.cookie(COOKIE_NAME, sessionToken(), { httpOnly: true, sameSite: 'lax', maxAge: 365 * 24 * 60 * 60 * 1000, path: '/' });
    return res.redirect('/');
  }
  return res.status(401).send(GATE_HTML.replace('<div class="err"></div>', '<div class="err">Wrong password. Try again.</div>'));
});

// Human UI: everything else on the page requires the session cookie.
app.use((req, res, next) => {
  if (req.path.startsWith('/api/')) return next();
  if (req.path === '/login') return next();
  if (hasSession(req)) return next();
  if (req.path === '/' || !req.path.includes('.')) return res.redirect('/login');
  return res.status(401).send('unauthorized');
});
app.use(express.static(path.join(__dirname, 'public')));

// --- API ------------------------------------------------------------------
app.get('/api/health', (req, res) => res.json({ ok: true, service: 'a-two' }));

app.get('/api/dashboard', requireApiAuth, (req, res) => {
  const rows = db.prepare('SELECT * FROM entries ORDER BY id ASC').all();
  const entries = rows.map(entryRow);
  res.json({ entries, expenseSummary: expenseSummary(entries) });
});

app.get('/api/calendar', requireApiAuth, (req, res) => {
  const events = db.prepare('SELECT * FROM events ORDER BY date ASC, id ASC').all().map((r) => ({
    id: r.id, title: r.title, date: r.date, endDate: r.end_date || null, time: r.time || null,
    location: r.location || null, note: r.note || null, author: r.author, createdAt: r.created_at,
  }));
  res.json({ events });
});

app.get('/api/activity', requireApiAuth, (req, res) => {
  const rows = db.prepare('SELECT * FROM activity ORDER BY id DESC LIMIT 500').all().map((r) => ({
    id: r.id, actor: r.actor, action: r.action, description: r.description, createdAt: r.created_at,
  }));
  res.json({ activity: rows });
});

function validateEntryInput(b, isCreate) {
  if (isCreate) {
    if (!b.type || !ENTRY_TYPES.includes(b.type)) return 'type must be one of: ' + ENTRY_TYPES.join(', ');
    if (!b.title || typeof b.title !== 'string') return 'title is required';
    if (!b.author || !AUTHORS.includes(b.author)) return 'author must be one of: ' + AUTHORS.join(', ');
  }
  if (b.author !== undefined && !AUTHORS.includes(b.author)) return 'author must be one of: ' + AUTHORS.join(', ');
  if (b.type === 'expense' || (isCreate && b.type === 'expense')) {
    if (typeof b.amount !== 'number' || !(b.amount > 0)) return 'expense amount must be a number > 0';
    if (!b.currency || typeof b.currency !== 'string') return 'expense currency is required (e.g. KRW, SGD)';
    if (!['gabriel', 'lexuan'].includes(b.paidBy)) return 'expense paidBy must be gabriel or lexuan';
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

app.post('/api/entries', requireApiKey, (req, res) => {
  const b = req.body || {};
  const err = validateEntryInput(b, true);
  if (err) return res.status(400).json({ error: err });
  const items = Array.isArray(b.items) ? b.items.map((t) => ({ text: String(t), done: false })) : null;
  const info = db.prepare(`INSERT INTO entries
    (type, title, author, created_at, body, url, items, done, amount, currency, paid_by, chart_json, table_json)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`).run(
    b.type, b.title, b.author, now(),
    b.body ?? null, b.url ?? null, items ? JSON.stringify(items) : null,
    b.done ? 1 : 0, b.amount ?? null, b.currency ?? null, b.paidBy ?? null,
    b.chart ? JSON.stringify(b.chart) : null, b.table ? JSON.stringify(b.table) : null,
  );
  const entry = entryRow(db.prepare('SELECT * FROM entries WHERE id = ?').get(info.lastInsertRowid));
  logActivity(b.author, 'added', `added a ${b.type}: "${b.title}"`);
  res.status(201).json({ entry });
});

app.patch('/api/entries/:id', requireApiKey, (req, res) => {
  const id = Number(req.params.id);
  const row = db.prepare('SELECT * FROM entries WHERE id = ?').get(id);
  if (!row) return res.status(404).json({ error: 'entry not found' });
  const b = req.body || {};
  const err = validateEntryInput(b, false);
  if (err) return res.status(400).json({ error: err });
  const actor = AUTHORS.includes(b.author) ? b.author : row.author;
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
  if (sets.length) db.prepare(`UPDATE entries SET ${sets.join(', ')} WHERE id = ?`).run(...vals, id);
  const entry = entryRow(db.prepare('SELECT * FROM entries WHERE id = ?').get(id));
  logActivity(actor, 'updated', desc);
  res.json({ entry });
});

app.delete('/api/entries/:id', requireApiKey, (req, res) => {
  const id = Number(req.params.id);
  const row = db.prepare('SELECT * FROM entries WHERE id = ?').get(id);
  if (!row) return res.status(404).json({ error: 'entry not found' });
  const actor = AUTHORS.includes(req.body?.author) ? req.body.author : row.author;
  db.prepare('DELETE FROM entries WHERE id = ?').run(id);
  logActivity(actor, 'deleted', `deleted a ${row.type}: "${row.title}"`);
  res.json({ ok: true });
});

app.post('/api/events', requireApiKey, (req, res) => {
  const b = req.body || {};
  if (!b.title || typeof b.title !== 'string') return res.status(400).json({ error: 'title is required' });
  if (!b.date || !/^\d{4}-\d{2}-\d{2}$/.test(b.date)) return res.status(400).json({ error: 'date is required as YYYY-MM-DD' });
  if (b.endDate && !/^\d{4}-\d{2}-\d{2}$/.test(b.endDate)) return res.status(400).json({ error: 'endDate must be YYYY-MM-DD' });
  if (!b.author || !AUTHORS.includes(b.author)) return res.status(400).json({ error: 'author must be one of: ' + AUTHORS.join(', ') });
  const info = db.prepare(`INSERT INTO events (title, date, end_date, time, location, note, author, created_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)`).run(b.title, b.date, b.endDate ?? null, b.time ?? null, b.location ?? null, b.note ?? null, b.author, now());
  const ev = db.prepare('SELECT * FROM events WHERE id = ?').get(info.lastInsertRowid);
  logActivity(b.author, 'added', `added "${b.title}" to the calendar on ${b.date}`);
  res.status(201).json({ event: { id: ev.id, title: ev.title, date: ev.date, endDate: ev.end_date || null, time: ev.time || null, location: ev.location || null, note: ev.note || null, author: ev.author, createdAt: ev.created_at } });
});

app.delete('/api/events/:id', requireApiKey, (req, res) => {
  const id = Number(req.params.id);
  const row = db.prepare('SELECT * FROM events WHERE id = ?').get(id);
  if (!row) return res.status(404).json({ error: 'event not found' });
  const actor = AUTHORS.includes(req.body?.author) ? req.body.author : row.author;
  db.prepare('DELETE FROM events WHERE id = ?').run(id);
  logActivity(actor, 'deleted', `deleted "${row.title}" from the calendar (${row.date})`);
  res.json({ ok: true });
});

// File upload: multipart form-data (field "file") OR JSON {fileName, mimeType, dataBase64}.
app.post('/api/files', requireApiKey, upload.single('file'), (req, res) => {
  let fileName, mimeType, buffer;
  if (req.file) {
    fileName = req.file.originalname;
    mimeType = req.file.mimetype;
    buffer = req.file.buffer;
  } else {
    const b = req.body || {};
    if (!b.fileName || !b.mimeType || !b.dataBase64) {
      return res.status(400).json({ error: 'send multipart file, or JSON {fileName, mimeType, dataBase64}' });
    }
    fileName = b.fileName;
    mimeType = b.mimeType;
    buffer = Buffer.from(b.dataBase64, 'base64');
  }
  if (!buffer.length) return res.status(400).json({ error: 'empty file' });
  const author = AUTHORS.includes(req.body?.author) ? req.body.author : 'gabriel-muse';
  const title = req.body?.title || fileName;
  const f = db.prepare('INSERT INTO files (file_name, mime_type, size, data, created_at) VALUES (?, ?, ?, ?, ?)')
    .run(fileName, mimeType, buffer.length, buffer, now());
  const info = db.prepare(`INSERT INTO entries (type, title, author, created_at, file_id) VALUES ('file', ?, ?, ?, ?)`)
    .run(title, author, now(), f.lastInsertRowid);
  const entry = entryRow(db.prepare('SELECT * FROM entries WHERE id = ?').get(info.lastInsertRowid));
  logActivity(author, 'added', `uploaded a file: "${fileName}"`);
  res.status(201).json({ entry });
});

app.get('/api/files/:id', requireApiAuth, (req, res) => {
  const f = db.prepare('SELECT * FROM files WHERE id = ?').get(Number(req.params.id));
  if (!f) return res.status(404).json({ error: 'file not found' });
  res.set('Content-Type', f.mime_type);
  res.set('Content-Disposition', `inline; filename="${f.file_name.replace(/"/g, '')}"`);
  res.send(Buffer.from(f.data)); // node:sqlite returns blobs as Uint8Array
});

app.get('/', (req, res) => res.sendFile(path.join(__dirname, 'public', 'index.html')));

app.listen(PORT, () => console.log(`[a-two] listening on http://localhost:${PORT}`));
