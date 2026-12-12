// Repeating calendar events: the rules, the API, the agents' view, and an
// upgrade of a database made before repeats existed (nothing in it may change).
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const { checkRepeat, occurrences, expand, describeRepeat } = require('../public/dates.js');
const { startServer, restClient, mcpClient } = require('./helpers');

const dates = (ev, from, to) => occurrences(ev, from, to).map((o) => o.date);
const ZONES = ['Asia/Singapore', 'Asia/Seoul', 'UTC', 'America/Los_Angeles', 'Pacific/Kiritimati', 'Pacific/Pago_Pago'];
function inZone(tz, fn) {
  const prev = process.env.TZ;
  process.env.TZ = tz;
  try { return fn(); } finally { if (prev === undefined) delete process.env.TZ; else process.env.TZ = prev; }
}

// --- the rules -------------------------------------------------------------
test('weekly, fortnightly, several weekdays, skipped dates', () => {
  const ev = { date: '2026-12-01', repeat: { every: 'week' } }; // a Tuesday
  assert.deepEqual(dates(ev, '2026-12-01', '2026-12-31'), ['2026-12-01', '2026-12-08', '2026-12-15', '2026-12-22', '2026-12-29']);
  assert.deepEqual(dates({ ...ev, repeat: { every: 'week', interval: 2 } }, '2026-12-01', '2026-12-31'), ['2026-12-01', '2026-12-15', '2026-12-29']);
  assert.deepEqual(dates({ ...ev, repeat: { every: 'week', on: ['tue', 'sat'] } }, '2026-12-01', '2026-12-14'), ['2026-12-01', '2026-12-05', '2026-12-08', '2026-12-12']);
  assert.deepEqual(dates({ ...ev, skipDates: ['2026-12-15'] }, '2026-12-01', '2026-12-20'), ['2026-12-01', '2026-12-08']);
  // A weekday before the start date in the first week is not included.
  assert.deepEqual(dates({ date: '2026-12-03', repeat: { every: 'week', on: ['mon', 'thu'] } }, '2026-11-30', '2026-12-08'), ['2026-12-03', '2026-12-07']);
});

test('monthly on the 31st and yearly on 29 February fall back to the last day', () => {
  assert.deepEqual(dates({ date: '2027-01-31', repeat: { every: 'month' } }, '2027-01-01', '2027-04-30'), ['2027-01-31', '2027-02-28', '2027-03-31', '2027-04-30']);
  assert.deepEqual(dates({ date: '2028-02-29', repeat: { every: 'year' } }, '2028-01-01', '2032-12-31'), ['2028-02-29', '2029-02-28', '2030-02-28', '2031-02-28', '2032-02-29']);
});

test('until and count stop it; count includes skipped dates', () => {
  assert.deepEqual(dates({ date: '2026-12-01', repeat: { every: 'day', until: '2026-12-03' } }, '2026-01-01', '2027-12-31'), ['2026-12-01', '2026-12-02', '2026-12-03']);
  assert.deepEqual(dates({ date: '2026-12-01', repeat: { every: 'day', count: 3 }, skipDates: ['2026-12-02'] }, '2026-01-01', '2027-12-31'), ['2026-12-01', '2026-12-03']);
});

test('a multi-day repeat keeps its length, and one that started earlier still shows', () => {
  const ev = { date: '2026-12-20', endDate: '2026-12-22', repeat: { every: 'week', interval: 2 } };
  assert.deepEqual(occurrences(ev, '2026-12-21', '2027-01-06'), [{ date: '2026-12-20', endDate: '2026-12-22' }, { date: '2027-01-03', endDate: '2027-01-05' }]);
  assert.deepEqual(dates({ date: '2020-01-07', repeat: { every: 'week' } }, '2026-12-01', '2026-12-10'), ['2026-12-01', '2026-12-08']);
});

test('the same dates in every time zone', () => {
  const want = inZone('UTC', () => dates({ date: '2026-03-01', repeat: { every: 'week', on: ['sun', 'wed'] } }, '2026-03-01', '2026-11-30'));
  for (const tz of ZONES) assert.deepEqual(inZone(tz, () => dates({ date: '2026-03-01', repeat: { every: 'week', on: ['sun', 'wed'] } }, '2026-03-01', '2026-11-30')), want, tz);
});

test('expand leaves one-off events alone and gives each repeat its date', () => {
  const one = { id: 1, date: '2026-12-21', endDate: '2027-01-10' };
  const list = expand([one, { id: 2, date: '2026-12-01', repeat: { every: 'week' } }], '2026-12-01', '2026-12-14');
  assert.equal(list.find((e) => e.id === 1), one);
  assert.deepEqual(list.filter((e) => e.id === 2).map((e) => e.occurrence), ['2026-12-01', '2026-12-08']);
});

