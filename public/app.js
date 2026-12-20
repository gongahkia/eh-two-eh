// eh-two-eh frontend — read-only. All data comes from the API (session cookie auth).
// No forms, no edit controls: only agents write, via the API.
'use strict';

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmtDate = (iso) => new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });
const fmtShort = (key) => new Date(key + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
const fmtMoney = (n, c) => `${c} ${Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${path} -> ${r.status}`);
  return r.json();
}

// --- people, agents and badges ---------------------------------------------
// Every author id is "<person>-<agent>" (or just a person). Registered agents
// come from /api/agents with their person, kind and optional picture.
let agentsById = new Map();
function splitAuthor(id) {
  const s = String(id || '');
  const i = s.lastIndexOf('-');
  if (i <= 0) return { person: s, kind: 'human' };
  const kind = s.slice(i + 1).toLowerCase();
  if (/^[a-z]$/.test(kind)) return { person: s, kind: 'human' };
  return { person: s.slice(0, i), kind };
}
function whoIs(id) {
  const a = agentsById.get(id);
  const p = splitAuthor(id);
  return { id, person: (a && a.person) || p.person, kind: (a && a.kind) || p.kind, iconUrl: a && a.iconUrl };
}
const nameOf = (person) => String(person).split(/[-_.]/).map((w) => w.charAt(0).toUpperCase() + w.slice(1)).join(' ');
const KIND_NAMES = { muse: 'Muse', claude: 'Claude', chatgpt: 'ChatGPT', gpt: 'ChatGPT', gemini: 'Gemini', dots: 'Dots', duet: 'Duet', cursor: 'Cursor', human: 'Person' };
const kindName = (k) => KIND_NAMES[k] || nameOf(k);
const hue = (s) => { let h = 0; for (const c of String(s)) h = (h * 31 + c.charCodeAt(0)) % 360; return h; };
const labelOf = (id) => { const w = whoIs(id); return w.kind === 'human' ? nameOf(w.person) : `${nameOf(w.person)} · ${kindName(w.kind)}`; };
// A round badge: the person's initial on their colour, with a small corner
// mark for the kind of agent. A registered picture replaces the initial.
function badge(id) {
  const w = whoIs(id);
  const face = w.iconUrl
    ? `<img src="${esc(w.iconUrl)}" alt="">`
    : `<span>${esc(nameOf(w.person).charAt(0) || '?')}</span>`;
  const corner = w.kind === 'human' ? '' : `<i style="--k:${hue(w.kind)}" title="${esc(kindName(w.kind))}">${esc(kindName(w.kind).charAt(0))}</i>`;
  return `<span class="av" style="--p:${hue(w.person)}" title="${esc(labelOf(id))}">${face}${corner}</span>`;
}
async function loadAgents() {
  try {
    const { agents } = await api('/api/agents');
    agentsById = new Map(agents.map((a) => [a.id, a]));
  } catch (_) { /* badges fall back to the author id */ }
}

