// Pin and reorder on the dashboard: over REST, MCP and the browser session,
// and an existing database keeping its data and its order after the upgrade.
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { startServer, restClient, mcpClient, PASSWORD } = require('./helpers');

let server, api, mcp;
before(async () => { server = await startServer(); api = restClient(server.base); mcp = mcpClient(server.base); });
after(async () => { await server.stop(); });

const add = async (title, extra = {}) => (await api('POST', '/api/entries', { type: 'note', title, author: 'partner-a-muse', ...extra })).body.entry;
const order = async () => (await api('GET', '/api/dashboard')).body.entries.map((e) => e.id);
async function login() {
  const r = await fetch(`${server.base}/login`, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ password: PASSWORD }), redirect: 'manual' });
  return (r.headers.get('set-cookie') || '').split(';')[0];
}

test('pin, reorder and the default order', async () => {
  const [a, b, c] = [await add('A'), await add('B'), await add('C')];
  const all = await order();
  assert.deepEqual(all.slice(-3), [a.id, b.id, c.id], 'never reordered: oldest first, as before');
  assert.equal(a.pinned, undefined, 'unpinned entries carry no pinned field');

  let r = await api('POST', `/api/entries/${c.id}/pin`, { pinned: true, author: 'partner-a-muse' });
  assert.equal(r.status, 200, r.text);
  assert.equal(r.body.entry.pinned, true);
  assert.equal(r.body.entry.version, c.version, 'pinning leaves the version alone');
  assert.equal((await order())[0], c.id, 'pinned comes first');
  const act = (await api('GET', '/api/activity')).body.activity[0];
  assert.equal(act.description, 'pinned "C"');
  assert.equal(act.target, `entry:${c.id}`);

  r = await api('POST', `/api/entries/${c.id}/pin`, { pinned: true, author: 'partner-a-muse' });
  assert.equal((await api('GET', '/api/activity')).body.activity[0].id, act.id, 'pinning twice logs nothing');

  r = await api('POST', '/api/entries/order', { ids: [b.id, a.id], author: 'partner-b-muse' });
  assert.equal(r.status, 200, r.text);
  assert.deepEqual(r.body.order.slice(0, 3), [c.id, b.id, a.id], 'listed first, pinned still on top');
  assert.deepEqual(r.body.order, await order());
  assert.equal((await api('GET', '/api/activity')).body.activity[0].description, 'reordered the dashboard');

  const d = await add('D');
  assert.equal((await order()).at(-1), d.id, 'new entries go last');

  r = await api('POST', `/api/entries/${c.id}/pin`, { pinned: false, author: 'partner-a-muse' });
  assert.equal(r.body.entry.pinned, undefined);
  assert.deepEqual((await order()).slice(0, 2), [b.id, a.id]);
});

test('bad input is refused', async () => {
  const e = await add('E');
  assert.equal((await api('POST', '/api/entries/order', { ids: [999999], author: 'partner-a-muse' })).status, 400);
  assert.equal((await api('POST', '/api/entries/order', { ids: [], author: 'partner-a-muse' })).status, 400);
  assert.equal((await api('POST', `/api/entries/${e.id}/pin`, { pinned: 'yes', author: 'partner-a-muse' })).status, 400);
  assert.equal((await api('POST', '/api/entries/999999/pin', { pinned: true, author: 'partner-a-muse' })).status, 404);
  assert.equal((await api('POST', `/api/entries/${e.id}/pin`, { pinned: true })).status, 400, 'hub key must say who');
  assert.equal((await api('POST', '/api/entries', { type: 'note', title: 'x', pinned: 'yes', author: 'partner-a-muse' })).status, 400);
  const p = await add('Pinned at birth', { pinned: true });
  assert.equal(p.pinned, true);
  assert.equal((await api('POST', `/api/entries/${e.id}/pin`, { pinned: true, author: 'partner-a-muse' }, { key: null })).status, 401);
});

test('a read-only agent key cannot pin or reorder', async () => {
  const { apiKey } = (await api('POST', '/api/agents', { id: 'partner-b-viewer', canWrite: false })).body;
  const e = await add('F');
  assert.equal((await api('POST', `/api/entries/${e.id}/pin`, { pinned: true }, { key: apiKey })).status, 403);
  assert.equal((await api('POST', '/api/entries/order', { ids: [e.id] }, { key: apiKey })).status, 403);
});