test('checkRepeat accepts shorthands and explains mistakes', () => {
  assert.deepEqual(checkRepeat('weekly', '2026-12-01').repeat, { every: 'week' });
  assert.deepEqual(checkRepeat('fortnightly').repeat, { every: 'week', interval: 2 });
  assert.deepEqual(checkRepeat({ every: 'weeks', on: ['Tuesday'] }, '2026-12-01').repeat, { every: 'week' });
  assert.deepEqual(checkRepeat({ every: 'week', on: ['fri', 'tue'] }, '2026-12-01').repeat, { every: 'week', on: ['tue', 'fri'] });
  assert.equal(checkRepeat(null).repeat, null);
  for (const [bad, msg] of [[{ every: 'hour' }, /every/], [{ every: 'month', on: ['mon'] }, /weekly/], [{ every: 'week', on: ['someday'] }, /weekdays/],
    [{ every: 'day', interval: 0 }, /interval/], [{ every: 'day', until: '2026-01-01' }, /before/], [{ every: 'day', count: 0 }, /count/], [{ every: 'day', times: 3 }, /does not take/], ['sometimes', /object/]]) {
    assert.match(checkRepeat(bad, '2026-12-01').error, msg, JSON.stringify(bad));
  }
  assert.equal(describeRepeat({ every: 'week', on: ['tue', 'fri'] }), 'every week on Tue and Fri');
  assert.equal(describeRepeat({ every: 'month', interval: 2, until: '2027-06-30' }), 'every 2 months until 2027-06-30');
  assert.equal(describeRepeat({ every: 'week' }, '2026-12-01'), 'every week on Tue');
});

// --- the API ---------------------------------------------------------------
let server, api;
before(async () => { server = await startServer(); api = restClient(server.base); });
after(async () => { await server.stop(); });

test('create a repeating event, skip a date, see the occurrences', async () => {
  const r = await api('POST', '/api/events', { title: '🧗 Climbing', date: '2026-12-01', time: '19:30', repeat: { every: 'week' }, author: 'gabriel-muse' });
  assert.equal(r.status, 201);
  const ev = r.body.event;
  assert.deepEqual([ev.repeat, ev.repeatText], [{ every: 'week' }, 'every week on Tue']);
  const s = await api('PATCH', `/api/events/${ev.id}`, { skipDate: '2026-12-15', author: 'lexuan-muse' });
  assert.deepEqual(s.body.event.skipDates, ['2026-12-15']);
  await api('PATCH', `/api/events/${ev.id}`, { skipDate: '2026-12-15', author: 'lexuan-muse' }); // twice is harmless
  const cal = await api('GET', '/api/calendar?from=2026-12-01&to=2026-12-31');
  assert.deepEqual(cal.body.occurrences.filter((o) => o.id === ev.id).map((o) => o.date), ['2026-12-01', '2026-12-08', '2026-12-22', '2026-12-29']);
  assert.equal(cal.body.events.filter((e) => e.id === ev.id).length, 1, 'events lists each event once');
  const log = (await api('GET', '/api/activity')).body.activity.map((a) => a.description);
  assert.ok(log.includes('added "🧗 Climbing" to the calendar on 2026-12-01, repeating every week on Tue'));
  assert.ok(log.includes('left out 2026-12-15 of "🧗 Climbing" on the calendar'));
  // Bring the date back, change the rule, stop it repeating.
  assert.equal((await api('PATCH', `/api/events/${ev.id}`, { skipDates: [], author: 'x-muse' })).body.event.skipDates, undefined);
  assert.equal((await api('PATCH', `/api/events/${ev.id}`, { repeat: 'fortnightly', author: 'x-muse' })).body.event.repeatText, 'every 2 weeks on Tue');
  const off = (await api('PATCH', `/api/events/${ev.id}`, { repeat: null, author: 'x-muse' })).body.event;
  assert.equal(off.repeat, undefined);
});

test('bad repeats and ranges get readable errors', async () => {
  for (const body of [{ repeat: { every: 'hour' } }, { repeat: { every: 'day', until: '2020-01-01' } }]) {
    const r = await api('POST', '/api/events', { title: 'x', date: '2026-12-01', author: 'a-muse', ...body });
    assert.equal(r.status, 400);
    assert.match(r.body.error, /repeat/);
  }
  assert.equal((await api('GET', '/api/calendar?from=2026-01-01')).status, 400);
  assert.equal((await api('GET', '/api/calendar?from=2026-01-01&to=2030-01-01')).status, 400);
  const e = (await api('POST', '/api/events', { title: 'x', date: '2026-12-01', author: 'a-muse' })).body.event;
  assert.equal((await api('PATCH', `/api/events/${e.id}`, { skipDate: 'tuesday', author: 'a-muse' })).status, 400);
  assert.equal((await api('PATCH', `/api/events/${e.id}`, { skipDate: '2026-12-08', skipDates: [], author: 'a-muse' })).status, 400);
});