// --- dashboard ------------------------------------------------------------
// Lucide icons (lucide-static 1.94.0, ISC licence), inline like the tab icons.
const icon = (cls, inner) => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${inner}</svg>`;
const ICONS = {
  pin: icon('i-pin', '<path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>'),
  pinOff: icon('i-pin-off', '<path d="M12 17v5"/><path d="M15 9.34V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H7.89"/><path d="m2 2 20 20"/><path d="M9 9v1.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h11"/>'),
  grip: icon('i-grip', '<circle cx="9" cy="12" r="1"/><circle cx="9" cy="5" r="1"/><circle cx="9" cy="19" r="1"/><circle cx="15" cy="12" r="1"/><circle cx="15" cy="5" r="1"/><circle cx="15" cy="19" r="1"/>'),
};
// Linked calendar events show as chips under the title; tapping one opens it.
function eventChips(e) {
  const evs = (e.eventIds || []).map((id) => allEvents.find((x) => x.id === id)).filter(Boolean);
  if (!evs.length) return '';
  return '<div class="ev-chips">' + evs.map((ev) => {
    const when = ev.repeatText ? `↻ ${ev.repeatText}` : fmtShort(ev.date) + (ev.endDate && ev.endDate !== ev.date ? ` – ${fmtShort(ev.endDate)}` : '');
    return `<button type="button" class="ev-chip" data-goto-event="${ev.id}" title="Open in the calendar">📅 <span class="when">${esc(when)}</span> · <span>${esc(ev.title)}</span></button>`;
  }).join('') + '</div>';
}
function renderEntry(e) {
  const d = document.createElement('div');
  d.className = e.pinned ? 'entry pinned' : 'entry';
  d.id = `entry-${e.id}`;
  const tools = `<div class="entry-tools">`
    + `<button type="button" class="pin${e.pinned ? ' on' : ''}" data-pin="${e.id}" aria-pressed="${!!e.pinned}" title="${e.pinned ? 'Unpin' : 'Pin to the top'}" aria-label="${e.pinned ? 'Unpin' : 'Pin to the top'}">${ICONS.pin}${ICONS.pinOff}</button>`
    + `<button type="button" class="grip" data-grip="${e.id}" title="Drag to reorder (or use the arrow keys)" aria-label="Reorder: drag, or press the up and down arrow keys">${ICONS.grip}</button></div>`;
  let inner = `<div class="entry-head"><h3>${esc(e.title)}</h3>${tools}</div>` + eventChips(e);
  if (e.assignedTo && !(e.type === 'task' && e.done)) inner += `<div class="for-tag">For ${esc(nameOf(whoIs(e.assignedTo).person))}</div>`;
  switch (e.type) {
    case 'note':
    case 'task':
      if (e.body) inner += `<p>${esc(e.body)}</p>`;
      if (e.type === 'task') inner += `<p class="muted">${e.done ? 'Done' : 'To do'}</p>`;
      break;
    case 'link':
      inner += `<p class="link-line"><a href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.url)}</a></p><div class="link-preview" data-entry="${e.id}"></div>`;
      if (e.body) inner += `<p>${esc(e.body)}</p>`;
      break;
    case 'list':
      inner += '<ul>' + (e.items || []).map((it) => `<li class="${it.done ? 'done' : ''}">${esc(it.text)}</li>`).join('') + '</ul>';
      break;
    case 'expense': {
      const who = e.paidBy === 'partner-a' ? 'Partner A' : 'Partner B';
      inner += `<p>${fmtMoney(e.amount, e.currency)} · paid by ${who}</p>`;
      break;
    }
    case 'file': {
      const f = e.file;
      if (f) {
        inner += `<p>${esc(f.fileName)} · ${esc(f.mimeType)} · ${(f.size / 1024).toFixed(1)} KB</p>`;
        if (f.mimeType.startsWith('image/')) inner += `<img class="file-img" src="${esc(f.url)}" alt="${esc(f.fileName)}">`;
        else if (f.mimeType === 'application/pdf') inner += `<iframe class="file-pdf" src="${esc(f.url)}"></iframe><p><a href="${esc(f.url)}" target="_blank" rel="noopener">Open PDF</a></p>`;
        else if (f.mimeType.startsWith('audio/')) inner += `<audio class="file-media" controls preload="metadata" src="${esc(f.url)}"></audio>`;
        else if (f.mimeType.startsWith('video/')) inner += `<video class="file-media" controls playsinline preload="metadata" src="${esc(f.url)}"></video>`;
        else if (TEXT_PREVIEW.test(f.mimeType)) {
          inner += `<div class="file-text" data-url="${esc(f.url)}" data-type="${esc(f.mimeType)}"></div><p><a href="${esc(f.url)}" download="${esc(f.fileName)}">Download</a></p>`;
        }
        else inner += `<p><a href="${esc(f.url)}" download>Download</a></p>`;
      }
      break;
    }
    case 'html': {
      const frame = document.createElement('iframe');
      frame.className = 'html-frame';
      frame.setAttribute('sandbox', 'allow-same-origin'); // no scripts; same-origin so the parent can size it to its content
      frame.setAttribute('scrolling', 'no');
      // The frame is as tall as its content, so the card never scrolls inside
      // itself. Widgets that pin html/body to 100% height (which would make
      // the content measure as the frame's own height) are let out first.
      frame.srcdoc = (e.body || '') + FIT_CSS; // after the widget: a doctype must stay first
      frame.addEventListener('load', () => fitFrame(frame));
      d.innerHTML = inner;
      d.appendChild(frame);
      return d;
    }
    case 'svg': {
      // Rendered as an <img> from a blob URL so it cannot execute script.
      const blob = new Blob([e.body || ''], { type: 'image/svg+xml' });
      const url = URL.createObjectURL(blob);
      inner += `<img class="svg-img" src="${url}" alt="${esc(e.title)}">`;
      break;
    }
    case 'chart': {
      const c = e.chart || { kind: 'bar', series: [] };
      const max = Math.max(1, ...c.series.map((s) => s.value));
      if (c.kind === 'line') {
        const w = 640, h = 140, pad = 24;
        const pts = c.series.map((s, i) => {
          const x = pad + (i * (w - pad * 2)) / Math.max(1, c.series.length - 1);
          const y = h - pad - (s.value / max) * (h - pad * 2);
          return `${x.toFixed(1)},${y.toFixed(1)}`;
        }).join(' ');
        const dots = c.series.map((s, i) => {
          const x = pad + (i * (w - pad * 2)) / Math.max(1, c.series.length - 1);
          const y = h - pad - (s.value / max) * (h - pad * 2);
          return `<circle cx="${x}" cy="${y}" r="3" fill="#37352f"/>`;
        }).join('');
        inner += `<svg viewBox="0 0 ${w} ${h}" style="width:100%"><polyline points="${pts}" fill="none" stroke="#37352f" stroke-width="2"/>${dots}</svg>`;
        inner += '<p class="muted">' + c.series.map((s) => `${esc(s.label)}: ${esc(String(s.value))}`).join(' · ') + (c.unit ? ` ${esc(c.unit)}` : '') + '</p>';
      } else {
        inner += '<div class="chart">' + c.series.map((s) => `
          <div class="bar-wrap"><div class="bar-value">${esc(String(s.value))}${c.unit ? ' ' + esc(c.unit) : ''}</div>
          <div class="bar" style="height:${Math.max(2, (s.value / max) * 100)}%"></div>
          <div class="bar-label">${esc(s.label)}</div></div>`).join('') + '</div>';
      }
      break;
    }
    case 'table': {
      const t = e.table || { columns: [], rows: [] };
      inner += '<table><thead><tr>' + t.columns.map((c) => `<th>${esc(c)}</th>`).join('') + '</tr></thead><tbody>'
        + t.rows.map((r) => '<tr>' + r.map((c) => `<td>${esc(c)}</td>`).join('') + '</tr>').join('') + '</tbody></table>';
      break;
    }
    case 'stat':
      inner += `<div class="stat-value">${esc(String(e.amount ?? e.body ?? ''))}</div><div class="stat-caption">${esc(e.body || '')}</div>`;
      break;
    default:
      if (e.body) inner += `<p>${esc(e.body)}</p>`;
  }
  d.innerHTML = inner;
  const lp = d.querySelector('.link-preview');
  if (lp) loadLinkPreview(lp, d);
  const preview = d.querySelector('.file-text');
  if (preview) loadTextPreview(preview, e.file.size);
  return d;
}

const FIT_CSS = '<style>html,body{height:auto!important;min-height:0!important;max-height:none!important}html{overflow-y:hidden!important}</style>';
const frames = new Set();
function measure(frame) {
  try {
    const doc = frame.contentDocument;
    if (!doc || !doc.body) return;
    const b = doc.body, cs = doc.defaultView.getComputedStyle(b);
    // The html box (its height is auto, see FIT_CSS) holds every margin; body
    // scrollHeight catches content that overflows the body. Not the
    // document's scrollHeight: that is never less than the frame itself, so
    // measuring it would only ever grow the frame.
    const h = Math.ceil(Math.max(doc.documentElement.getBoundingClientRect().height, b.scrollHeight + parseFloat(cs.marginTop) + parseFloat(cs.marginBottom)));
    const px = h + frame.offsetHeight - frame.clientHeight + 'px'; // plus its border
    if (h && frame.style.height !== px) frame.style.height = px;
  } catch (_) { /* leave the default height */ }
}
function fitFrame(frame) {
  frames.add(frame);
  measure(frame);
  // Re-measure as late images and fonts land, and whenever the content reflows.
  try { new ResizeObserver(() => measure(frame)).observe(frame.contentDocument.body); } catch (_) { /* resize events below still apply */ }
  for (const ms of [100, 500, 1500]) setTimeout(() => measure(frame), ms);
}
// A narrower window wraps the content taller (and a wider one shorter).
let fitTimer;
window.addEventListener('resize', () => { clearTimeout(fitTimer); fitTimer = setTimeout(() => frames.forEach((f) => (f.isConnected ? measure(f) : frames.delete(f))), 120); });

// A link card shows the page's own preview image and title when it has them
// (fetched by the hub, so the browser needs no cross-site request).
async function loadLinkPreview(el, card) {
  try {
    const { preview: p } = await api(`/api/entries/${el.dataset.entry}/preview`);
    if (!p) return;
    const img = p.image ? `<img class="lp-img" src="${esc(p.image)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : '';
    const href = card.querySelector('.link-line a')?.getAttribute('href') || p.url; // the saved link, not where it redirected
    const title = p.title && p.title !== p.siteName ? p.title : null; // "Google Maps · Google Maps" says it once
    el.innerHTML = `<a class="lp" href="${esc(href)}" target="_blank" rel="noopener">${img}<span class="lp-text">`
      + `<span class="lp-site">${esc(p.siteName || '')}</span>`
      + (title ? `<span class="lp-title">${esc(title)}</span>` : '')
      + (p.description ? `<span class="lp-desc">${esc(p.description)}</span>` : '')
      + '</span></a>';
    const i = el.querySelector('.lp-img');
    if (i) i.addEventListener('error', () => i.remove()); // hotlink refused: text only
    card.classList.add('has-preview');
  } catch (_) { /* plain link stays */ }
}

