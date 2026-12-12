// Many agents on one hub: per-agent keys, the changes feed (the hub keeps
// each agent's place), retry-safe writes, edit conflicts, the trash and
// handing work over. The hub key (KEY) keeps working as before throughout.
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { startServer, restClient, mcpClient, PASSWORD } = require('./helpers');

let server, api;
before(async () => { server = await startServer(); api = restClient(server.base); });
after(async () => { await server.stop(); });

const register = async (body) => {
  const r = await api('POST', '/api/agents', body);
  assert.equal(r.status, 201, JSON.stringify(r.body));
  return r.body;
};

async function login() {
  const r = await fetch(`${server.base}/login`, {
    method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ password: PASSWORD }), redirect: 'manual',
  });
  return (r.headers.get('set-cookie') || '').split(';')[0];
}

test('the hub key registers an agent and its key writes as that agent, whatever it claims', async () => {
  const { agent, apiKey } = await register({ id: 'partner-b-claude' });
  assert.deepEqual([agent.id, agent.person, agent.kind, agent.canWrite], ['partner-b-claude', 'partner-b', 'claude', true]);
  assert.match(apiKey, /^eh2_/);
  const r = await api('POST', '/api/entries', { type: 'note', title: 'From Claude', author: 'partner-a-muse' }, { key: apiKey });
  assert.equal(r.status, 201);
  assert.equal(r.body.entry.author, 'partner-b-claude');
  // No author needed at all with an agent key.
  const r2 = await api('POST', '/api/events', { title: '🍜 Dinner', date: '2026-12-30' }, { key: apiKey });
  assert.equal(r2.body.event.author, 'partner-b-claude');
  // The hub key still signs as whoever it says (the Muse setup today).
  const r3 = await api('POST', '/api/entries', { type: 'note', title: 'From Muse', author: 'partner-a-muse' });
  assert.equal(r3.body.entry.author, 'partner-a-muse');
});

test('read-only keys read but cannot write; removed keys stop working; only the hub key manages agents', async () => {
  const { apiKey } = await register({ id: 'partner-a-chatgpt', canWrite: false });
  assert.equal((await api('GET', '/api/overview', undefined, { key: apiKey })).status, 200);
  assert.equal((await api('POST', '/api/entries', { type: 'note', title: 'x' }, { key: apiKey })).status, 403);
  const mcp = mcpClient(server.base, { url: '/mcp', headers: { Authorization: `Bearer ${apiKey}` } });
  const t = await mcp.tool('add_entry', { type: 'note', title: 'x' });
  assert.equal(t.isError, true);
  assert.match(t.data, /read-only/);
  assert.equal((await api('POST', '/api/agents', { id: 'sneaky-bot' }, { key: apiKey })).status, 403);
  assert.equal((await api('DELETE', '/api/agents/partner-a-chatgpt')).status, 200);
  assert.equal((await api('GET', '/api/overview', undefined, { key: apiKey })).status, 401);
});

test('agent keys are stored hashed, shown once, and can be rotated', async () => {
  const { apiKey } = await register({ id: 'partner-b-dots' });
  const list = (await api('GET', '/api/agents')).body.agents;
  assert.ok(list.some((a) => a.id === 'partner-b-dots'));
  assert.ok(!JSON.stringify(list).includes(apiKey));
  const rot = await api('PATCH', '/api/agents/partner-b-dots', { rotateKey: true });
  assert.match(rot.body.apiKey, /^eh2_/);
  assert.equal((await api('GET', '/api/me', undefined, { key: apiKey })).status, 401);
  const me = await api('GET', '/api/me', undefined, { key: rot.body.apiKey });
  assert.equal(me.body.you.id, 'partner-b-dots');
  assert.equal((await api('POST', '/api/agents', { id: 'partner-b-dots' })).status, 409);
});

