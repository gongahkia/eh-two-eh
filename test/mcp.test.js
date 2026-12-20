// MCP endpoint: protocol handshake, every tool, batching, errors and auth.
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { startServer, mcpClient, restClient, KEY } = require('./helpers');

let server;
let mcp;
let api;
before(async () => { server = await startServer(); mcp = mcpClient(server.base); api = restClient(server.base); });
after(async () => { await server.stop(); });

const EXPECTED_TOOLS = [
  'get_overview', 'get_dashboard', 'get_calendar', 'get_activity',
  'add_entry', 'update_entry', 'delete_entry', 'pin_entry', 'reorder_entries', 'add_event', 'update_event', 'delete_event',
  'upload_file', 'get_changes', 'mark_changes_seen', 'get_trash', 'decide_monthly_cleanup', 'get_storage', 'restore_entry', 'restore_event',
  'whoami', 'list_agents', 'register_agent', 'update_agent', 'remove_agent', 'get_file', 'batch',
];

test('initialize negotiates the protocol version and sends instructions', async () => {
  for (const v of ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05']) {
    const r = await mcp.rpc('initialize', { protocolVersion: v, capabilities: {}, clientInfo: { name: 't', version: '1' } });
    assert.equal(r.status, 200);
    assert.equal(r.body.result.protocolVersion, v);
  }
  const r = await mcp.rpc('initialize', { protocolVersion: '1999-01-01', capabilities: {}, clientInfo: { name: 't', version: '1' } });
  const { result } = r.body;
  assert.equal(result.protocolVersion, '2025-11-25');
  assert.deepEqual(result.capabilities, { tools: { listChanged: false } });
  assert.equal(result.serverInfo.name, 'eh-two-eh');
  assert.match(result.instructions, /get_overview/);
  assert.match(result.instructions, /author/);
});

test('notifications get 202 with no body', async () => {
  const r = await mcp.post({ jsonrpc: '2.0', method: 'notifications/initialized' });
  assert.equal(r.status, 202);
});

test('ping, and empty resources/prompts lists', async () => {
  assert.deepEqual((await mcp.rpc('ping')).body.result, {});
  assert.deepEqual((await mcp.rpc('resources/list')).body.result, { resources: [] });
  assert.deepEqual((await mcp.rpc('prompts/list')).body.result, { prompts: [] });
});

test('tools/list exposes every tool with a schema and annotations', async () => {
  const { tools } = (await mcp.rpc('tools/list')).body.result;
  assert.deepEqual(tools.map((t) => t.name), EXPECTED_TOOLS);
  for (const t of tools) {
    assert.equal(t.inputSchema.type, 'object', t.name);
    assert.ok(t.description.length > 10, t.name);
    assert.equal(typeof t.annotations.readOnlyHint, 'boolean', t.name);
  }
  const ro = tools.filter((t) => t.annotations.readOnlyHint).map((t) => t.name);
  assert.deepEqual(ro, ['get_overview', 'get_dashboard', 'get_calendar', 'get_activity', 'get_changes', 'get_trash', 'get_storage', 'whoami', 'list_agents', 'get_file']);
});

test('add, update and delete entries through tools; REST sees the same data', async () => {
  let r = await mcp.tool('add_entry', { type: 'list', title: 'MCP list', items: ['one', 'two'], author: 'partner-a-claude' });
  assert.equal(r.isError, false);
  const { id } = r.data.entry;

  r = await mcp.tool('update_entry', { id, itemIndex: 0, itemDone: true, author: 'partner-b-chatgpt' });
  assert.deepEqual(r.data.entry.items, [{ text: 'one', done: true }, { text: 'two', done: false }]);

  const rest = (await api('GET', '/api/dashboard')).body.entries.find((e) => e.id === id);
  assert.deepEqual(rest.items, r.data.entry.items);

  r = await mcp.tool('delete_entry', { id, author: 'partner-a-claude' });
  assert.deepEqual(r.data, { ok: true });
  r = await mcp.tool('delete_entry', { id, author: 'partner-a-claude' });
  assert.equal(r.isError, true);
  assert.equal(r.data, 'entry not found');
});

test('validation errors come back as readable tool errors, not protocol errors', async () => {
  const r = await mcp.tool('add_entry', { type: 'expense', title: 'x', author: 'partner-a-claude' });
  assert.equal(r.isError, true);
  assert.match(r.data, /amount/);
  assert.equal(r.rpc.body.error, undefined);
});

