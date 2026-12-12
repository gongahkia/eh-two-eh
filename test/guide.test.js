// The house style: every agent is told which entry type to use, through every
// way in (MCP instructions, the add_entry tool, /llms.txt, OpenAPI), and gets
// a nudge back when it files structured content as a plain note.
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { startServer, mcpClient, restClient } = require('./helpers');
const { RULES, GUIDE_TEXT, GUIDE_SHORT, suggestType } = require('../guide');

let server, mcp, api;
before(async () => { server = await startServer(); mcp = mcpClient(server.base); api = restClient(server.base); });
after(async () => { await server.stop(); });

test('the guide names a type for every kind of content, html first', () => {
  assert.equal(RULES[0][1], 'html');
  assert.equal(RULES[RULES.length - 1][1], 'note');
  for (const type of ['html', 'chart', 'table', 'stat', 'list', 'task', 'expense', 'link', 'svg', 'note']) {
    assert.ok(RULES.some(([, t]) => t.startsWith(type)), `no rule for ${type}`);
  }
  assert.ok(GUIDE_SHORT.length <= 300, 'short guide fits an API description');
});

test('structured notes get a hint; short plain ones do not', () => {
  const structured = [
    '## Singapore\n- Shaw\n- GV',
    '- one\n- two\n- three',
    '1. Book\n2. Pack\n3. Go',
    'line\nline\nline\nline',
    '| a | b |\n|---|---|\n| 1 | 2 |',
    'Go to **Shaw** for IMAX',
    'x'.repeat(401),
  ];
  for (const body of structured) assert.ok(suggestType('note', body), JSON.stringify(body.slice(0, 30)));
  assert.ok(suggestType('task', '- a\n- b\n- c'));
  for (const body of ['Welcome to our hub.', 'Dinner at 7, then a movie.\nSee you there.', '', undefined]) {
    assert.equal(suggestType('note', body), null, JSON.stringify(body));
  }
  assert.equal(suggestType('html', '<h2>x</h2>\n<ul><li>a</li><li>b</li><li>c</li></ul>\n\n\n'), null);
});

test('MCP: instructions and the add_entry tool carry the house style', async () => {
  const init = await mcp.rpc('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 't', version: '1' } });
  assert.ok(init.body.result.instructions.includes(GUIDE_TEXT));
  const { tools } = (await mcp.rpc('tools/list')).body.result;
  const add = tools.find((t) => t.name === 'add_entry');
  assert.ok(add.description.includes(GUIDE_SHORT));
});

test('MCP and REST return the hint with the saved entry', async () => {
  const body = 'Options:\n- Shaw IMAX\n- GV marathon\n- Cathay';
  const viaMcp = await mcp.tool('add_entry', { type: 'note', title: 'Dune', body, author: 'partner-a-muse' });
  assert.equal(viaMcp.isError, false);
  assert.ok(viaMcp.data.entry.id);
  assert.match(viaMcp.data.hint, /html/);

  const viaRest = await api('POST', '/api/entries', { type: 'note', title: 'Dune', body, author: 'partner-a-muse' });
  assert.equal(viaRest.status, 201);
  assert.match(viaRest.body.hint, /html/);

  const plain = await api('POST', '/api/entries', { type: 'note', title: 'Hi', body: 'Welcome.', author: 'partner-a-muse' });
  assert.equal('hint' in plain.body, false);
});

test('/llms.txt and the OpenAPI spec carry the house style', async () => {
  const llms = await (await fetch(`${server.base}/llms.txt`)).text();
  assert.match(llms, /## House style/);
  assert.ok(llms.includes(GUIDE_TEXT));
  const spec = await (await fetch(`${server.base}/openapi.json`)).json();
  assert.equal(spec.paths['/api/entries'].post.description, GUIDE_SHORT);
  assert.ok(spec.info.description.includes(GUIDE_TEXT));
});

test('calendar events are asked to lead with one emoji', async () => {
  assert.match(GUIDE_TEXT, /Calendar event titles start with one emoji/);
  const { tools } = (await mcp.rpc('tools/list')).body.result;
  for (const name of ['add_event', 'update_event']) assert.match(tools.find((t) => t.name === name).description, /emoji/, name);
});
