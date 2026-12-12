// Agent docs: /openapi.json and /llms.txt must be public, data-free, point at
// the right server, and stay in sync with the routes that actually exist.
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { startServer, restClient, KEY } = require('./helpers');

let server;
let api;
before(async () => { server = await startServer(); api = restClient(server.base); });
after(async () => { await server.stop(); });

async function spec() {
  const r = await fetch(`${server.base}/openapi.json`);
  assert.equal(r.status, 200);
  return r.json();
}

test('openapi.json is public and points at this server', async () => {
  const s = await spec();
  assert.equal(s.openapi, '3.1.0');
  assert.deepEqual(s.servers, [{ url: server.base }]);
  assert.deepEqual(s.components.securitySchemes.bearerAuth, { type: 'http', scheme: 'bearer', description: "The hub API key, or an agent's own key (eh2_...)" });
});

test('openapi.json uses https behind a proxy (Render)', async () => {
  // fetch() can't override Host, so use a raw request like Render's proxy would send.
  const body = await new Promise((resolve, reject) => {
    const req = http.get(`${server.base}/openapi.json`, { headers: { 'X-Forwarded-Proto': 'https', Host: 'hub.example.com' } }, (res) => {
      let data = '';
      res.on('data', (c) => { data += c; });
      res.on('end', () => resolve(JSON.parse(data)));
    });
    req.on('error', reject);
  });
  assert.deepEqual(body.servers, [{ url: 'https://hub.example.com' }]);
});

test('every operation has a unique operationId and short summary (ChatGPT Actions limits)', async () => {
  const s = await spec();
  const ops = Object.values(s.paths).flatMap((p) => Object.values(p));
  const ids = ops.map((o) => o.operationId);
  assert.equal(new Set(ids).size, ids.length);
  assert.ok(ops.length <= 30, 'ChatGPT Actions allow at most 30 operations');
  for (const o of ops) {
    assert.match(o.operationId, /^[a-zA-Z][a-zA-Z0-9]*$/);
    assert.ok(o.summary && o.summary.length <= 300, `${o.operationId} summary must be 1–300 chars`);
  }
});

test('every $ref resolves', async () => {
  const s = await spec();
  const refs = JSON.stringify(s).match(/"#\/components\/schemas\/[A-Za-z]+"/g) || [];
  for (const ref of new Set(refs)) {
    const name = ref.slice(1, -1).split('/').pop();
    assert.ok(s.components.schemas[name], `missing schema ${name}`);
  }
});

test('every documented operation exists on the server', async () => {
  const s = await spec();
  for (const [path, item] of Object.entries(s.paths)) {
    for (const method of Object.keys(item)) {
      const url = path.replace('{id}', '999999');
      const r = await fetch(server.base + url, {
        method: method.toUpperCase(),
        headers: { Authorization: `Bearer ${KEY}`, 'Content-Type': 'application/json' },
        body: method === 'get' ? undefined : '{}',
      });
      const body = await r.text();
      // Express answers unknown routes with an HTML "Cannot METHOD /path" page.
      assert.doesNotMatch(body, /Cannot (GET|POST|PATCH|DELETE)/, `${method.toUpperCase()} ${path} is documented but not routed`);
    }
  }
});

test('the documented addEntry type enum matches what the server accepts', async () => {
  const s = await spec();
  const types = s.paths['/api/entries'].post.requestBody.content['application/json'].schema.properties.type.enum;
  for (const type of types) {
    const body = { type, title: `t-${type}`, author: 'partner-a-chatgpt', url: 'https://x.test', amount: 1, currency: 'SGD', paidBy: 'partner-a' };
    const r = await api('POST', '/api/entries', body);
    assert.equal(r.status, 201, `${type}: ${r.text}`);
  }
});

test('llms.txt is public plain text that names this server and every endpoint', async () => {
  const r = await fetch(`${server.base}/llms.txt`);
  assert.equal(r.status, 200);
  assert.match(r.headers.get('content-type'), /^text\/plain/);
  const text = await r.text();
  assert.match(text, /^# eh-two-eh\n\n> /);
  assert.ok(text.includes(`REST base URL: ${server.base}`));
  assert.ok(text.includes(`${server.base}/mcp`));
  assert.ok(text.includes(`${server.base}/openapi.json`));
  const s = await spec();
  for (const path of Object.keys(s.paths)) {
    assert.ok(text.includes(path), `llms.txt does not mention ${path}`);
  }
});

test('docs never leak the API key or data', async () => {
  await api('POST', '/api/entries', { type: 'note', title: 'secret-note-title', author: 'partner-a-muse' });
  for (const p of ['/openapi.json', '/llms.txt']) {
    const text = await (await fetch(server.base + p)).text();
    assert.ok(!text.includes(KEY), `${p} contains the API key`);
    assert.ok(!text.includes('secret-note-title'), `${p} contains hub data`);
  }
});
