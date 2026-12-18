// Link previews: Open Graph tags read from a link entry's own page, with
// private addresses refused unless a test opts in.
'use strict';

const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const http = require('node:http');
const { startServer, restClient } = require('./helpers');

let site, siteUrl;
before(async () => {
  site = http.createServer((req, res) => {
    if (req.url === '/go') { res.writeHead(302, { Location: '/page' }); return res.end(); }
    if (req.url === '/page') {
      res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
      return res.end(`<html><head><title>Fallback</title>
        <meta content="Dates &amp; places" property="og:title">
        <meta property="og:description" content='Our list'>
        <meta property="og:image" content="/img.png"><meta property="og:site_name" content="Maps"></head><body>x</body></html>`);
    }
    if (req.url === '/bare') { res.writeHead(200, { 'Content-Type': 'text/html' }); return res.end('<html><head></head></html>'); }
    res.writeHead(404); res.end();
  });
  await new Promise((r) => site.listen(0, '127.0.0.1', r));
  siteUrl = `http://127.0.0.1:${site.address().port}`;
});
after(() => new Promise((r) => site.close(r)));

const addLink = (api, url) => api('POST', '/api/entries', { type: 'link', title: 'L', url, author: 'partner-a-claude' });

test('reads og tags through redirects; resolves the image url', async () => {
  const server = await startServer({ LINK_PREVIEW_ALLOW_PRIVATE: '1' });
  try {
    const api = restClient(server.base);
    const { entry } = (await addLink(api, `${siteUrl}/go`)).body;
    const r = await api('GET', `/api/entries/${entry.id}/preview`);
    assert.equal(r.status, 200);
    assert.deepEqual(r.body.preview, { url: `${siteUrl}/page`, title: 'Dates & places', description: 'Our list', siteName: 'Maps', image: `${siteUrl}/img.png` });
    const bare = (await addLink(api, `${siteUrl}/bare`)).body.entry;
    assert.equal((await api('GET', `/api/entries/${bare.id}/preview`)).body.preview, null);
    const note = (await api('POST', '/api/entries', { type: 'note', title: 'n', author: 'partner-a-claude' })).body.entry;
    assert.equal((await api('GET', `/api/entries/${note.id}/preview`)).status, 404);
    assert.equal((await api('GET', `/api/entries/${entry.id}/preview`, undefined, { key: '' })).status, 401);
  } finally { await server.stop(); }
});

test('private addresses are never fetched', async () => {
  const server = await startServer();
  try {
    const api = restClient(server.base);
    for (const url of [`${siteUrl}/page`, 'http://localhost:1/', 'http://169.254.169.254/latest/meta-data/', 'http://[::1]/', 'file:///etc/passwd']) {
      const { entry } = (await addLink(api, url)).body;
      assert.equal((await api('GET', `/api/entries/${entry.id}/preview`)).body.preview, null, url);
    }
  } finally { await server.stop(); }
});