test('changes feed: the hub keeps each agent\'s place until it confirms it has told its user', async () => {
  const { apiKey } = await register({ id: 'partner-a-duet' });
  const me = (method, path, body) => api(method, path, body, { key: apiKey });
  let r = await me('GET', '/api/changes');
  assert.deepEqual(r.body.changes, [], 'a new agent starts with nothing new');
  await api('POST', '/api/entries', { type: 'note', title: 'News from Muse', author: 'partner-a-muse' });
  await me('POST', '/api/entries', { type: 'note', title: 'Mine' });
  await api('POST', '/api/events', { title: '🎆 New Year', date: '2026-12-31', author: 'partner-b-muse' });
  r = await me('GET', '/api/changes');
  assert.deepEqual(r.body.changes.map((c) => c.actor), ['partner-a-muse', 'partner-b-muse'], 'only other people\'s changes');
  assert.match(r.body.next, /mark_changes_seen/);
  // Reading again without confirming: the same changes, nothing lost.
  const again = await me('GET', '/api/changes');
  assert.deepEqual(again.body.changes.map((c) => c.id), r.body.changes.map((c) => c.id));
  assert.equal(again.body.cursor, r.body.cursor);
  // includeMine shows the agent's own too, marked.
  const all = await me('GET', '/api/changes?includeMine=true');
  assert.ok(all.body.changes.find((c) => c.description.includes('"Mine"')).mine);
  // Confirm: next time, nothing.
  assert.deepEqual((await me('POST', '/api/changes/seen', { cursor: r.body.cursor })).body.ok, true);
  assert.deepEqual((await me('GET', '/api/changes')).body.changes, []);
  // Only new things by others come up after that; the agent's own writes never do.
  await me('POST', '/api/entries', { type: 'note', title: 'Mine again' });
  assert.deepEqual((await me('GET', '/api/changes')).body.changes, []);
  await api('POST', '/api/entries', { type: 'task', title: 'Book dinner', author: 'partner-b-muse' });
  r = await me('GET', '/api/changes');
  assert.ok(r.body.changes.some((c) => c.description.includes('Book dinner')));
  // The bookmark never moves backwards or past the newest change.
  await me('POST', '/api/changes/seen', { cursor: 1 });
  assert.ok((await me('GET', '/api/changes')).body.changes.length >= 1);
  assert.ok((await me('POST', '/api/changes/seen', { cursor: 10 ** 9 })).body.seenUpTo < 10 ** 9);
  // Bad cursor; hub key has no bookmark; a signed-in browser has none either.
  assert.equal((await me('POST', '/api/changes/seen', {})).status, 400);
  assert.equal((await api('POST', '/api/changes/seen', { cursor: 1 })).status, 403);
  const cookie = await login();
  assert.equal((await fetch(`${server.base}/api/changes/seen`, { method: 'POST', headers: { Cookie: cookie, 'Content-Type': 'application/json' }, body: '{"cursor":1}' })).status, 403);
  // Each agent has its own place.
  const other = (await register({ id: 'partner-b-dots2' })).apiKey;
  await api('POST', '/api/entries', { type: 'note', title: 'For both', author: 'partner-a-muse' });
  assert.deepEqual((await api('GET', '/api/changes', undefined, { key: other })).body.changes.map((c) => c.description), ['added a note: "For both"']);
  // The hub key passes since explicitly, as before.
  const ov = await api('GET', '/api/overview');
  await api('POST', '/api/events', { title: 'Later', date: '2027-02-01', author: 'partner-a-muse' });
  r = await api('GET', `/api/changes?since=${ov.body.cursor}`);
  assert.deepEqual(r.body.changes.map((c) => c.target.split(':')[0]), ['event']);
  assert.equal(r.body.more, false);
});

test('MCP: get_changes then mark_changes_seen, even with a read-only key', async () => {
  const { apiKey } = await register({ id: 'partner-b-reader', canWrite: false });
  const mcp = mcpClient(server.base, { url: `/mcp/${apiKey}` });
  await api('POST', '/api/entries', { type: 'note', title: 'Hello reader', author: 'partner-a-muse' });
  const got = await mcp.tool('get_changes');
  assert.deepEqual(got.data.changes.map((c) => c.description), ['added a note: "Hello reader"']);
  assert.equal((await mcp.tool('mark_changes_seen', { cursor: got.data.cursor })).isError, false);
  assert.deepEqual((await mcp.tool('get_changes')).data.changes, []);
});

