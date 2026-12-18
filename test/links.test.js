// Links between dashboard entries and calendar events: REST, MCP, the trash,
// version checks, and an upgrade of a database made before links existed.
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const { startServer, restClient, mcpClient } = require('./helpers');

let server, api, mcp;
before(async () => { server = await startServer(); api = restClient(server.base); mcp = mcpClient(server.base); });
after(async () => { await server.stop(); });

const A = 'partner-a-claude';
const addEvent = async (title, date) => (await api('POST', '/api/events', { title, date, author: A })).body.event;
const addNote = async (title, extra = {}) => (await api('POST', '/api/entries', { type: 'note', title, author: A, ...extra }));

test('an entry links events; both sides show it everywhere', async () => {
  const ev = await addEvent('🌊 Busan trip', '2026-12-25');
  const r = await addNote('Busan plan', { eventIds: [ev.id] });
  assert.equal(r.status, 201);
  assert.deepEqual(r.body.entry.eventIds, [ev.id]);
  const dash = (await api('GET', '/api/dashboard')).body.entries.find((e) => e.id === r.body.entry.id);
  assert.deepEqual(dash.eventIds, [ev.id]);
  const cal = (await api('GET', '/api/calendar')).body.events.find((e) => e.id === ev.id);
  assert.deepEqual(cal.entryIds, [r.body.entry.id]);
  const ov = (await api('GET', '/api/overview')).body;
  assert.deepEqual(ov.events.find((e) => e.id === ev.id).entryIds, [r.body.entry.id]);
  assert.deepEqual(ov.entries.find((e) => e.id === r.body.entry.id).eventIds, [ev.id]);
  // occurrences carry the link too
  const occ = (await api('GET', '/api/calendar?from=2026-12-01&to=2026-12-31')).body.occurrences.find((e) => e.id === ev.id);
  assert.deepEqual(occ.entryIds, [r.body.entry.id]);
});

test('an unlinked entry keeps its exact old shape', async () => {
  const r = await addNote('Plain', { body: 'b' });
  assert.ok(!('eventIds' in r.body.entry));
});

test('unknown or bad ids are refused, nothing saved', async () => {
  const before = (await api('GET', '/api/dashboard')).body.entries.length;
  let r = await addNote('Nope', { eventIds: [99999] });
  assert.equal(r.status, 400);
  assert.match(r.body.error, /no calendar event with id 99999/);
  r = await addNote('Nope', { eventIds: 'x' });
  assert.equal(r.status, 400);
  r = await api('POST', '/api/events', { title: 'x', date: '2026-12-01', entryIds: [99999], author: A });
  assert.equal(r.status, 400);
  assert.match(r.body.error, /no dashboard entry with id 99999/);
  assert.equal((await api('GET', '/api/dashboard')).body.entries.length, before);
});

test('PATCH replaces the list, [] unlinks, and the change is logged', async () => {
  const e1 = await addEvent('✈️ Fly out', '2027-01-02');
  const e2 = await addEvent('✈️ Fly back', '2027-01-09');
  const { entry } = (await addNote('Flights')).body;
  let r = await api('PATCH', `/api/entries/${entry.id}`, { eventIds: [e1.id, e2.id], author: A });
  assert.equal(r.status, 200);
  assert.deepEqual(r.body.entry.eventIds, [e1.id, e2.id]);
  assert.equal(r.body.entry.version, entry.version + 1);
  r = await api('PATCH', `/api/entries/${entry.id}`, { eventIds: [e2.id], title: 'Flights (KE)', author: A });
  assert.deepEqual(r.body.entry.eventIds, [e2.id]);
  r = await api('PATCH', `/api/entries/${entry.id}`, { eventIds: [], author: A });
  assert.ok(!('eventIds' in r.body.entry));
  const { activity } = (await api('GET', '/api/activity')).body;
  assert.ok(activity.some((a) => a.description === 'linked "Flights" to 2 calendar events'));
  assert.ok(activity.some((a) => a.description === 'unlinked "Flights (KE)" from the calendar'));
});

test('an event links entries from its side, with version checks', async () => {
  const { entry } = (await addNote('Dinner menu')).body;
  const ev = await addEvent('🎄 Christmas dinner', '2026-12-25');
  let r = await api('PATCH', `/api/events/${ev.id}`, { entryIds: [entry.id], author: A });
  assert.equal(r.status, 200);
  assert.deepEqual(r.body.event.entryIds, [entry.id]);
  const { activity } = (await api('GET', '/api/activity')).body;
  assert.ok(activity.some((a) => a.description === 'linked "🎄 Christmas dinner" on the calendar to a dashboard entry'));
  // a stale ifVersion changes nothing, links included
  r = await api('PATCH', `/api/events/${ev.id}`, { entryIds: [], ifVersion: 1, author: A });
  assert.equal(r.status, 409);
  const cal = (await api('GET', '/api/calendar')).body.events.find((e) => e.id === ev.id);
  assert.deepEqual(cal.entryIds, [entry.id]);
  // other edits leave links alone
  r = await api('PATCH', `/api/events/${ev.id}`, { time: '19:00', author: A });
  assert.deepEqual(r.body.event.entryIds, [entry.id]);
  r = await api('PATCH', `/api/entries/${entry.id}`, { body: 'Roast', author: A });
  assert.deepEqual(r.body.entry.eventIds, [ev.id]);
});

