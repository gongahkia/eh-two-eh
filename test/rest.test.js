// REST API: every route and entry type, with the request shapes the README
// documents. These are the calls existing agents (Muse) already make, so a
// failure here means a breaking change for them.
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { startServer, restClient } = require('./helpers');

let server;
let api;
before(async () => { server = await startServer(); api = restClient(server.base); });
after(async () => { await server.stop(); });

test('health needs no auth', async () => {
  const r = await api('GET', '/api/health', undefined, { key: null });
  assert.equal(r.status, 200);
  assert.deepEqual(r.body, { ok: true, service: 'eh-two-eh' });
});

test('creates every README entry type with a Muse author', async () => {
  const examples = [
    { type: 'note', title: 'Our anniversary is 1 July', body: 'Heads-up goes out on 1 June.', author: 'partner-a-muse' },
    { type: 'link', title: 'Our Seoul plan', url: 'https://example.com/plan', author: 'partner-b-muse' },
    { type: 'list', title: 'Korea trip — to pack', items: ['Passports', 'Power bank', 'Winter jackets'], author: 'partner-b-muse' },
    { type: 'task', title: 'Collect the refund', body: '28–31 Dec.', author: 'partner-a-muse' },
    { type: 'expense', title: 'Dinner in Seoul', amount: 45000, currency: 'KRW', paidBy: 'partner-a', author: 'partner-a-muse' },
    { type: 'html', title: 'Countdown', body: '<div style="font-size:32px">9 days to Seoul</div>', author: 'partner-a-muse' },
    { type: 'svg', title: 'Seoul to Busan', body: '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>', author: 'partner-b-muse' },
    { type: 'chart', title: 'Spending', chart: { kind: 'bar', unit: 'KRW', series: [{ label: 'Food', value: 120000 }] }, author: 'partner-a-muse' },
    { type: 'table', title: 'KTX times', table: { columns: ['Train', 'Departs'], rows: [['KTX 103', '09:28']] }, author: 'partner-b-muse' },
    { type: 'stat', title: 'Days in Korea', amount: 21, body: 'Seoul 21 Dec – 10 Jan', author: 'partner-a-muse' },
  ];
  for (const ex of examples) {
    const r = await api('POST', '/api/entries', ex);
    assert.equal(r.status, 201, `${ex.type}: ${r.text}`);
    const e = r.body.entry;
    assert.equal(e.type, ex.type);
    assert.equal(e.title, ex.title);
    assert.equal(e.author, ex.author);
    assert.ok(Number.isInteger(e.id));
    assert.ok(e.createdAt);
  }
  const { body } = await api('GET', '/api/dashboard');
  const byType = Object.fromEntries(body.entries.map((e) => [e.type, e]));
  assert.deepEqual(byType.list.items, [
    { text: 'Passports', done: false }, { text: 'Power bank', done: false }, { text: 'Winter jackets', done: false },
  ]);
  assert.equal(byType.task.done, false);
  assert.deepEqual(byType.chart.chart.series, [{ label: 'Food', value: 120000 }]);
  assert.deepEqual(byType.table.table.rows, [['KTX 103', '09:28']]);
  assert.equal(byType.stat.amount, 21);
  assert.equal(byType.link.url, 'https://example.com/plan');

  // Every write is logged with who did it.
  const activity = (await api('GET', '/api/activity')).body.activity.map((a) => `${a.actor}: ${a.description}`);
  for (const ex of examples) {
    assert.ok(activity.includes(`${ex.author}: added a ${ex.type}: "${ex.title}"`), `no activity row for the ${ex.type}`);
  }
});

test('events and file uploads are logged too', async () => {
  await api('POST', '/api/events', { title: 'Logged event', date: '2026-12-31', author: 'partner-b-claude' });
  await api('POST', '/api/files', { fileName: 'logged.txt', mimeType: 'text/plain', dataBase64: 'aGk=', author: 'partner-b-claude' });
  const activity = (await api('GET', '/api/activity')).body.activity.map((a) => `${a.actor}: ${a.description}`);
  assert.ok(activity.includes('partner-b-claude: added "Logged event" to the calendar on 2026-12-31'));
  assert.ok(activity.includes('partner-b-claude: uploaded a file: "logged.txt"'));
});