// CSV shows as a table; Markdown, JSON and plain text as text. Always as text,
// never as markup, and only the start of big files.
const TEXT_PREVIEW = /^(text\/plain|text\/csv|text\/markdown|application\/json)$/i;
const PREVIEW_BYTES = 200 * 1024;
function parseCsv(text) {
  const rows = [];
  let row = [], cell = '', q = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (q) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; } else if (c === '"') q = false; else cell += c;
    } else if (c === '"') q = true;
    else if (c === ',') { row.push(cell); cell = ''; }
    else if (c === '\n' || c === '\r') {
      if (c === '\r' && text[i + 1] === '\n') i++;
      row.push(cell); rows.push(row); row = []; cell = '';
    } else cell += c;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  return rows;
}
async function loadTextPreview(el, size) {
  if (size > PREVIEW_BYTES) { el.innerHTML = '<p class="muted">Too big to preview here.</p>'; return; }
  try {
    const r = await fetch(el.dataset.url);
    if (!r.ok) throw new Error(String(r.status));
    let text = await r.text();
    if (/csv/i.test(el.dataset.type)) {
      const rows = parseCsv(text).slice(0, 51);
      const [head = [], ...body] = rows;
      el.innerHTML = '<div class="table-scroll"><table><thead><tr>' + head.map((c) => `<th>${esc(c)}</th>`).join('') + '</tr></thead><tbody>'
        + body.map((row) => '<tr>' + row.map((c) => `<td>${esc(c)}</td>`).join('') + '</tr>').join('') + '</tbody></table></div>';
      return;
    }
    if (/json/i.test(el.dataset.type)) { try { text = JSON.stringify(JSON.parse(text), null, 2); } catch (_) { /* show as is */ } }
    el.innerHTML = `<pre>${esc(text.slice(0, 20000))}</pre>`;
  } catch (_) {
    el.innerHTML = '<p class="muted">Could not load the preview.</p>';
  }
}

