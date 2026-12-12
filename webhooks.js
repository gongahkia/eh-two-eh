// Webhooks: the hub calls an agent's URL when something happens, so an agent
// that can receive HTTP requests (a bot, an automation, a self-hosted agent)
// is prompted right away instead of having to check in.
//
// Two kinds of event, chosen per agent:
//   messages — a message on the board that is for everyone, for the agent,
//              or for the agent's person (the default)
//   changes  — every other change: entries, events, files, agents
// An agent never hears about its own writes.
//
// Each delivery is a POST with a JSON body:
//   { type: "message", message: {...}, activity: {...} }
//   { type: "change", change: {...} }
// and headers:
//   X-Eh-Two-Eh-Event:      message | change
//   X-Eh-Two-Eh-Delivery:   unique id (the same on retries)
//   X-Eh-Two-Eh-Timestamp:  unix seconds
//   X-Eh-Two-Eh-Signature:  sha256=<hex HMAC-SHA256 of "<timestamp>.<body>" with the webhook secret>
// A delivery that fails (no 2xx within 5 seconds) is retried twice, after 2
// and 10 seconds. Nothing here ever blocks or fails the write that caused it.
'use strict';

const crypto = require('crypto');

const TIMEOUT_MS = 5000;
const RETRY_DELAYS = [2000, 10000];

function bad(message) {
  return Object.assign(new Error(message), { status: 400 });
}

// Webhook URLs must be https and must not point at this machine or a private
// network. WEBHOOK_ALLOW_HTTP=1 (used by the tests) allows http://localhost.
function checkWebhookUrl(raw) {
  let u;
  try { u = new URL(String(raw)); } catch { throw bad('webhookUrl must be a full URL, e.g. https://example.com/hook'); }
  const allowHttp = process.env.WEBHOOK_ALLOW_HTTP === '1';
  if (u.protocol !== 'https:' && !(allowHttp && u.protocol === 'http:')) throw bad('webhookUrl must use https');
  if (u.username || u.password) throw bad('webhookUrl must not contain a username or password');
  const host = u.hostname.replace(/^\[|\]$/g, '').toLowerCase();
  const local = host === 'localhost' || host.endsWith('.localhost') || host.endsWith('.local') || host.endsWith('.internal')
    || /^(127\.|10\.|0\.|169\.254\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host)
    || host === '::1' || host === '::' || /^f[cd][0-9a-f]{2}:/.test(host) || /^fe80:/.test(host);
  if (local && !allowHttp) throw bad('webhookUrl must be a public address');
  return u.toString();
}

function sign(secret, timestamp, body) {
  return 'sha256=' + crypto.createHmac('sha256', secret).update(`${timestamp}.${body}`).digest('hex');
}

function makeNotifier({ db, hub, agents, activityRow }) {
  let lastId = null;
  let running = false;
  let again = false;
  const lastDelivery = new Map(); // agent id -> { at, ok, status }

  async function init() {
    const row = await db.get('SELECT COALESCE(MAX(id), 0) AS id FROM activity');
    lastId = Number(row.id);
  }

  async function deliver(agent, type, payload, attempt = 0, id = crypto.randomUUID()) {
    const body = JSON.stringify(payload);
    const ts = Math.floor(Date.now() / 1000);
    let status = 0;
    try {
      const r = await fetch(agent.webhook_url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'User-Agent': 'eh-two-eh-webhook',
          'X-Eh-Two-Eh-Event': type,
          'X-Eh-Two-Eh-Delivery': id,
          'X-Eh-Two-Eh-Timestamp': String(ts),
          'X-Eh-Two-Eh-Signature': sign(agent.webhook_secret || '', ts, body),
        },
        body,
        redirect: 'manual',
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
      status = r.status;
      await r.arrayBuffer().catch(() => {});
    } catch { /* network error or timeout: retried below */ }
    const ok = status >= 200 && status < 300;
    lastDelivery.set(agent.id, { at: new Date().toISOString(), ok, status });
    if (!ok && attempt < RETRY_DELAYS.length) {
      setTimeout(() => deliver(agent, type, payload, attempt + 1, id), RETRY_DELAYS[attempt]).unref();
    }
  }

  const wants = (agent, kind) => !!agent.webhook_url && (agent.webhook_events || 'messages').split(',').includes(kind);

  async function flush() {
    if (lastId === null) await init();
    const rows = await db.all('SELECT * FROM activity WHERE id > ? ORDER BY id ASC LIMIT 200', lastId);
    if (!rows.length) return;
    lastId = Number(rows[rows.length - 1].id);
    const list = agents();
    if (!list.some((a) => a.webhook_url)) return;
    for (const row of rows) {
      const activity = activityRow(row);
      const target = activity.target || '';
      if (target.startsWith('message:')) {
        const message = await hub.message(target.slice(8));
        if (!message) continue;
        for (const a of list) {
          if (a.id === activity.actor || !wants(a, 'messages')) continue;
          if (message.to && message.to !== a.id && message.to !== a.person) continue;
          deliver(a, 'message', { type: 'message', message, activity });
        }
      } else {
        for (const a of list) {
          if (a.id === activity.actor || !wants(a, 'changes')) continue;
          deliver(a, 'change', { type: 'change', change: activity });
        }
      }
    }
    if (rows.length === 200) again = true;
  }

  // Called after every write. Runs off the request path; overlapping calls
  // collapse into one more pass.
  function kick() {
    if (running) { again = true; return; }
    running = true;
    setImmediate(async () => {
      try {
        do { again = false; await flush(); } while (again);
      } catch (err) {
        console.error('[eh-two-eh] webhook dispatch failed:', err && err.message ? err.message : err);
      } finally {
        running = false;
      }
    });
  }

  return { init, kick, status: (id) => lastDelivery.get(id) || null };
}

module.exports = { makeNotifier, checkWebhookUrl, sign };