test('retry-safe writes: the same idempotency key saves once and replays the first result', async () => {
  const body = { type: 'note', title: 'Only once', author: 'partner-a-muse' };
  const a = await api('POST', '/api/entries', body, { headers: { 'Idempotency-Key': 'abc-123' } });
  const b = await api('POST', '/api/entries', body, { headers: { 'Idempotency-Key': 'abc-123' } });
  assert.equal(a.status, 201);
  assert.equal(b.status, 200);
  assert.equal(b.headers.get('idempotent-replayed'), 'true');
  assert.equal(b.body.entry.id, a.body.entry.id);
  const all = (await api('GET', '/api/dashboard')).body.entries.filter((e) => e.title === 'Only once');
  assert.equal(all.length, 1);
  // Through MCP, with the key in the arguments.
  const mcp = mcpClient(server.base);
  const m1 = await mcp.tool('add_event', { title: 'Once', date: '2027-03-01', author: 'partner-a-muse', idempotencyKey: 'ev-1' });
  const m2 = await mcp.tool('add_event', { title: 'Once', date: '2027-03-01', author: 'partner-a-muse', idempotencyKey: 'ev-1' });
  assert.equal(m1.data.event.id, m2.data.event.id);
});

test('edit conflicts: an edit with a stale version is refused with the current item', async () => {
  const { entry } = (await api('POST', '/api/entries', { type: 'task', title: 'Book KTX', author: 'partner-a-muse' })).body;
  assert.equal(entry.version, 1);
  let r = await api('PATCH', `/api/entries/${entry.id}`, { title: 'Book KTX seats', ifVersion: 1, author: 'partner-b-muse' });
  assert.equal(r.status, 200);
  assert.equal(r.body.entry.version, 2);
  r = await api('PATCH', `/api/entries/${entry.id}`, { done: true, ifVersion: 1, author: 'partner-a-muse' });
  assert.equal(r.status, 409);
  assert.equal(r.body.current.title, 'Book KTX seats');
  assert.equal(r.body.current.done, false);
  r = await api('PATCH', `/api/entries/${entry.id}`, { done: true, author: 'partner-a-muse' }, { headers: { 'If-Match': '"2"' } });
  assert.equal(r.status, 200);
  // Without a version, edits work as before.
  r = await api('PATCH', `/api/entries/${entry.id}`, { done: false, author: 'partner-a-muse' });
  assert.equal(r.status, 200);
  // Events too.
  const { event } = (await api('POST', '/api/events', { title: 'Trip', date: '2027-04-01', author: 'partner-a-muse' })).body;
  await api('PATCH', `/api/events/${event.id}`, { title: '🧳 Trip', author: 'partner-b-muse', ifVersion: 1 });
  r = await api('PATCH', `/api/events/${event.id}`, { time: '09:00', author: 'partner-a-muse', ifVersion: 1 });
  assert.equal(r.status, 409);
  assert.equal(r.body.current.title, '🧳 Trip');
  const changes = (await api('GET', '/api/activity')).body.activity.filter((a) => a.target === `event:${event.id}` && a.action === 'updated');
  assert.equal(changes.length, 1, 'a refused edit is not logged');
});