let entriesById = new Map();
let dashEntries = []; // the cards in page order, for pin and move
async function loadDashboard() {
  const [{ entries, expenseSummary }] = await Promise.all([api('/api/dashboard'), calendarReady.catch(() => {})]);
  entriesById = new Map(entries.map((e) => [e.id, e]));
  dashEntries = entries.slice();
  const sumEl = $('#expense-summary');
  if (expenseSummary && expenseSummary.length) {
    sumEl.innerHTML = '<div class="expense-summary">' + expenseSummary.map((s) => {
      const owes = s.owes
        ? `${s.owes.from === 'partner-a' ? 'Partner A' : 'Partner B'} owes ${s.owes.to === 'partner-a' ? 'Partner A' : 'Partner B'} ${fmtMoney(s.owes.amount, s.currency)}`
        : 'Settled';
      return `<div>${esc(s.currency)} — Partner A paid ${fmtMoney(s.partnerAPaid, s.currency)} · Partner B paid ${fmtMoney(s.partnerBPaid, s.currency)} · ${esc(owes)}</div>`;
    }).join('') + '</div>';
  } else sumEl.innerHTML = '';
  const el = $('#entries');
  el.innerHTML = '';
  if (!entries.length) { el.innerHTML = '<div class="empty">Nothing here yet.</div>'; return; }
  entries.forEach((e) => el.appendChild(renderEntry(e)));
}

