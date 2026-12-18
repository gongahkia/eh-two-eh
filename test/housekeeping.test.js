// The monthly clear-out: which events count as past, one user asked at a
// time, the first answer settles the month, and the purge that follows keeps
// the dashboard and its history. Plus the storage figure.
'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const { startServer, restClient } = require('./helpers');

const H = 'partner-a-claude';
async function setup(api) {
  const ev = async (b) => (await api('POST', '/api/events', { author: H, ...b })).body.event.id;
  const ids = {
    past: await ev({ title: 'old dinner', date: '2020-03-01' }),
    pastTrip: await ev({ title: 'old trip', date: '2020-03-01', endDate: '2020-03-05' }),
    endedRepeat: await ev({ title: 'old class', date: '2020-01-06', repeat: { every: 'week', count: 3 } }),
    ongoingRepeat: await ev({ title: 'climbing', date: '2020-01-07', repeat: { every: 'week' } }),
    spansIn: await ev({ title: 'long stay', date: '2020-01-01', endDate: '2099-01-01' }),
    future: await ev({ title: 'later', date: '2099-01-01' }),
  };
  const key = async (id, canWrite = true) => (await api('POST', '/api/agents', { id, canWrite })).body.apiKey;
  return { ids, a: await key('partner-a-muse'), b: await key('partner-b-muse'), ro: await key('partner-b-viewer', false) };
}

test('one user is asked, the first answer settles it, the purge keeps the dashboard', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'eh-two-eh-hk-'));
  let server = await startServer({ DATA_DIR: dir });
  try {
    let api = restClient(server.base);
    const note = (await api('POST', '/api/entries', { type: 'note', title: 'keep me', author: H })).body.entry;
    const { ids, a, b, ro } = await setup(api);
    const asA = (m, p, body) => api(m, p, body, { key: a });
    const asB = (m, p, body) => api(m, p, body, { key: b });

    // A is shown it first and holds it; B and a read-only key are not asked
    const hk = (await asA('GET', '/api/overview')).body.housekeeping;
    assert.ok(hk && /^\d{4}-\d{2}$/.test(hk.month));
    assert.deepEqual(hk.pastEvents.map((e) => e.id).sort((x, y) => x - y), [ids.past, ids.pastTrip, ids.endedRepeat].sort((x, y) => x - y));
    assert.match(hk.ask, /Ask your user/);
    assert.equal((await asB('GET', '/api/overview')).body.housekeeping, undefined);
    assert.equal((await asB('GET', '/api/changes')).body.housekeeping, undefined);
    assert.equal((await api('GET', '/api/overview', undefined, { key: ro })).body.housekeeping, undefined);
    assert.ok((await asA('GET', '/api/changes')).body.housekeeping, 'still A\'s to ask');

    // A's hold runs out: now B is asked, and A is not
    const raw = new DatabaseSync(path.join(dir, 'eh-two-eh.db'));
    raw.prepare('UPDATE housekeeping SET offered_at = ?').run('2000-01-01T00:00:00.000Z');
    assert.ok((await asB('GET', '/api/overview')).body.housekeeping);
    assert.equal((await asA('GET', '/api/overview')).body.housekeeping, undefined);

    // B's user says clear; A's later answer is refused
    let r = await asB('POST', '/api/housekeeping', { clear: 'yes' });
    assert.equal(r.status, 400);
    r = await asB('POST', '/api/housekeeping', { clear: true });
    assert.equal(r.status, 200);
    assert.equal(r.body.decision, 'clear');
    assert.equal(r.body.cleared, 3);
    r = await asA('POST', '/api/housekeeping', { clear: false });
    assert.equal(r.status, 409);
    assert.match(r.body.error, /already decided .* by partner-b-muse/);
    assert.equal((await asA('GET', '/api/overview')).body.housekeeping, undefined);
    assert.equal((await asB('GET', '/api/overview')).body.housekeeping, undefined);

    const cal = (await api('GET', '/api/calendar')).body.events.map((e) => e.id).sort((x, y) => x - y);
    assert.deepEqual(cal, [ids.ongoingRepeat, ids.spansIn, ids.future].sort((x, y) => x - y));
    assert.equal((await api('GET', '/api/trash')).body.events.length, 3);
    const act = (await api('GET', '/api/activity')).body.activity;
    assert.ok(act.some((x) => x.actor === 'partner-b-muse' && /cleared 3 past events/.test(x.description)));

    // a restore still works
    r = await api('POST', `/api/events/${ids.past}/restore`, { author: H });
    assert.equal(r.status, 200);

    // the trash empties: those events and their activity go; the rest stays
    const before = raw.prepare('SELECT COUNT(*) AS n FROM activity').get().n;
    raw.prepare('UPDATE events SET deleted_at = ? WHERE deleted_at IS NOT NULL').run('2000-01-01T00:00:00.000Z');
    raw.close();
    await server.stop();
    server = await startServer({ DATA_DIR: dir });
    api = restClient(server.base);
    const db = new DatabaseSync(path.join(dir, 'eh-two-eh.db'));
    const gone = [ids.pastTrip, ids.endedRepeat];
    assert.equal(db.prepare(`SELECT COUNT(*) AS n FROM events WHERE id IN (${gone.join(',')})`).get().n, 0);
    assert.equal(db.prepare(`SELECT COUNT(*) AS n FROM activity WHERE target IN (${gone.map((g) => `'event:${g}'`).join(',')})`).get().n, 0);
    assert.equal(db.prepare('SELECT COUNT(*) AS n FROM activity').get().n, before - 2);
    assert.ok(db.prepare(`SELECT COUNT(*) AS n FROM activity WHERE target = 'event:${ids.past}'`).get().n >= 1, 'a restored event keeps its history');
    assert.ok(db.prepare(`SELECT COUNT(*) AS n FROM activity WHERE target = 'entry:${note.id}'`).get().n >= 1, 'dashboard history is kept');
    db.close();
    assert.equal((await api('GET', '/api/dashboard')).body.entries.length, 1);
  } finally {
    await server.stop();
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test('keep is an answer too; nothing to ask when nothing is past', async () => {
  const server = await startServer();
  try {
    const api = restClient(server.base);
    assert.equal((await api('GET', '/api/overview')).body.housekeeping, undefined);
    await api('POST', '/api/events', { title: 'old', date: '2020-01-01', author: H });
    assert.ok((await api('GET', '/api/overview')).body.housekeeping, 'the hub key is asked too');
    const r = await api('POST', '/api/housekeeping', { clear: false, author: H });
    assert.equal(r.body.decision, 'keep');
    assert.equal(r.body.cleared, 0);
    assert.equal((await api('GET', '/api/calendar')).body.events.length, 1);
    assert.equal((await api('GET', '/api/overview')).body.housekeeping, undefined);
  } finally { await server.stop(); }
});

test('storage: totals by kind and the largest files', async () => {
  const server = await startServer();
  try {
    const api = restClient(server.base);
    await api('POST', '/api/files', { fileName: 'a.txt', mimeType: 'text/plain', dataBase64: Buffer.alloc(300000, 'a').toString('base64'), author: H });
    const s = (await api('GET', '/api/storage')).body;
    assert.equal(s.byKind.files.count, 1);
    assert.ok(s.totalMB >= 0.28);
    assert.equal(s.largestFiles[0].fileName, 'a.txt');
  } finally { await server.stop(); }
});