test('deletes go to the trash and can be restored', async () => {
  const { entry } = (await api('POST', '/api/entries', { type: 'note', title: 'Oops', author: 'partner-a-muse' })).body;
  const { event } = (await api('POST', '/api/events', { title: 'Oops event', date: '2027-05-01', author: 'partner-a-muse' })).body;
  assert.deepEqual((await api('DELETE', `/api/entries/${entry.id}?author=partner-a-muse`)).body, { ok: true });
  assert.deepEqual((await api('DELETE', `/api/events/${event.id}?author=partner-a-muse`)).body, { ok: true });
  assert.ok(!(await api('GET', '/api/dashboard')).body.entries.some((e) => e.id === entry.id));
  assert.ok(!(await api('GET', '/api/calendar')).body.events.some((e) => e.id === event.id));
  assert.equal((await api('PATCH', `/api/entries/${entry.id}`, { title: 'x', author: 'partner-a-muse' })).status, 404);
  const trash = (await api('GET', '/api/trash')).body;
  assert.equal(trash.keptForDays, 30);
  assert.ok(trash.entries.some((e) => e.id === entry.id && e.deletedAt));
  assert.ok(trash.events.some((e) => e.id === event.id));
  let r = await api('POST', `/api/entries/${entry.id}/restore`, { author: 'partner-b-muse' });
  assert.equal(r.status, 200);
  assert.equal(r.body.entry.title, 'Oops');
  r = await api('POST', `/api/events/${event.id}/restore`, { author: 'partner-b-muse' });
  assert.equal(r.body.event.title, 'Oops event');
  assert.equal((await api('POST', `/api/entries/${entry.id}/restore`, { author: 'partner-b-muse' })).status, 404);
  const log = (await api('GET', '/api/activity')).body.activity.map((a) => `${a.actor} ${a.action} ${a.target}`);
  assert.ok(log.includes(`partner-b-muse restored entry:${entry.id}`));
  // Through MCP.
  const mcp = mcpClient(server.base);
  await mcp.tool('delete_entry', { id: entry.id, author: 'partner-a-muse' });
  assert.ok((await mcp.tool('get_trash')).data.entries.some((e) => e.id === entry.id));
  assert.equal((await mcp.tool('restore_entry', { id: entry.id, author: 'partner-a-muse' })).isError, false);
});

test('hand work to someone: assignedTo shows up in their overview until it is done', async () => {
  const { apiKey } = await register({ id: 'lexuan-muse', person: 'lexuan' });
  const { entry } = (await api('POST', '/api/entries', { type: 'task', title: 'Pick a hotel in Busan', assignedTo: 'lexuan', author: 'gabriel-muse' })).body;
  assert.equal(entry.assignedTo, 'lexuan');
  let ov = (await api('GET', '/api/overview', undefined, { key: apiKey })).body;
  assert.equal(ov.you.id, 'lexuan-muse');
  assert.deepEqual(ov.forYou.entries.map((e) => e.id), [entry.id]);
  await api('PATCH', `/api/entries/${entry.id}`, { done: true }, { key: apiKey });
  ov = (await api('GET', '/api/overview', undefined, { key: apiKey })).body;
  assert.deepEqual(ov.forYou.entries, []);
  const log = (await api('GET', '/api/activity')).body.activity.map((a) => a.description);
  assert.ok(log.includes('added a task: "Pick a hotel in Busan" for lexuan'));
  assert.equal((await api('POST', '/api/entries', { type: 'task', title: 'x', assignedTo: 'not valid!', author: 'gabriel-muse' })).status, 400);
});

test('MCP: whoami, list_agents, and agent management is hub-key only', async () => {
  const { apiKey } = await register({ id: 'partner-b-gemini' });
  const asAgent = mcpClient(server.base, { url: `/mcp/${apiKey}` });
  assert.equal((await asAgent.tool('whoami')).data.you.id, 'partner-b-gemini');
  assert.ok((await asAgent.tool('list_agents')).data.agents.some((a) => a.id === 'partner-b-gemini'));
  const denied = await asAgent.tool('register_agent', { id: 'x-y' });
  assert.equal(denied.isError, true);
  const admin = mcpClient(server.base);
  const made = await admin.tool('register_agent', { id: 'partner-a-cursor', canWrite: false, author: 'gabriel-muse' });
  assert.match(made.data.apiKey, /^eh2_/);
  assert.equal((await admin.tool('remove_agent', { id: 'partner-a-cursor', author: 'gabriel-muse' })).isError, false);
  // batch with an agent key: author filled in per operation.
  const b = await asAgent.tool('batch', { operations: [{ tool: 'add_entry', args: { type: 'note', title: 'Batched' } }, { tool: 'register_agent', args: { id: 'z-z' } }] });
  assert.equal(b.data.results[0].result.entry.author, 'partner-b-gemini');
  assert.equal(b.data.results[1].ok, false);
});