test('one-off events look exactly as before', async () => {
  const e = (await api('POST', '/api/events', { title: '🎄 Dinner', date: '2026-12-25', author: 'a-muse' })).body.event;
  assert.deepEqual(Object.keys(e).sort(), ['author', 'createdAt', 'date', 'endDate', 'id', 'location', 'note', 'time', 'title', 'version']);
});

test('MCP: add_event with repeat, update_event with skipDate, get_calendar with a range', async () => {
  const mcp = mcpClient(server.base);
  const made = await mcp.tool('add_event', { title: '🎂 Birthday', date: '2027-03-14', repeat: { every: 'year' }, author: 'gabriel-muse' });
  assert.equal(made.isError, false);
  const id = made.data.event.id;
  await mcp.tool('update_event', { id, skipDate: '2028-03-14', author: 'gabriel-muse' });
  const cal = await mcp.tool('get_calendar', { from: '2027-01-01', to: '2029-12-31' });
  assert.deepEqual(cal.data.occurrences.filter((o) => o.id === id).map((o) => o.date), ['2027-03-14', '2029-03-14']);
  const tools = (await mcp.rpc('tools/list')).body.result.tools;
  assert.match(tools.find((t) => t.name === 'add_event').description, /repeat/);
});

// --- upgrading a database from before repeats ------------------------------
test('a database made before repeats existed upgrades with every row intact', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'eh-two-eh-upgrade-'));
  const OLD_SCHEMA = `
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
  const db = new DatabaseSync(path.join(dir, 'eh-two-eh.db'));
  db.exec(OLD_SCHEMA);
  db.prepare('INSERT INTO events (title, date, end_date, time, location, note, author, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)')
    .run('✈️ Fly to Seoul', '2026-12-20', null, '09:00', 'Changi', 'KE644', 'partner-a-muse', '2026-12-01T00:00:00.000Z');
  db.prepare('INSERT INTO events (title, date, end_date, time, location, note, author, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)')
    .run('🇰🇷 Korea trip', '2026-12-20', '2027-01-10', null, null, null, 'partner-a-muse', '2026-12-01T00:00:00.000Z');
  db.prepare("INSERT INTO entries (type, title, author, created_at, items) VALUES ('list', 'Packing', 'partner-b-muse', '2026-12-02T00:00:00.000Z', ?)")
    .run(JSON.stringify([{ text: 'Passport', done: true }, { text: 'Charger', done: false }]));
  db.prepare("INSERT INTO activity (actor, action, description, created_at) VALUES ('partner-a-muse', 'added', 'added \"Fly to Seoul\"', '2026-12-01T00:00:00.000Z')").run();
  db.close();
  const up = await startServer({ DATA_DIR: dir });
  try {
    const a = restClient(up.base);
    const cal = (await a('GET', '/api/calendar')).body.events;
    assert.deepEqual(cal.map((e) => [e.id, e.title, e.date, e.endDate, e.time, e.location, e.note, e.author, e.createdAt, e.version, e.repeat]), [
      [1, '✈️ Fly to Seoul', '2026-12-20', null, '09:00', 'Changi', 'KE644', 'partner-a-muse', '2026-12-01T00:00:00.000Z', 1, undefined],
      [2, '🇰🇷 Korea trip', '2026-12-20', '2027-01-10', null, null, null, 'partner-a-muse', '2026-12-01T00:00:00.000Z', 1, undefined],
    ]);
    const list = (await a('GET', '/api/dashboard')).body.entries[0];
    assert.deepEqual([list.title, list.items], ['Packing', [{ text: 'Passport', done: true }, { text: 'Charger', done: false }]]);
    assert.equal((await a('GET', '/api/activity')).body.activity.length, 1);
    // Old events can be made to repeat, and new ones work alongside them.
    const r = await a('PATCH', '/api/events/1', { repeat: 'yearly', author: 'gabriel-muse' });
    assert.equal(r.body.event.repeatText, 'every year');
    const occ = (await a('GET', '/api/calendar?from=2027-12-01&to=2027-12-31')).body.occurrences;
    assert.deepEqual(occ.map((o) => [o.title, o.date]), [['✈️ Fly to Seoul', '2027-12-20']]);
  } finally {
    await up.stop();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