test('response shape of a created entry is exactly the documented fields', async () => {
  const r = await api('POST', '/api/entries', { type: 'note', title: 'Shape', body: 'b', author: 'partner-a-muse' });
  assert.deepEqual(Object.keys(r.body.entry).sort(), ['author', 'body', 'createdAt', 'id', 'title', 'type', 'version']);
});

test('accepts any agent id and rejects malformed ones', async () => {
  for (const author of ['partner-b-claude', 'partner-a-dots', 'partner-b-duet', 'partner-a:chatgpt', 'gabriel-muse']) {
    const r = await api('POST', '/api/entries', { type: 'note', title: `from ${author}`, author });
    assert.equal(r.status, 201, author);
  }
  for (const author of ['', 'has spaces', '-leading-dash', 'x'.repeat(65), 42, undefined]) {
    const r = await api('POST', '/api/entries', { type: 'note', title: 'bad', author });
    assert.equal(r.status, 400, `author ${JSON.stringify(author)} should be rejected`);
    assert.match(r.body.error, /author/);
  }
});

test('validates input with readable errors', async () => {
  const cases = [
    [{ type: 'nope', title: 't', author: 'partner-a-muse' }, /type must be one of/],
    [{ type: 'note', author: 'partner-a-muse' }, /title is required/],
    [{ type: 'expense', title: 't', amount: 0, currency: 'SGD', paidBy: 'partner-a', author: 'partner-a-muse' }, /amount/],
    [{ type: 'expense', title: 't', amount: 5, paidBy: 'partner-a', author: 'partner-a-muse' }, /currency/],
    [{ type: 'expense', title: 't', amount: 5, currency: 'SGD', paidBy: 'partner-a-muse', author: 'partner-a-muse' }, /paidBy/],
    [{ type: 'link', title: 't', author: 'partner-a-muse' }, /url/],
    [{ type: 'chart', title: 't', chart: { kind: 'pie', series: [{ label: 'a', value: 1 }] }, author: 'partner-a-muse' }, /chart.kind/],
    [{ type: 'chart', title: 't', chart: { kind: 'bar', series: [] }, author: 'partner-a-muse' }, /series/],
    [{ type: 'table', title: 't', table: { columns: 'x' }, author: 'partner-a-muse' }, /table/],
  ];
  for (const [body, re] of cases) {
    const r = await api('POST', '/api/entries', body);
    assert.equal(r.status, 400, JSON.stringify(body));
    assert.match(r.body.error, re);
  }
});

test('patches tasks, list items and fields, and logs each change', async () => {
  const task = (await api('POST', '/api/entries', { type: 'task', title: 'Book KTX', author: 'partner-a-muse' })).body.entry;
  let r = await api('PATCH', `/api/entries/${task.id}`, { done: true, author: 'partner-a-muse' });
  assert.equal(r.status, 200);
  assert.equal(r.body.entry.done, true);

  const list = (await api('POST', '/api/entries', { type: 'list', title: 'Pack', items: ['A', 'B'], author: 'partner-b-muse' })).body.entry;
  r = await api('PATCH', `/api/entries/${list.id}`, { itemIndex: 1, itemDone: true, author: 'partner-b-dots' });
  assert.deepEqual(r.body.entry.items, [{ text: 'A', done: false }, { text: 'B', done: true }]);

  // Out-of-range item index is ignored (original behaviour), not an error.
  r = await api('PATCH', `/api/entries/${list.id}`, { itemIndex: 9, itemDone: true, author: 'partner-b-dots' });
  assert.equal(r.status, 200);

  r = await api('PATCH', `/api/entries/${list.id}`, { title: 'Pack (final)', author: 'partner-b-dots' });
  assert.equal(r.body.entry.title, 'Pack (final)');

  r = await api('PATCH', '/api/entries/99999', { title: 'x', author: 'partner-a-muse' });
  assert.equal(r.status, 404);

  const { body } = await api('GET', '/api/activity');
  const descs = body.activity.map((a) => `${a.actor}: ${a.description}`);
  assert.ok(descs.includes('partner-a-muse: completed the task "Book KTX"'));
  assert.ok(descs.includes('partner-b-dots: checked off "B" in "Pack"'));
});