test('the page can pin and reorder, but nothing else, and only same-origin JSON', async () => {
  const cookie = await login();
  const e = await add('G');
  const as = (body, headers = {}) => ({ key: null, headers: { Cookie: cookie, ...headers } });
  let r = await api('POST', `/api/entries/${e.id}/pin`, { pinned: true, author: 'partner-b' }, as());
  assert.equal(r.status, 200, r.text);
  assert.equal((await api('GET', '/api/activity')).body.activity[0].actor, 'partner-b');
  assert.equal((await api('POST', `/api/entries/${e.id}/pin`, { pinned: false }, as())).status, 400, 'the page must say which person');
  assert.equal((await api('POST', `/api/entries/${e.id}/pin`, { pinned: false, author: 'partner-a-muse' }, as())).status, 400);
  r = await api('POST', '/api/entries/order', { ids: [e.id], author: 'partner-a' }, as({ Origin: server.base }));
  assert.equal(r.status, 200, r.text);
  // fetch drops a forged Origin header, so send it with plain http
  const cross = await new Promise((resolve, reject) => {
    const body = JSON.stringify({ ids: [e.id], author: 'partner-a' });
    const req = require('node:http').request(`${server.base}/api/entries/order`, { method: 'POST', headers: { Cookie: cookie, Origin: 'https://evil.example', 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(body) } }, (res) => { res.resume(); resolve(res.statusCode); });
    req.on('error', reject);
    req.end(body);
  });
  assert.equal(cross, 403);
  const form = await fetch(`${server.base}/api/entries/order`, { method: 'POST', headers: { Cookie: cookie, 'Content-Type': 'application/x-www-form-urlencoded' }, body: 'ids=1&author=partner-a' });
  assert.equal(form.status, 415);
  assert.equal((await api('POST', '/api/entries', { type: 'note', title: 'x', author: 'partner-a' }, as())).status, 401, 'other writes still need a key');
  assert.equal((await api('PATCH', `/api/entries/${e.id}`, { title: 'x', author: 'partner-a' }, as())).status, 401);
});

test('MCP pin_entry and reorder_entries', async () => {
  const x = await add('X'), y = await add('Y');
  let r = await mcp.tool('pin_entry', { id: y.id, pinned: true, author: 'partner-a-claude' });
  assert.equal(r.isError, false, JSON.stringify(r.data));
  assert.equal(r.data.entry.pinned, true);
  r = await mcp.tool('reorder_entries', { ids: [x.id], author: 'partner-a-claude' });
  assert.equal(r.isError, false, JSON.stringify(r.data));
  const pinned = (await api('GET', '/api/dashboard')).body.entries.filter((e) => e.pinned).length;
  assert.equal(r.data.order[pinned], x.id, 'x leads the unpinned entries');
  r = await mcp.tool('batch', { operations: [{ tool: 'pin_entry', args: { id: x.id, pinned: true, author: 'partner-a-claude' } }] });
  assert.equal(r.isError, false, JSON.stringify(r.data));
  r = await mcp.tool('pin_entry', { id: x.id, pinned: false });
  assert.equal(r.isError, true, 'author required');
});

test('an existing database keeps its data and order after the upgrade', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'eh-two-eh-old-'));
  const { DatabaseSync } = require('node:sqlite');
  const old = new DatabaseSync(path.join(dir, 'eh-two-eh.db'));
  // the entries table as the first release made it, before any migration
  old.exec(`CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, title TEXT NOT NULL, author TEXT NOT NULL,
    created_at TEXT NOT NULL, body TEXT, url TEXT, items TEXT, done INTEGER NOT NULL DEFAULT 0, amount REAL, currency TEXT,
    paid_by TEXT, chart_json TEXT, table_json TEXT, file_id INTEGER)`);
  for (const t of ['old one', 'old two', 'old three']) old.prepare("INSERT INTO entries (type, title, author, created_at, body) VALUES ('note', ?, 'partner-a-muse', '2026-01-01T00:00:00.000Z', 'kept')").run(t);
  old.close();
  const s = await startServer({ DATA_DIR: dir });
  try {
    const { entries } = (await restClient(s.base)('GET', '/api/dashboard')).body;
    assert.deepEqual(entries.map((e) => [e.id, e.title, e.body, e.pinned]), [[1, 'old one', 'kept', undefined], [2, 'old two', 'kept', undefined], [3, 'old three', 'kept', undefined]]);
  } finally {
    await s.stop();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
