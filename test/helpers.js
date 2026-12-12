// Test helpers: boot a real server on a free port with a throwaway local
// database, and small clients for REST and MCP.
//
// Safety: Turso variables are forced empty, so tests can never reach a real
// database, even if they are set in your shell.
'use strict';

const { spawn } = require('node:child_process');
const fs = require('node:fs');
const net = require('node:net');
const os = require('node:os');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const KEY = 'test-api-key';
const PASSWORD = 'test-site-password';

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.unref();
    srv.on('error', reject);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => resolve(port));
    });
  });
}

// Starts server.js and resolves once /api/health answers.
// env overrides are merged on top of the test defaults.
async function startServer(env = {}) {
  const port = await freePort();
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'eh-two-eh-test-'));
  const childEnv = {
    ...process.env,
    PORT: String(port),
    DATA_DIR: dataDir,
    EH_TWO_EH_API_KEY: KEY,
    A_TWO_API_KEY: '',
    SITE_PASSWORD: PASSWORD,
    ...env,
    TURSO_DATABASE_URL: '',
    TURSO_AUTH_TOKEN: '',
  };
  const child = spawn(process.execPath, [path.join(ROOT, 'server.js')], { env: childEnv, stdio: ['ignore', 'pipe', 'pipe'] });
  let log = '';
  child.stdout.on('data', (d) => { log += d; });
  child.stderr.on('data', (d) => { log += d; });

  const base = `http://127.0.0.1:${port}`;
  const deadline = Date.now() + 10000;
  for (;;) {
    if (child.exitCode !== null) throw new Error(`server exited early:\n${log}`);
    try {
      const r = await fetch(`${base}/api/health`);
      if (r.ok) break;
    } catch { /* not up yet */ }
    if (Date.now() > deadline) { child.kill(); throw new Error(`server did not start:\n${log}`); }
    await new Promise((r) => setTimeout(r, 50));
  }

  const stop = async () => {
    if (child.exitCode === null) {
      child.kill();
      await new Promise((r) => child.once('exit', r));
    }
    fs.rmSync(dataDir, { recursive: true, force: true });
  };
  return { base, stop, log: () => log };
}

// REST client. Returns { status, body, text, headers }; body is parsed JSON when possible.
function restClient(base) {
  return async function api(method, urlPath, body, { key = KEY, headers = {}, redirect = 'manual' } = {}) {
    const h = { ...headers };
    if (key) h.Authorization = `Bearer ${key}`;
    let payload;
    if (body instanceof FormData) payload = body;
    else if (body !== undefined) { h['Content-Type'] = 'application/json'; payload = JSON.stringify(body); }
    const r = await fetch(base + urlPath, { method, headers: h, body: payload, redirect });
    const text = await r.text();
    let parsed;
    try { parsed = JSON.parse(text); } catch { parsed = undefined; }
    return { status: r.status, body: parsed, text, headers: r.headers };
  };
}

// MCP client over the stateless HTTP endpoint.
function mcpClient(base, { url = `/mcp/${KEY}`, headers = {} } = {}) {
  let nextId = 1;
  const post = async (payload) => {
    const r = await fetch(base + url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream', ...headers },
      body: typeof payload === 'string' ? payload : JSON.stringify(payload),
    });
    const text = await r.text();
    let body;
    try { body = JSON.parse(text); } catch { body = undefined; }
    return { status: r.status, body, text };
  };
  const rpc = (method, params) => post({ jsonrpc: '2.0', id: nextId++, method, params });
  // Calls a tool and returns the parsed JSON of its first text block (or the raw result).
  const tool = async (name, args = {}) => {
    const r = await rpc('tools/call', { name, arguments: args });
    const result = r.body && r.body.result;
    if (!result) return { rpc: r, isError: true, data: undefined };
    let data;
    try { data = JSON.parse(result.content[0].text); } catch { data = result.content[0].text; }
    return { rpc: r, isError: !!result.isError, data, content: result.content };
  };
  return { post, rpc, tool };
}

module.exports = { startServer, restClient, mcpClient, KEY, PASSWORD };
