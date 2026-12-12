// eh-two-eh frontend — read-only. All data comes from the API (session cookie auth).
// No forms, no edit controls: only agents write, via the API.
'use strict';

const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmtDate = (iso) => new Date(iso).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit' });
const fmtMoney = (n, c) => `${c} ${Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(`${path} -> ${r.status}`);
  return r.json();
}

// --- dashboard ------------------------------------------------------------
function renderEntry(e) {
  const d = document.createElement('div');
  d.className = 'entry';
  let inner = `<h3>${esc(e.title)}</h3>`;
  switch (e.type) {
    case 'note':
    case 'task':
      if (e.body) inner += `<p>${esc(e.body)}</p>`;
      if (e.type === 'task') inner += `<p class="muted">${e.done ? 'Done' : 'To do'}</p>`;
      break;
    case 'link':
      inner += `<p><a href="${esc(e.url)}" target="_blank" rel="noopener">${esc(e.url)}</a></p>`;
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
      frame.srcdoc = e.body || '';
      frame.addEventListener('load', () => {
        try {
          const h = frame.contentDocument.documentElement.scrollHeight;
          if (h) frame.style.height = Math.min(h, 1200) + 'px';
        } catch (_) { /* leave the default height */ }
      });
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
  const preview = d.querySelector('.file-text');
  if (preview) loadTextPreview(preview, e.file.size);
  return d;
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

async function loadDashboard() {
  const { entries, expenseSummary } = await api('/api/dashboard');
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

// --- calendar -------------------------------------------------------------
let calCursor = new Date();
let allEvents = [];
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

function renderCalendar() {
  const y = calCursor.getFullYear(), m = calCursor.getMonth();
  $('#cal-title').textContent = `${MONTHS[m]} ${y}`;
  const { dayKey, monthCells, weeks, weekSegments, upcoming: upcomingFrom } = window.EhDates;
  const todayKey = dayKey(new Date());
  const grid = $('#calendar-grid');
  // Weekday header, then one row per week. In each week the day cells fill
  // the background and every event is one bar across the days it covers.
  let html = '<div class="cal-dow">' + ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((d) => `<div>${d}</div>`).join('') + '</div>';
  for (const week of weeks(monthCells(y, m))) {
    const { lanes, segments } = weekSegments(week, allEvents);
    html += `<div class="cal-week" style="grid-template-rows: 24px repeat(${lanes}, auto) minmax(10px, 1fr)">`;
    week.forEach(({ key, day, other }, i) => {
      html += `<div class="cal-cell${other ? ' other' : ''}${key === todayKey ? ' today' : ''}" data-date="${key}" style="grid-column: ${i + 1}"><div class="day">${day}</div></div>`;
    });
    for (const { event, start, span, lane, fromBefore, toAfter } of segments) {
      const when = event.endDate && event.endDate !== event.date ? `${event.date} – ${event.endDate}` : event.date;
      html += `<div class="cal-ev${span > 1 || fromBefore || toAfter ? ' multi' : ''}${fromBefore ? ' from-before' : ''}${toAfter ? ' to-after' : ''}"`
        + ` style="grid-column: ${start + 1} / span ${span}; grid-row: ${lane + 2}"`
        + ` role="button" tabindex="0" title="${esc(event.title)} · ${esc(when)}" data-event-id="${esc(String(event.id))}">${esc(event.title)}</div>`;
    }
    html += '</div>';
  }
  grid.innerHTML = html;
  const upcoming = upcomingFrom(allEvents, todayKey);
  $('#coming-up').innerHTML = upcoming.length ? upcoming.map((ev) => `
    <div class="cal-event" role="button" tabindex="0" data-event-id="${esc(String(ev.id))}"><div>${esc(ev.title)}</div>
    <div class="date">${esc(ev.date)}${ev.endDate && ev.endDate !== ev.date ? ' – ' + esc(ev.endDate) : ''}${ev.time ? ' · ' + esc(ev.time) : ''}${ev.location ? ' · ' + esc(ev.location) : ''}</div>
    ${ev.note ? `<div>${esc(ev.note)}</div>` : ''}
    <div class="who">Added by ${esc(ev.author)} · ${fmtDate(ev.createdAt)}</div></div>`).join('')
    : '<div class="empty">No upcoming events.</div>';
}

async function loadCalendar() {
  const { events } = await api('/api/calendar');
  allEvents = events;
  renderCalendar();
}

// --- activity -------------------------------------------------------------
async function loadActivity() {
  const { activity } = await api('/api/activity');
  $('#activity-feed').innerHTML = activity.length ? activity.map((a) => `
    <div class="act-row"><div>${esc(a.actor)} — ${esc(a.description)}</div>
    <div class="when">${fmtDate(a.createdAt)}</div></div>`).join('')
    : '<div class="empty">No activity yet.</div>';
}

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

// --- event details --------------------------------------------------------
const fmtDay = (key) => new Date(key + 'T00:00:00').toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
function openEvent(id) {
  const ev = allEvents.find((x) => String(x.id) === String(id));
  if (!ev) return;
  const multi = ev.endDate && ev.endDate !== ev.date;
  const days = multi ? Math.round((new Date(ev.endDate + 'T00:00:00') - new Date(ev.date + 'T00:00:00')) / 864e5) + 1 : 1;
  const rows = [
    ['When', multi ? `${fmtDay(ev.date)} – ${fmtDay(ev.endDate)} · ${days} days` : fmtDay(ev.date)],
    ['Time', ev.time], ['Where', ev.location], ['Note', ev.note],
    ['Added by', `${ev.author} · ${fmtDate(ev.createdAt)}`],
  ].filter(([, v]) => v);
  $('#ev-title').textContent = ev.title;
  $('#ev-details').innerHTML = rows.map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join('');
  const sheet = $('#event-sheet');
  if (!sheet.open) sheet.showModal();
}
function onEventActivate(e) {
  if (e.type === 'keydown' && e.key !== 'Enter' && e.key !== ' ') return;
  const el = e.target.closest('[data-event-id]');
  if (!el) return;
  e.preventDefault();
  openEvent(el.dataset.eventId);
}
for (const id of ['#calendar-grid', '#coming-up']) {
  $(id).addEventListener('click', onEventActivate);
  $(id).addEventListener('keydown', onEventActivate);
}
// Tap outside the sheet to close it.
$('#event-sheet').addEventListener('click', (e) => { if (e.target.id === 'event-sheet') e.target.close(); });
$('#cal-prev').addEventListener('click', () => { calCursor = new Date(calCursor.getFullYear(), calCursor.getMonth() - 1, 1); renderCalendar(); });
$('#cal-next').addEventListener('click', () => { calCursor = new Date(calCursor.getFullYear(), calCursor.getMonth() + 1, 1); renderCalendar(); });

loadDashboard().catch(() => { $('#entries').innerHTML = '<div class="empty">Could not load the dashboard.</div>'; });
loadCalendar().catch(() => { $('#coming-up').innerHTML = '<div class="empty">Could not load the calendar.</div>'; });
loadActivity().catch(() => { $('#activity-feed').innerHTML = '<div class="empty">Could not load activity.</div>'; });