// --- pin and reorder ----------------------------------------------------------
// The only writes the page makes. Who did it is asked once per device, so
// Activity can name them. Moves are saved together after a short pause.
const WHO_KEY = 'eh-two-eh-me';
function whoAmI() {
  const saved = localStorage.getItem(WHO_KEY);
  if (saved === 'partner-a' || saved === 'partner-b') return Promise.resolve(saved);
  const dlg = $('#who-sheet');
  dlg.returnValue = '';
  dlg.showModal();
  return new Promise((resolve) => dlg.addEventListener('close', () => {
    const v = dlg.returnValue;
    if (v === 'partner-a' || v === 'partner-b') { localStorage.setItem(WHO_KEY, v); resolve(v); } else resolve(null);
  }, { once: true }));
}
async function post(path, body) {
  const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  if (!r.ok) throw new Error(`${path} -> ${r.status}`);
  return r.json();
}
function toast(msg) {
  const t = document.createElement('div');
  t.className = 'toast';
  t.setAttribute('role', 'status');
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), 3000);
}
let saveTimer = null;
let saving = Promise.resolve();
function flushOrder() {
  if (!saveTimer) return saving;
  clearTimeout(saveTimer);
  saveTimer = null;
  const ids = dashEntries.map((e) => e.id);
  saving = whoAmI().then((author) => {
    if (!author) return loadDashboard(); // cancelled: put the cards back
    return post('/api/entries/order', { ids, author }).then(() => loadActivity().catch(() => {}));
  }).catch(() => { toast('Could not save the new order.'); return loadDashboard().catch(() => {}); });
  return saving;
}
// A card moves only within its group: pinned among pinned, the rest among the rest.
// Arrow keys on the grip move it one place (the keyboard way to reorder).
function moveEntry(id, dir) {
  const i = dashEntries.findIndex((x) => x.id === id);
  const j = dir === 'up' ? i - 1 : i + 1;
  const a = dashEntries[i], b = dashEntries[j];
  if (!a || !b || !!a.pinned !== !!b.pinned) return;
  [dashEntries[i], dashEntries[j]] = [b, a];
  const ca = document.getElementById(`entry-${a.id}`), cb = document.getElementById(`entry-${b.id}`);
  if (dir === 'up') cb.before(ca); else cb.after(ca);
  ca.querySelector('[data-grip]').focus();
  clearTimeout(saveTimer);
  saveTimer = setTimeout(flushOrder, 800);
}
// Drag the grip (mouse or touch): the card follows the pointer among its group.
let drag = null;
$('#entries').addEventListener('pointerdown', (ev) => {
  const g = ev.target.closest('[data-grip]');
  if (!g || ev.button > 0) return;
  const e = dashEntries.find((x) => x.id === Number(g.dataset.grip));
  if (!e) return;
  ev.preventDefault();
  g.setPointerCapture(ev.pointerId);
  drag = { card: g.closest('.entry'), pinned: !!e.pinned, before: dashEntries.map((x) => x.id).join() };
  drag.card.classList.add('dragging');
});
$('#entries').addEventListener('pointermove', (ev) => {
  if (!drag) return;
  const y = ev.clientY;
  if (y < 60) window.scrollBy(0, -12); else if (y > innerHeight - 60) window.scrollBy(0, 12);
  const peers = [...$('#entries').children].filter((c) => c !== drag.card && c.classList.contains('pinned') === drag.pinned);
  const next = peers.find((c) => { const r = c.getBoundingClientRect(); return y < r.top + r.height / 2; });
  if (next) { if (drag.card.nextElementSibling !== next) next.before(drag.card); }
  else { const last = peers[peers.length - 1]; if (last && last.nextElementSibling !== drag.card) last.after(drag.card); }
});
function endDrag() {
  if (!drag) return;
  drag.card.classList.remove('dragging');
  const byId = new Map(dashEntries.map((x) => [x.id, x]));
  dashEntries = [...$('#entries').children].map((c) => byId.get(Number(c.id.slice('entry-'.length)))).filter(Boolean);
  const changed = dashEntries.map((x) => x.id).join() !== drag.before;
  drag = null;
  if (changed) { clearTimeout(saveTimer); saveTimer = setTimeout(flushOrder, 0); }
}
$('#entries').addEventListener('pointerup', endDrag);
$('#entries').addEventListener('pointercancel', endDrag);
$('#entries').addEventListener('keydown', (ev) => {
  const g = ev.target.closest('[data-grip]');
  if (!g || (ev.key !== 'ArrowUp' && ev.key !== 'ArrowDown')) return;
  ev.preventDefault();
  moveEntry(Number(g.dataset.grip), ev.key === 'ArrowUp' ? 'up' : 'down');
});
async function togglePin(id) {
  const e = dashEntries.find((x) => x.id === id);
  if (!e) return;
  await flushOrder();
  const author = await whoAmI();
  if (!author) return;
  try {
    await post(`/api/entries/${id}/pin`, { pinned: !e.pinned, author });
  } catch { toast(e.pinned ? 'Could not unpin that.' : 'Could not pin that.'); }
  await loadDashboard().catch(() => {});
  document.querySelector(`#entry-${id} [data-pin]`)?.focus();
  loadActivity().catch(() => {});
}
$('#entries').addEventListener('click', (ev) => {
  const pin = ev.target.closest('[data-pin]');
  if (pin) togglePin(Number(pin.dataset.pin));
});
$('#who-sheet').addEventListener('click', (e) => { if (e.target.id === 'who-sheet') e.target.close(); });

// --- calendar -------------------------------------------------------------
let calCursor = new Date();
let allEvents = [];
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