test('calendar tools', async () => {
  const add = await mcp.tool('add_event', { title: 'Dinner', date: '2026-12-24', time: '19:00', author: 'partner-b-duet' });
  assert.equal(add.data.event.title, 'Dinner');
  const cal = await mcp.tool('get_calendar');
  assert.ok(cal.data.events.some((e) => e.id === add.data.event.id));
  assert.deepEqual((await mcp.tool('delete_event', { id: add.data.event.id, author: 'partner-b-duet' })).data, { ok: true });
  const bad = await mcp.tool('add_event', { title: 'x', date: 'tomorrow', author: 'partner-b-duet' });
  assert.equal(bad.isError, true);
});

test('upload_file and get_file return images, text and binaries appropriately', async () => {
  const png = Buffer.from([0x89, 0x50, 0x4e, 0x47, 1, 2, 3]);
  const img = await mcp.tool('upload_file', { fileName: 'a.png', mimeType: 'image/png', dataBase64: png.toString('base64'), author: 'partner-a-claude' });
  const txt = await mcp.tool('upload_file', { fileName: 'a.txt', mimeType: 'text/plain', dataBase64: Buffer.from('hello there').toString('base64'), author: 'partner-a-claude' });
  const bin = await mcp.tool('upload_file', { fileName: 'a.zip', mimeType: 'application/zip', dataBase64: Buffer.from([1, 2, 3]).toString('base64'), author: 'partner-a-claude' });

  let r = await mcp.tool('get_file', { id: img.data.entry.file.id });
  assert.equal(r.content[1].type, 'image');
  assert.equal(r.content[1].mimeType, 'image/png');
  assert.deepEqual(Buffer.from(r.content[1].data, 'base64'), png);

  r = await mcp.tool('get_file', { id: txt.data.entry.file.id });
  assert.deepEqual(r.content[1], { type: 'text', text: 'hello there' });

  r = await mcp.tool('get_file', { id: bin.data.entry.file.id });
  assert.equal(r.content[1].type, 'resource');
  assert.equal(r.content[1].resource.mimeType, 'application/zip');

  r = await mcp.tool('upload_file', { fileName: 'empty', mimeType: 'text/plain', dataBase64: '', author: 'partner-a-claude' });
  assert.equal(r.isError, true);
});

test('batch runs operations in order and isolates failures', async () => {
  const r = await mcp.tool('batch', {
    operations: [
      { tool: 'add_entry', args: { type: 'note', title: 'B1', author: 'partner-a-claude' } },
      { tool: 'add_entry', args: { type: 'expense', title: 'broken', author: 'partner-a-claude' } },
      { tool: 'add_event', args: { title: 'B2', date: '2026-12-30', author: 'partner-a-claude' } },
      { tool: 'get_file', args: { id: 1 } },
      { tool: 'batch', args: { operations: [] } },
      { tool: 'no_such_tool', args: {} },
      { tool: 'get_activity', args: { limit: 2 } },
    ],
  });
  assert.equal(r.isError, false);
  const res = r.data.results;
  assert.deepEqual(res.map((x) => x.ok), [true, false, true, false, false, false, true]);
  assert.match(res[1].error, /amount/);
  assert.equal(res[0].result.entry.title, 'B1');
  assert.equal(res[6].result.activity[0].description, 'added "B2" to the calendar on 2026-12-30');
  assert.equal(res[6].result.activity[1].description, 'added a note: "B1"');
});

test('batch limits', async () => {
  assert.equal((await mcp.tool('batch', { operations: [] })).isError, true);
  const tooMany = Array.from({ length: 51 }, () => ({ tool: 'get_calendar', args: {} }));
  const r = await mcp.tool('batch', { operations: tooMany });
  assert.equal(r.isError, true);
  assert.match(r.data, /at most 50/);
});

test('get_overview matches the REST overview', async () => {
  const viaMcp = (await mcp.tool('get_overview', { activityLimit: 5 })).data;
  const viaRest = (await api('GET', '/api/overview?activityLimit=5')).body;
  assert.deepEqual(viaMcp, viaRest);
});

test('JSON-RPC batches and protocol errors', async () => {
  let r = await mcp.post([{ jsonrpc: '2.0', id: 'a', method: 'ping' }, { jsonrpc: '2.0', method: 'notifications/initialized' }, { jsonrpc: '2.0', id: 'b', method: 'nope' }]);
  assert.equal(r.status, 200);
  assert.deepEqual(r.body.map((m) => m.id), ['a', 'b']);
  assert.equal(r.body[1].error.code, -32601);

  r = await mcp.post([{ jsonrpc: '2.0', method: 'notifications/initialized' }]);
  assert.equal(r.status, 202);

  r = await mcp.post([]);
  assert.equal(r.body.error.code, -32600);

  r = await mcp.post({ id: 1, method: 'ping' });
  assert.equal(r.body.error.code, -32600);

  r = await mcp.rpc('tools/call', { name: 'nope' });
  assert.equal(r.body.error.code, -32602);

  r = await mcp.post('{not json');
  assert.equal(r.status, 400);
  assert.equal(r.body.error.code, -32700);
});