test('deletes entries with the author from the body or the query', async () => {
  const a = (await api('POST', '/api/entries', { type: 'note', title: 'Delete via body', author: 'partner-a-muse' })).body.entry;
  const b = (await api('POST', '/api/entries', { type: 'note', title: 'Delete via query', author: 'partner-a-muse' })).body.entry;
  assert.equal((await api('DELETE', `/api/entries/${a.id}`, { author: 'partner-b-muse' })).status, 200);
  assert.equal((await api('DELETE', `/api/entries/${b.id}?author=partner-b-chatgpt`)).status, 200);
  assert.equal((await api('DELETE', `/api/entries/${a.id}`, { author: 'partner-b-muse' })).status, 404);

  const { body } = await api('GET', '/api/activity');
  const descs = body.activity.map((x) => `${x.actor}: ${x.description}`);
  assert.ok(descs.includes('partner-b-muse: deleted a note: "Delete via body"'));
  assert.ok(descs.includes('partner-b-chatgpt: deleted a note: "Delete via query"'));
  const ids = (await api('GET', '/api/dashboard')).body.entries.map((e) => e.id);
  assert.ok(!ids.includes(a.id) && !ids.includes(b.id));
});

test('delete without a valid author falls back to the original author', async () => {
  const e = (await api('POST', '/api/entries', { type: 'note', title: 'Orphan delete', author: 'partner-a-muse' })).body.entry;
  assert.equal((await api('DELETE', `/api/entries/${e.id}`)).status, 200);
  const { body } = await api('GET', '/api/activity');
  assert.equal(body.activity[0].actor, 'partner-a-muse');
  assert.equal(body.activity[0].description, 'deleted a note: "Orphan delete"');
});

test('calendar events: create, list in date order, validate, delete', async () => {
  const later = await api('POST', '/api/events', { title: 'Fly home', date: '2027-01-10', time: '18:35', author: 'partner-a-muse' });
  const sooner = await api('POST', '/api/events', { title: 'Korea trip', date: '2026-12-21', endDate: '2027-01-10', note: 'Seoul', author: 'partner-a-muse' });
  assert.equal(later.status, 201);
  assert.deepEqual(Object.keys(sooner.body.event).sort(), ['author', 'createdAt', 'date', 'endDate', 'id', 'location', 'note', 'time', 'title', 'version']);
  const { body } = await api('GET', '/api/calendar');
  const titles = body.events.map((e) => e.title);
  assert.ok(titles.indexOf('Korea trip') < titles.indexOf('Fly home'));

  for (const bad of [
    { title: 'x', date: '21-12-2026', author: 'partner-a-muse' },
    { title: 'x', date: '2026-12-21', endDate: 'soon', author: 'partner-a-muse' },
    { date: '2026-12-21', author: 'partner-a-muse' },
    { title: 'x', date: '2026-12-21' },
  ]) {
    assert.equal((await api('POST', '/api/events', bad)).status, 400, JSON.stringify(bad));
  }

  assert.equal((await api('DELETE', `/api/events/${later.body.event.id}`, { author: 'partner-b-muse' })).status, 200);
  assert.equal((await api('DELETE', `/api/events/${later.body.event.id}`)).status, 404);
});

test('files: multipart and JSON uploads round-trip byte for byte', async () => {
  const bytes = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0, 1, 2, 3, 255]);
  const form = new FormData();
  form.append('file', new Blob([bytes], { type: 'image/png' }), 'dot.png');
  form.append('author', 'partner-a-muse');
  form.append('title', 'A dot');
  let r = await api('POST', '/api/files', form);
  assert.equal(r.status, 201, r.text);
  assert.equal(r.body.entry.type, 'file');
  assert.equal(r.body.entry.title, 'A dot');
  assert.deepEqual(r.body.entry.file, { id: r.body.entry.file.id, fileName: 'dot.png', mimeType: 'image/png', size: bytes.length, url: `/api/files/${r.body.entry.file.id}` });

  const dl = await fetch(`${server.base}${r.body.entry.file.url}`, { headers: { Authorization: 'Bearer test-api-key' } });
  assert.equal(dl.headers.get('content-type'), 'image/png');
  assert.deepEqual(Buffer.from(await dl.arrayBuffer()), bytes);

  r = await api('POST', '/api/files', { fileName: 'notes.txt', mimeType: 'text/plain', dataBase64: Buffer.from('hello').toString('base64'), author: 'partner-b-claude' });
  assert.equal(r.status, 201);
  assert.equal(r.body.entry.title, 'notes.txt');
  assert.equal(r.body.entry.author, 'partner-b-claude');

  assert.equal((await api('POST', '/api/files', { fileName: 'x' })).status, 400);
  assert.equal((await api('GET', '/api/files/99999')).status, 404);

  // The dashboard carries file metadata, never the bytes.
  const { body } = await api('GET', '/api/dashboard');
  const fileEntry = body.entries.find((e) => e.title === 'A dot');
  assert.equal(fileEntry.file.fileName, 'dot.png');
  assert.equal(fileEntry.file.data, undefined);
});