function renderCalendar() {
  const y = calCursor.getFullYear(), m = calCursor.getMonth();
  $('#cal-title').textContent = `${MONTHS[m]} ${y}`;
  const { dayKey, monthCells, weeks, weekSegments, upcoming: upcomingFrom, expand, addDays } = window.EhDates;
  const todayKey = dayKey(new Date());
  const grid = $('#calendar-grid');
  const cells = monthCells(y, m);
  // Repeating events become one item per date in the visible weeks.
  const shown = expand(allEvents, cells[0].key, cells[cells.length - 1].key);
  // Weekday header, then one row per week. In each week the day cells fill
  // the background and every event is one bar across the days it covers.
  let html = '<div class="cal-dow">' + ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((d) => `<div>${d}</div>`).join('') + '</div>';
  for (const week of weeks(cells)) {
    const { lanes, segments } = weekSegments(week, shown);
    html += `<div class="cal-week" style="grid-template-rows: 24px repeat(${lanes}, auto) minmax(10px, 1fr)">`;
    week.forEach(({ key, day, other }, i) => {
      html += `<div class="cal-cell${other ? ' other' : ''}${key === todayKey ? ' today' : ''}" data-date="${key}" style="grid-column: ${i + 1}"><div class="day">${day}</div></div>`;
    });
    for (const { event, start, span, lane, fromBefore, toAfter } of segments) {
      const when = (event.endDate && event.endDate !== event.date ? `${event.date} – ${event.endDate}` : event.date) + (event.repeatText ? ` · repeats ${event.repeatText}` : '');
      html += `<div class="cal-ev${span > 1 || fromBefore || toAfter ? ' multi' : ''}${fromBefore ? ' from-before' : ''}${toAfter ? ' to-after' : ''}"`
        + ` style="grid-column: ${start + 1} / span ${span}; grid-row: ${lane + 2}"`
        + ` role="button" tabindex="0" title="${esc(event.title)} · ${esc(when)}" data-event-id="${esc(String(event.id))}"${event.occurrence ? ` data-occurrence="${event.occurrence}"` : ''}>${esc(event.title)}</div>`;
    }
    html += '</div>';
  }
  grid.innerHTML = html;
  // Coming up: a repeating event appears once, at its next date.
  const seen = new Set();
  const nextOnly = expand(allEvents, todayKey, addDays(todayKey, 800)).filter((ev) => {
    if (!ev.repeat) return true;
    if (seen.has(ev.id)) return false;
    seen.add(ev.id);
    return true;
  });
  const upcoming = upcomingFrom(nextOnly, todayKey);
  $('#coming-up').innerHTML = upcoming.length ? upcoming.map((ev) => `
    <div class="cal-event" role="button" tabindex="0" data-event-id="${esc(String(ev.id))}"${ev.occurrence ? ` data-occurrence="${ev.occurrence}"` : ''}><div>${esc(ev.title)}</div>
    <div class="date">${esc(ev.date)}${ev.endDate && ev.endDate !== ev.date ? ' – ' + esc(ev.endDate) : ''}${ev.time ? ' · ' + esc(ev.time) : ''}${ev.location ? ' · ' + esc(ev.location) : ''}</div>
    ${ev.repeatText ? `<div class="repeats">↻ Repeats ${esc(ev.repeatText)}</div>` : ''}
    ${ev.note ? `<div>${esc(ev.note)}</div>` : ''}
    ${ev.entryIds && ev.entryIds.length ? `<div class="linked">📋 ${ev.entryIds.length === 1 ? 'Details' : `${ev.entryIds.length} items`} on the dashboard</div>` : ''}
    <div class="who">Added by ${esc(ev.author)} · ${fmtDate(ev.createdAt)}</div></div>`).join('')
    : '<div class="empty">No upcoming events.</div>';
}

async function loadCalendar() {
  const { events } = await api('/api/calendar');
  allEvents = events;
  renderCalendar();
}

// --- activity -------------------------------------------------------------
// Runs of changes by the same agent close together fold into one row
// ("Gabriel · Muse made 4 changes"); tap it to see each change.
const GROUP_GAP_MS = 30 * 60 * 1000;
const openGroups = new Set(); // which folds are open, kept across refreshes
const fmtTime = (iso) => new Date(iso).toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' });
function groupActivity(rows) {
  const groups = [];
  for (const x of rows) {
    const g = groups[groups.length - 1];
    if (g && g.actor === x.actor && new Date(g.rows[g.rows.length - 1].createdAt) - new Date(x.createdAt) <= GROUP_GAP_MS) g.rows.push(x);
    else groups.push({ actor: x.actor, rows: [x] });
  }
  return groups;
}
const actRow = (x) => `
    <div class="act-row">${badge(x.actor)}<div class="act-text"><div><b>${esc(labelOf(x.actor))}</b> ${esc(x.description)}</div>
    <div class="when">${fmtDate(x.createdAt)}</div></div></div>`;
function actGroup(g) {
  if (g.rows.length === 1) return actRow(g.rows[0]);
  const key = String(g.rows[g.rows.length - 1].id); // the oldest change: stays put as newer ones join
  const counts = {};
  for (const x of g.rows) counts[x.action] = (counts[x.action] || 0) + 1;
  const tally = ['added', 'updated', 'deleted', 'restored'].filter((k) => counts[k]).map((k) => `${counts[k]} ${k}`)
    .concat(Object.keys(counts).filter((k) => !['added', 'updated', 'deleted', 'restored'].includes(k)).map((k) => `${counts[k]} ${k}`));
  const newest = g.rows[0].createdAt, oldest = g.rows[g.rows.length - 1].createdAt;
  const span = new Date(newest).toDateString() === new Date(oldest).toDateString()
    ? `${new Date(newest).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })}, ${fmtTime(oldest)}${fmtTime(oldest) !== fmtTime(newest) ? `–${fmtTime(newest)}` : ''}`
    : `${fmtDate(oldest)} – ${fmtDate(newest)}`;
  return `<details class="act-group" data-key="${key}"${openGroups.has(key) ? ' open' : ''}><summary class="act-row">${badge(g.actor)}<div class="act-text">`
    + `<div><b>${esc(labelOf(g.actor))}</b> made ${g.rows.length} changes</div>`
    + `<div class="when">${esc(tally.join(' · '))} · ${esc(span)}</div></div><span class="act-chev" aria-hidden="true"></span></summary>`
    + `<div class="act-children">${g.rows.map(actRow).join('')}</div></details>`;
}
async function loadActivity() {
  const { activity } = await api('/api/activity');
  const feed = $('#activity-feed');
  feed.innerHTML = activity.length ? groupActivity(activity).map(actGroup).join('') : '<div class="empty">No activity yet.</div>';
}
$('#activity-feed').addEventListener('toggle', (e) => {
  const d = e.target;
  if (!d.classList || !d.classList.contains('act-group')) return;
  if (d.open) openGroups.add(d.dataset.key); else openGroups.delete(d.dataset.key);
}, true);