test('add_entry with event adds both and links them in one call', async () => {
  const r = await api('POST', '/api/entries', { type: 'html', title: 'Seoul plan', body: '<p>hi</p>', event: { title: '🇰🇷 Seoul', date: '2026-12-21', endDate: '2027-01-10' }, author: A });
  assert.equal(r.status, 201);
  assert.equal(r.body.event.title, '🇰🇷 Seoul');
  assert.deepEqual(r.body.event.entryIds, [r.body.entry.id]);
  assert.deepEqual(r.body.entry.eventIds, [r.body.event.id]);
  const bad = await api('POST', '/api/entries', { type: 'note', title: 'x', event: { date: 'soon' }, author: A });
  assert.equal(bad.status, 400);
});

test('trash hides a link; restore brings it back', async () => {
  const ev = await addEvent('🧗 Climbing', '2027-01-05');
  const { entry } = (await addNote('Gym list', { eventIds: [ev.id] })).body;
  await api('DELETE', `/api/events/${ev.id}?author=${A}`);
  let e = (await api('GET', '/api/dashboard')).body.entries.find((x) => x.id === entry.id);
  assert.ok(!('eventIds' in e));
  const r = await api('POST', `/api/events/${ev.id}/restore`, { author: A });
  assert.deepEqual(r.body.event.entryIds, [entry.id]);
  e = (await api('GET', '/api/dashboard')).body.entries.find((x) => x.id === entry.id);
  assert.deepEqual(e.eventIds, [ev.id]);
  await api('DELETE', `/api/entries/${entry.id}?author=${A}`);
  const back = await api('POST', `/api/entries/${entry.id}/restore`, { author: A });
  assert.deepEqual(back.body.entry.eventIds, [ev.id]);
});

test('MCP: tools take eventIds, entryIds and event', async () => {
  const { tools } = (await mcp.rpc('tools/list')).body.result;
  const t = Object.fromEntries(tools.map((x) => [x.name, x.inputSchema.properties]));
  assert.ok(t.add_entry.eventIds && t.add_entry.event && t.update_entry.eventIds && t.add_event.entryIds && t.update_event.entryIds);
  const r = await mcp.tool('add_entry', { type: 'note', title: 'via MCP', event: { title: '🍜 Ramen', date: '2027-02-01' }, author: A });
  assert.equal(r.isError, false);
  assert.deepEqual(r.data.entry.eventIds, [r.data.event.id]);
  const init = (await mcp.rpc('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 't', version: '1' } })).body.result;
  assert.match(init.instructions, /eventIds/);
  assert.match(init.instructions, /without being asked/);
});

test('a database made before links existed upgrades with every row intact', async () => {
  // boot once on a fresh database, then drop the new table: a pre-links db
  const keepDir = fs.mkdtempSync(path.join(os.tmpdir(), 'eh-two-eh-links-'));
  const s2 = await startServer({ DATA_DIR: keepDir });
  const a2 = restClient(s2.base);
  await a2('POST', '/api/entries', { type: 'note', title: 'old', body: 'keep me', author: A });
  await a2('POST', '/api/events', { title: 'old event', date: '2026-12-01', author: A });
  await s2.stop();
  const file = path.join(keepDir, 'eh-two-eh.db');
  const raw = new DatabaseSync(file);
  raw.exec('DROP TABLE entry_events');
  const snap = (db) => Object.fromEntries(['entries', 'events', 'activity', 'files', 'agents'].map((t) => [t, db.prepare(`SELECT * FROM ${t} ORDER BY rowid`).all()]));
  const beforeRows = JSON.stringify(snap(raw));
  raw.close();
  const s3 = await startServer({ DATA_DIR: keepDir });
  try {
    const a3 = restClient(s3.base);
    const { entries } = (await a3('GET', '/api/dashboard')).body;
    assert.equal(entries[0].body, 'keep me');
    const db = new DatabaseSync(file);
    assert.equal(JSON.stringify(snap(db)), beforeRows);
    db.close();
    const r = await a3('PATCH', `/api/entries/${entries[0].id}`, { eventIds: [1], author: A });
    assert.deepEqual(r.body.entry.eventIds, [1]);
  } finally {
    await s3.stop();
    fs.rmSync(keepDir, { recursive: true, force: true });
  }
});