test('expense summary splits shared spending per currency', async () => {
  const fresh = await startServer();
  const api2 = restClient(fresh.base);
  try {
    const add = (amount, currency, paidBy) => api2('POST', '/api/entries', { type: 'expense', title: 'x', amount, currency, paidBy, author: 'partner-a-muse' });
    await add(100, 'SGD', 'partner-a');
    await add(40, 'SGD', 'partner-b');
    await add(30000, 'KRW', 'partner-b');
    await add(10.5, 'USD', 'partner-a');
    await add(10.5, 'USD', 'partner-b');
    const { body } = await api2('GET', '/api/dashboard');
    const by = Object.fromEntries(body.expenseSummary.map((s) => [s.currency, s]));
    assert.deepEqual(by.SGD, { currency: 'SGD', partnerAPaid: 100, partnerBPaid: 40, owes: { from: 'partner-b', to: 'partner-a', amount: 30 } });
    assert.deepEqual(by.KRW.owes, { from: 'partner-a', to: 'partner-b', amount: 15000 });
    assert.equal(by.USD.owes, null);
  } finally {
    await fresh.stop();
  }
});

test('overview returns everything in one response', async () => {
  const r = await api('GET', '/api/overview?activityLimit=3');
  assert.equal(r.status, 200);
  assert.deepEqual(Object.keys(r.body).sort(), ['cursor', 'entries', 'events', 'expenseSummary', 'recentActivity', 'recentMessages']);
  assert.equal(r.body.recentActivity.length, 3);
  const dash = (await api('GET', '/api/dashboard')).body;
  assert.deepEqual(r.body.entries, dash.entries);
  assert.deepEqual(r.body.expenseSummary, dash.expenseSummary);
});

test('bad JSON gets a 400, not a 500', async () => {
  const r = await fetch(`${server.base}/api/entries`, { method: 'POST', headers: { Authorization: 'Bearer test-api-key', 'Content-Type': 'application/json' }, body: '{nope' });
  assert.equal(r.status, 400);
  assert.deepEqual(await r.json(), { error: 'invalid JSON body' });
});

test('files: safe types open inline, anything that could run script downloads', async () => {
  const up = async (fileName, mimeType, text) =>
    (await api('POST', '/api/files', { fileName, mimeType, dataBase64: Buffer.from(text).toString('base64'), author: 'partner-a-muse' })).body.entry.file;
  const get = (f, headers = {}) => fetch(`${server.base}${f.url}`, { headers: { Authorization: 'Bearer test-api-key', ...headers } });

  for (const [name, type, inline] of [
    ['photo.jpg', 'image/jpeg', true], ['plan.pdf', 'application/pdf', true], ['notes.txt', 'text/plain', true],
    ['voice.m4a', 'audio/mp4', true], ['clip.mp4', 'video/mp4', true],
    ['page.html', 'text/html', false], ['drawing.svg', 'image/svg+xml', false], ['run.js', 'application/javascript', false],
    ['sheet.xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', false],
  ]) {
    const f = await up(name, type, '<script>alert(1)</script>');
    const res = await get(f);
    assert.equal(res.status, 200, name);
    assert.equal(res.headers.get('x-content-type-options'), 'nosniff', name);
    assert.equal(res.headers.get('content-type').split(';')[0], inline ? type : 'application/octet-stream', name);
    assert.ok(res.headers.get('content-disposition').startsWith(inline ? 'inline;' : 'attachment;'), name);
    if (type !== 'application/pdf') assert.match(res.headers.get('content-security-policy') || '', /sandbox/, name);
    assert.equal(await res.text(), '<script>alert(1)</script>', `${name} bytes are unchanged`);
  }
});