// --- tabs -----------------------------------------------------------------
// The open tab is kept in the URL hash, so a reload stays on it.
function showTab(name) {
  if (!document.getElementById('tab-' + name)) name = 'dashboard';
  document.querySelectorAll('.tabs button').forEach((b) => {
    const on = b.dataset.tab === name;
    b.classList.toggle('active', on);
    if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.id === 'tab-' + name));
}
document.querySelectorAll('.tabs button').forEach((btn) => {
  btn.addEventListener('click', () => {
    if (location.hash !== '#' + btn.dataset.tab) history.replaceState(null, '', '#' + btn.dataset.tab);
    showTab(btn.dataset.tab);
    window.scrollTo(0, 0);
  });
});
showTab(location.hash.slice(1) || 'dashboard');

// --- phone pull-tab: drag it to any edge -----------------------------------
// It follows the finger, then snaps to the nearest edge of the screen at the
// same spot along it. The choice is remembered on this device.
(function dragNav() {
  const nav = $('.tabs');
  const phone = matchMedia('(max-width: 560px)');
  const root = document.documentElement;
  const KEY = 'eh-two-eh-nav';
  const place = (edge, pos) => {
    if (edge === 'right') delete root.dataset.nav; else root.dataset.nav = edge;
    nav.style.setProperty('--nav-pos', `${pos}%`);
  };
  try { const saved = JSON.parse(localStorage.getItem(KEY) || 'null'); if (saved) place(saved.edge, saved.pos); } catch (_) { /* default: right edge */ }
  let start = null, dragging = false, suppressClick = false;
  nav.addEventListener('pointerdown', (e) => {
    if (!phone.matches || e.button > 0) return;
    const r = nav.getBoundingClientRect();
    start = { x: e.clientX, y: e.clientY, dx: e.clientX - r.left, dy: e.clientY - r.top, id: e.pointerId };
    dragging = false;
  });
  // move and up are watched on the window: a fast finger leaves the tab at once
  addEventListener('pointermove', (e) => {
    if (!start || e.pointerId !== start.id) return;
    if (!dragging) {
      if (Math.hypot(e.clientX - start.x, e.clientY - start.y) < 8) return; // a tap, not a drag
      dragging = true;
      // keep getting the moves even over an html widget's frame
      try { nav.setPointerCapture(e.pointerId); } catch (_) { /* window listeners still see most moves */ }
      root.classList.add('nav-dragging');
      nav.classList.add('dragging');
    }
    const r = nav.getBoundingClientRect();
    nav.style.left = `${Math.max(0, Math.min(innerWidth - r.width, e.clientX - start.dx))}px`;
    nav.style.top = `${Math.max(0, Math.min(innerHeight - r.height, e.clientY - start.dy))}px`;
    nav.style.right = nav.style.bottom = 'auto';
    nav.style.transform = 'none';
  });
  const end = (e) => {
    if (!start || e.pointerId !== start.id) return;
    start = null;
    if (!dragging) return;
    dragging = false;
    suppressClick = true;
    setTimeout(() => { suppressClick = false; }, 0);
    nav.classList.remove('dragging');
    root.classList.remove('nav-dragging');
    for (const p of ['left', 'top', 'right', 'bottom', 'transform']) nav.style[p] = '';
    // nearest edge to where it was let go
    const x = e.clientX, y = e.clientY, w = innerWidth, h = innerHeight;
    const edge = [['left', x], ['right', w - x], ['top', y], ['bottom', h - y]].sort((a, b) => a[1] - b[1])[0][0];
    const along = edge === 'left' || edge === 'right' ? y / h : x / w;
    const pos = Math.round(Math.max(.15, Math.min(.85, along)) * 100);
    place(edge, pos);
    try { localStorage.setItem(KEY, JSON.stringify({ edge, pos })); } catch (_) { /* not remembered */ }
  };
  addEventListener('pointerup', end);
  addEventListener('pointercancel', end);
  // a drag that ends over a tab button is not a tap on it
  nav.addEventListener('click', (e) => { if (suppressClick) { e.stopPropagation(); e.preventDefault(); } }, true);
})();

