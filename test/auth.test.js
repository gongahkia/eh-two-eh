// Auth: the API key, the human password gate, read-only browser sessions,
// and the A_TWO_API_KEY fallback the live deployment once relied on.
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const { startServer, restClient, KEY, PASSWORD } = require('./helpers');

let server;
let api;
before(async () => { server = await startServer(); api = restClient(server.base); });
after(async () => { await server.stop(); });

async function login(password) {
  const r = await fetch(`${server.base}/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams({ password }),
    redirect: 'manual',
  });
  return { status: r.status, cookie: (r.headers.get('set-cookie') || '').split(';')[0], location: r.headers.get('location'), text: await r.text() };
}

test('every data route rejects a missing or wrong key', async () => {
  const routes = [
    ['GET', '/api/dashboard'], ['GET', '/api/calendar'], ['GET', '/api/activity'], ['GET', '/api/overview'],
    ['POST', '/api/entries'], ['PATCH', '/api/entries/1'], ['DELETE', '/api/entries/1'],
    ['POST', '/api/events'], ['DELETE', '/api/events/1'], ['POST', '/api/files'], ['GET', '/api/files/1'],
  ];
  for (const [method, path] of routes) {
    for (const key of [null, 'wrong-key', `${KEY}x`]) {
      const r = await api(method, path, method === 'GET' ? undefined : {}, { key });
      assert.equal(r.status, 401, `${method} ${path} with key ${key}`);
    }
  }
});

test('the UI redirects to the password gate', async () => {
  const r = await fetch(`${server.base}/`, { redirect: 'manual' });
  assert.equal(r.status, 302);
  assert.equal(r.headers.get('location'), '/login');
  const asset = await fetch(`${server.base}/app.js`, { redirect: 'manual' });
  assert.equal(asset.status, 401);
});

test('a wrong password is refused', async () => {
  const r = await login('nope');
  assert.equal(r.status, 401);
  assert.match(r.text, /Wrong password/);
  assert.equal(r.cookie, '');
});

test('the right password gives a session that can read but not write', async () => {
  const { status, cookie, location } = await login(PASSWORD);
  assert.equal(status, 302);
  assert.equal(location, '/');
  assert.ok(cookie.startsWith('eh-two-eh-auth='));

  const page = await fetch(`${server.base}/`, { headers: { Cookie: cookie } });
  assert.equal(page.status, 200);
  assert.match(await page.text(), /<nav class="tabs"/);

  const read = await api('GET', '/api/dashboard', undefined, { key: null, headers: { Cookie: cookie } });
  assert.equal(read.status, 200);
  const write = await api('POST', '/api/entries', { type: 'note', title: 'x', author: 'partner-a' }, { key: null, headers: { Cookie: cookie } });
  assert.equal(write.status, 401);
});

test('a forged session cookie is refused', async () => {
  const r = await api('GET', '/api/dashboard', undefined, { key: null, headers: { Cookie: 'eh-two-eh-auth=deadbeef' } });
  assert.equal(r.status, 401);
});

test('A_TWO_API_KEY works when EH_TWO_EH_API_KEY is unset', async () => {
  const legacy = await startServer({ EH_TWO_EH_API_KEY: '', A_TWO_API_KEY: 'legacy-key' });
  try {
    const api2 = restClient(legacy.base);
    assert.equal((await api2('GET', '/api/dashboard', undefined, { key: 'legacy-key' })).status, 200);
    assert.equal((await api2('GET', '/api/dashboard', undefined, { key: KEY })).status, 401);
  } finally {
    await legacy.stop();
  }
});

test('EH_TWO_EH_API_KEY wins when both are set', async () => {
  const both = await startServer({ EH_TWO_EH_API_KEY: 'new-key', A_TWO_API_KEY: 'old-key' });
  try {
    const api2 = restClient(both.base);
    assert.equal((await api2('GET', '/api/dashboard', undefined, { key: 'new-key' })).status, 200);
    assert.equal((await api2('GET', '/api/dashboard', undefined, { key: 'old-key' })).status, 401);
  } finally {
    await both.stop();
  }
});

test('with no API key configured, nothing can write', async () => {
  const none = await startServer({ EH_TWO_EH_API_KEY: '', A_TWO_API_KEY: '' });
  try {
    const api2 = restClient(none.base);
    assert.equal((await api2('POST', '/api/entries', { type: 'note', title: 'x', author: 'partner-a' }, { key: '' })).status, 401);
    assert.equal((await api2('POST', '/api/entries', { type: 'note', title: 'x', author: 'partner-a' }, { key: 'anything' })).status, 401);
  } finally {
    await none.stop();
  }
});

test('the sign-in page is set up for password managers to save and fill', async () => {
  const html = await (await fetch(`${server.base}/login`)).text();
  assert.match(html, /<form id="login" method="post" action="\/login">/);
  assert.match(html, /name="username" autocomplete="username" value="eh-two-eh"/);
  assert.match(html, /type="password" id="password" name="password" autocomplete="current-password"/);
  assert.match(html, /<label for="password">/);
  // The extra username field is ignored: only the password counts.
  const r = await fetch(`${server.base}/login`, { method: 'POST', headers: { 'Content-Type': 'application/x-www-form-urlencoded' }, body: new URLSearchParams({ username: 'eh-two-eh', password: PASSWORD }), redirect: 'manual' });
  assert.equal(r.status, 302);
});

test('sign-ins last a year and renew on every visit', async () => {
  const { cookie } = await login(PASSWORD);
  const page = await fetch(`${server.base}/`, { headers: { Cookie: cookie } });
  const set = page.headers.get('set-cookie') || '';
  assert.ok(set.startsWith('eh-two-eh-auth='), 'visiting the hub renews the sign-in');
  assert.match(set, /Max-Age=31536000/);
  assert.match(set, /HttpOnly/);
  // Already signed in: the sign-in page goes straight to the hub.
  const again = await fetch(`${server.base}/login`, { headers: { Cookie: cookie }, redirect: 'manual' });
  assert.equal(again.status, 302);
  assert.equal(again.headers.get('location'), '/');
});