test('files: unicode names survive, byte ranges work for audio and video', async () => {
  const body = 'abcdefghij';
  const f = (await api('POST', '/api/files', { fileName: '서울 "trip".mp4', mimeType: 'video/mp4', dataBase64: Buffer.from(body).toString('base64'), author: 'partner-b-muse' })).body.entry.file;
  const get = (range) => fetch(`${server.base}${f.url}`, { headers: { Authorization: 'Bearer test-api-key', ...(range ? { Range: range } : {}) } });
  let res = await get();
  assert.match(res.headers.get('content-disposition'), /filename\*=UTF-8''%EC%84%9C%EC%9A%B8%20%22trip%22\.mp4/);
  assert.equal(res.headers.get('accept-ranges'), 'bytes');
  res = await get('bytes=2-5');
  assert.equal(res.status, 206);
  assert.equal(res.headers.get('content-range'), 'bytes 2-5/10');
  assert.equal(await res.text(), 'cdef');
  res = await get('bytes=7-');
  assert.equal(await res.text(), 'hij');
  res = await get('bytes=-3');
  assert.equal(await res.text(), 'hij');
  res = await get('bytes=50-60');
  assert.equal(res.status, 416);
});

test('files: odd names and types are refused', async () => {
  const send = (fileName, mimeType) => api('POST', '/api/files', { fileName, mimeType, dataBase64: 'aGk=', author: 'partner-a-muse' });
  assert.equal((await send('a\nb.txt', 'text/plain')).status, 400);
  assert.equal((await send('x'.repeat(256), 'text/plain')).status, 400);
  assert.equal((await send('a.txt', 'text/plain; charset=utf-8\r\nX-Evil: 1')).status, 400);
  assert.equal((await send('a.txt', 'nonsense')).status, 400);
});

test('files: the hub stores up to 15 MB and says so clearly', async () => {
  const big = Buffer.alloc(15 * 1024 * 1024 + 1);
  let r = await api('POST', '/api/files', { fileName: 'big.mp4', mimeType: 'video/mp4', dataBase64: big.toString('base64'), author: 'partner-a-muse' });
  assert.equal(r.status, 413);
  assert.match(r.body.error, /15 MB/);
  const form = new FormData();
  form.append('file', new Blob([big], { type: 'video/mp4' }), 'big.mp4');
  form.append('author', 'partner-a-muse');
  r = await api('POST', '/api/files', form);
  assert.equal(r.status, 413);
  assert.match(r.body.error, /15 MB/);
  const ok = Buffer.alloc(15 * 1024 * 1024);
  r = await api('POST', '/api/files', { fileName: 'ok.mp4', mimeType: 'video/mp4', dataBase64: ok.toString('base64'), author: 'partner-a-muse' });
  assert.equal(r.status, 201);
});

test('files: CSV, Markdown and JSON open as plain text and are always revalidated', async () => {
  for (const [name, type] of [['t.csv', 'text/csv'], ['t.md', 'text/markdown'], ['t.json', 'application/json']]) {
    const f = (await api('POST', '/api/files', { fileName: name, mimeType: type, dataBase64: Buffer.from('<b>x</b>').toString('base64'), author: 'partner-a-muse' })).body.entry.file;
    const res = await fetch(`${server.base}${f.url}`, { headers: { Authorization: 'Bearer test-api-key' } });
    assert.equal(res.headers.get('content-type'), 'text/plain; charset=utf-8', name);
    assert.ok(res.headers.get('content-disposition').startsWith('inline;'), name);
    assert.equal(res.headers.get('cache-control'), 'private, no-cache');
    assert.ok(res.headers.get('etag'));
  }
});

test('PATCH /api/events/:id edits an event; empty strings clear optional fields', async () => {
  const { id } = (await api('POST', '/api/events', { title: 'KTX 103', date: '2026-12-25', time: '09:28', location: 'Seoul Station', author: 'gabriel-muse' })).body.event;
  let r = await api('PATCH', `/api/events/${id}`, { title: '🚄 KTX 103 — Seoul to Busan', location: '', author: 'gabriel-muse' });
  assert.equal(r.status, 200);
  assert.equal(r.body.event.title, '🚄 KTX 103 — Seoul to Busan');
  assert.equal(r.body.event.time, '09:28');
  assert.equal(r.body.event.location ?? null, null);
  assert.equal((await api('PATCH', '/api/events/99999', { title: 'x', author: 'gabriel-muse' })).status, 404);
  assert.equal((await api('PATCH', `/api/events/${id}`, { title: '', author: 'gabriel-muse' })).status, 400);
  assert.equal((await api('PATCH', `/api/events/${id}`, {}, { key: null })).status, 401);
});
