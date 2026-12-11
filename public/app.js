// eh-two-eh frontend — read-only. All data comes from the API (session cookie auth).
// No forms, no edit controls: only the two Muse agents write, via the API.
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
        else if (f.mimeType === 'application/pdf') inner += `<iframe src="${esc(f.url)}" style="width:100%;height:480px;border:1px solid #efefed;border-radius:4px"></iframe>`;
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
  return d;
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
  const first = new Date(y, m, 1);
  const startDay = (first.getDay() + 6) % 7; // Monday-first
  const daysInMonth = new Date(y, m + 1, 0).getDate();
  const today = new Date();
  const grid = $('#calendar-grid');
  grid.innerHTML = '';
  const cells = [];
  for (let i = 0; i < startDay; i++) {
    const d = new Date(y, m, 1 - (startDay - i));
    cells.push({ date: d, other: true });
  }
  for (let d = 1; d <= daysInMonth; d++) cells.push({ date: new Date(y, m, d), other: false });
  while (cells.length % 7) {
    const last = cells[cells.length - 1].date;
    cells.push({ date: new Date(last.getFullYear(), last.getMonth(), last.getDate() + 1), other: true });
  }
  for (const { date, other } of cells) {
    const key = date.toISOString().slice(0, 10);
    const evs = allEvents.filter((ev) => {
      const start = ev.date, end = ev.endDate || ev.date;
      return key >= start && key <= end;
    });
    const cell = document.createElement('div');
    cell.className = 'cal-cell' + (other ? ' other' : '') + (key === today.toISOString().slice(0, 10) ? ' today' : '');
    cell.innerHTML = `<div class="day">${date.getDate()}</div>` + evs.map((ev) => `<div class="cal-ev">${esc(ev.title)}</div>`).join('');
    grid.appendChild(cell);
  }
  const upcoming = allEvents
    .filter((ev) => (ev.endDate || ev.date) >= today.toISOString().slice(0, 10))
    .sort((a, b) => a.date.localeCompare(b.date)).slice(0, 20);
  $('#coming-up').innerHTML = upcoming.length ? upcoming.map((ev) => `
    <div class="cal-event"><div>${esc(ev.title)}</div>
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
document.querySelectorAll('.tabs button').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tabs button').forEach((b) => b.classList.toggle('active', b === btn));
    document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t.id === 'tab-' + btn.dataset.tab));
  });
});
$('#cal-prev').addEventListener('click', () => { calCursor = new Date(calCursor.getFullYear(), calCursor.getMonth() - 1, 1); renderCalendar(); });
$('#cal-next').addEventListener('click', () => { calCursor = new Date(calCursor.getFullYear(), calCursor.getMonth() + 1, 1); renderCalendar(); });

loadDashboard().catch(() => { $('#entries').innerHTML = '<div class="empty">Could not load the dashboard.</div>'; });
loadCalendar().catch(() => { $('#coming-up').innerHTML = '<div class="empty">Could not load the calendar.</div>'; });
loadActivity().catch(() => { $('#activity-feed').innerHTML = '<div class="empty">Could not load activity.</div>'; });