// --- event details --------------------------------------------------------
const fmtDay = (key) => new Date(key + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
function openEvent(id, occurrence) {
  const base = allEvents.find((x) => String(x.id) === String(id));
  if (!base) return;
  // For one date of a repeating event, show that date (and its end, for a
  // multi-day repeat) rather than the first one.
  let ev = base;
  if (occurrence && base.repeat) {
    const days = base.endDate && base.endDate > base.date ? Math.round((new Date(base.endDate + 'T00:00:00') - new Date(base.date + 'T00:00:00')) / 864e5) : 0;
    ev = { ...base, date: occurrence, endDate: days ? window.EhDates.addDays(occurrence, days) : null };
  }
  const multi = ev.endDate && ev.endDate !== ev.date;
  const days = multi ? Math.round((new Date(ev.endDate + 'T00:00:00') - new Date(ev.date + 'T00:00:00')) / 864e5) + 1 : 1;
  const rows = [
    ['When', multi ? `${fmtDay(ev.date)} – ${fmtDay(ev.endDate)} · ${days} days` : fmtDay(ev.date)],
    ['Repeats', ev.repeatText ? ev.repeatText.charAt(0).toUpperCase() + ev.repeatText.slice(1) + (ev.date !== base.date ? ` (since ${fmtDay(base.date)})` : '') : null],
    ['Skipped', ev.skipDates && ev.skipDates.length ? ev.skipDates.map(fmtDay).join(' · ') : null],
    ['Time', ev.time], ['Where', ev.location], ['Note', ev.note],
    ['Added by', `${ev.author} · ${fmtDate(ev.createdAt)}`],
  ].filter(([, v]) => v);
  $('#ev-title').textContent = ev.title;
  $('#ev-details').innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('');
  const linked = (base.entryIds || []).map((i) => entriesById.get(i)).filter(Boolean);
  $('#ev-links').innerHTML = linked.length
    ? '<div class="label">On the dashboard</div>' + linked.map((en) => `<button type="button" class="entry-link" data-goto-entry="${en.id}"><span>${esc(en.title)}</span></button>`).join('')
    : '';
  const sheet = $('#event-sheet');
  if (!sheet.open) sheet.showModal();
}
function onEventActivate(e) {
  if (e.type === 'keydown' && e.key !== 'Enter' && e.key !== ' ') return;
  const el = e.target.closest('[data-event-id]');
  if (!el) return;
  e.preventDefault();
  openEvent(el.dataset.eventId, el.dataset.occurrence);
}
for (const id of ['#calendar-grid', '#coming-up']) {
  $(id).addEventListener('click', onEventActivate);
  $(id).addEventListener('keydown', onEventActivate);
}
// --- dashboard <-> calendar -------------------------------------------------
function goTab(name) {
  if (location.hash !== '#' + name) history.replaceState(null, '', '#' + name);
  showTab(name);
}
// A chip on a card: open the calendar at that event's (next) date and show it.
function gotoEvent(id) {
  const ev = allEvents.find((x) => String(x.id) === String(id));
  if (!ev) return;
  let date = ev.date, occurrence;
  if (ev.repeat) {
    const today = window.EhDates.dayKey(new Date());
    const next = window.EhDates.expand([ev], today, window.EhDates.addDays(today, 800))[0];
    if (next) { date = next.date; occurrence = next.occurrence || next.date; }
  }
  const [y, m] = date.split('-').map(Number);
  calCursor = new Date(y, m - 1, 1);
  renderCalendar();
  goTab('calendar');
  window.scrollTo(0, 0);
  openEvent(ev.id, occurrence);
}
// A link in the event sheet: back to the dashboard, at that card.
function gotoEntry(id) {
  const card = document.getElementById(`entry-${id}`);
  $('#event-sheet').close();
  goTab('dashboard');
  if (!card) return;
  card.scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  card.classList.add('flash');
  setTimeout(() => card.classList.remove('flash'), 900);
}
$('#entries').addEventListener('click', (e) => { const b = e.target.closest('[data-goto-event]'); if (b) gotoEvent(b.dataset.gotoEvent); });
$('#ev-links').addEventListener('click', (e) => { const b = e.target.closest('[data-goto-entry]'); if (b) gotoEntry(b.dataset.gotoEntry); });

// Tap outside the sheet to close it.
$('#event-sheet').addEventListener('click', (e) => { if (e.target.id === 'event-sheet') e.target.close(); });
$('#cal-prev').addEventListener('click', () => { calCursor = new Date(calCursor.getFullYear(), calCursor.getMonth() - 1, 1); renderCalendar(); });
$('#cal-next').addEventListener('click', () => { calCursor = new Date(calCursor.getFullYear(), calCursor.getMonth() + 1, 1); renderCalendar(); });

// The dashboard waits for the calendar, so its cards can name their events.
const calendarReady = loadCalendar();
calendarReady.catch(() => { $('#coming-up').innerHTML = '<div class="empty">Could not load the calendar.</div>'; });
loadDashboard().catch(() => { $('#entries').innerHTML = '<div class="empty">Could not load the dashboard.</div>'; });
// Agents first, so badges and names are right on first paint.
loadAgents().finally(() => {
  loadActivity().catch(() => { $('#activity-feed').innerHTML = '<div class="empty">Could not load activity.</div>'; });
});
// Keep the feed fresh while the page is open.
setInterval(() => { if (!document.hidden) loadActivity().catch(() => {}); }, 30000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) loadActivity().catch(() => {}); });