test('auth: Bearer header or secret URL; wrong or missing key is 401', async () => {
  const header = mcpClient(server.base, { url: '/mcp', headers: { Authorization: `Bearer ${KEY}` } });
  assert.equal((await header.rpc('ping')).status, 200);
  assert.equal((await mcpClient(server.base, { url: '/mcp' }).rpc('ping')).status, 401);
  assert.equal((await mcpClient(server.base, { url: '/mcp/wrong' }).rpc('ping')).status, 401);
  assert.equal((await mcpClient(server.base, { url: '/mcp', headers: { Authorization: 'Bearer wrong' } }).rpc('ping')).status, 401);
});

test('GET and DELETE are 405 (stateless server), OPTIONS allows CORS', async () => {
  const g = await fetch(`${server.base}/mcp/${KEY}`);
  assert.equal(g.status, 405);
  assert.equal(g.headers.get('allow'), 'POST');
  assert.equal((await fetch(`${server.base}/mcp/${KEY}`, { method: 'DELETE' })).status, 405);
  const o = await fetch(`${server.base}/mcp`, { method: 'OPTIONS' });
  assert.equal(o.status, 204);
  assert.equal(o.headers.get('access-control-allow-origin'), '*');
  assert.match(o.headers.get('access-control-allow-headers'), /Authorization/);
});

test('works with the official MCP SDK client, if installed', async (t) => {
  let sdk;
  try {
    sdk = {
      Client: require('@modelcontextprotocol/sdk/client/index.js').Client,
      Transport: require('@modelcontextprotocol/sdk/client/streamableHttp.js').StreamableHTTPClientTransport,
    };
  } catch {
    t.skip('@modelcontextprotocol/sdk not installed (optional dev check)');
    return;
  }
  const client = new sdk.Client({ name: 'test', version: '1' });
  await client.connect(new sdk.Transport(new URL(`${server.base}/mcp/${KEY}`)));
  const { tools } = await client.listTools();
  assert.equal(tools.length, EXPECTED_TOOLS.length);
  const r = await client.callTool({ name: 'add_entry', arguments: { type: 'note', title: 'via SDK', author: 'partner-a-claude' } });
  assert.equal(JSON.parse(r.content[0].text).entry.title, 'via SDK');
  await client.close();
});

test('update_event changes only what is sent and logs who did it', async () => {
  let r = await mcp.tool('add_event', { title: 'Busan trip', date: '2026-12-25', endDate: '2026-12-27', note: 'KTX both ways', author: 'gabriel-muse' });
  const { id } = r.data.event;
  r = await mcp.tool('update_event', { id, title: '🌊 Busan trip', author: 'gabriel-muse' });
  assert.equal(r.isError, false);
  assert.equal(r.data.event.title, '🌊 Busan trip');
  assert.equal(r.data.event.endDate, '2026-12-27');
  assert.equal(r.data.event.note, 'KTX both ways');
  r = await mcp.tool('update_event', { id, endDate: null, author: 'gabriel-muse' });
  assert.equal(r.data.event.endDate ?? null, null);
  const { activity } = (await api('GET', '/api/activity')).body;
  assert.ok(activity.some((a) => a.actor === 'gabriel-muse' && a.description === 'updated "🌊 Busan trip" on the calendar (2026-12-25)'));
  r = await mcp.tool('update_event', { id: 99999, title: 'x', author: 'gabriel-muse' });
  assert.equal(r.isError, true);
  assert.equal(r.data, 'event not found');
  r = await mcp.tool('update_event', { id, author: 'gabriel-muse' });
  assert.equal(r.isError, true);
  r = await mcp.tool('update_event', { id, date: '25 Dec', author: 'gabriel-muse' });
  assert.equal(r.isError, true);
});

test('batch can add an emoji to every event in one call', async () => {
  const ids = [];
  for (const title of ['Fly to Seoul', 'Christmas dinner']) ids.push((await mcp.tool('add_event', { title, date: '2026-12-20', author: 'gabriel-muse' })).data.event.id);
  const r = await mcp.tool('batch', { operations: ids.map((id, i) => ({ tool: 'update_event', args: { id, title: ['✈️ Fly to Seoul', '🎄 Christmas dinner'][i], author: 'gabriel-muse' } })) });
  assert.equal(r.isError, false);
  const titles = (await api('GET', '/api/calendar')).body.events.filter((e) => ids.includes(e.id)).map((e) => e.title).sort();
  assert.deepEqual(titles, ['✈️ Fly to Seoul', '🎄 Christmas dinner']);
});
