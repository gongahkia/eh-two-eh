// Page layout guards. The suite has no browser, so these check the CSS rules
// that matter rather than measuring pixels. Each one is a bug that shipped:
// a long event title widened its calendar column and pushed the grid off
// the right edge of the page.
'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (f) => fs.readFileSync(path.join(__dirname, '..', 'public', f), 'utf8');
const css = read('styles.css');
const app = read('app.js');

// The declarations of one CSS rule, e.g. rule('.cal-ev').
function rule(selector) {
  const re = new RegExp(`(^|\\n)\\s*${selector.replace(/[.#]/g, '\\$&')}\\s*\\{([^}]*)\\}`);
  const m = css.match(re);
  assert.ok(m, `no CSS rule for ${selector}`);
  return m[2];
}

test('calendar columns are equal width whatever the titles', () => {
  // A plain 1fr column cannot shrink below its content; minmax(0, 1fr) can.
  assert.match(rule('.cal-dow, .cal-week'), /grid-template-columns:\s*repeat\(7,\s*minmax\(0,\s*1fr\)\)/);
  assert.match(rule('.cal-cell'), /min-width:\s*0/);
});

test('event titles wrap and clamp instead of forcing their column wider', () => {
  const ev = rule('.cal-ev');
  assert.doesNotMatch(ev, /white-space:\s*nowrap/);
  assert.match(ev, /overflow-wrap:\s*anywhere/);
  assert.match(ev, /-webkit-line-clamp:\s*2/);
  assert.match(ev, /overflow:\s*hidden/);
});

test('clamped titles keep the full text in a tooltip', () => {
  assert.match(app, /title="\$\{esc\(event\.title\)\} · \$\{esc\(when\)\}"/);
});

test('narrow screens get a compact calendar', () => {
  assert.match(css, /@media \(max-width: 560px\)[\s\S]*\.cal-cell[\s\S]*\.cal-ev/);
});

test('multi-day events are drawn as one bar per week, not one label per day', () => {
  assert.match(app, /weekSegments\(week, shown\)/);
  assert.match(app, /const shown = expand\(allEvents, cells\[0\]\.key, cells\[cells\.length - 1\]\.key\)/);
  assert.match(app, /grid-column: \$\{start \+ 1\} \/ span \$\{span\}/);
  assert.doesNotMatch(app, /eventsOn\(key, allEvents\)/);
  assert.match(css, /\.cal-cell \{[^}]*grid-row: 1 \/ -1/);
});

test('audio, video and PDFs get players in the dashboard', () => {
  assert.match(app, /<audio class="file-media" controls/);
  assert.match(app, /<video class="file-media" controls playsinline/);
  assert.match(app, /<iframe class="file-pdf"/);
});

const html = read('index.html');

test('phones get a bottom tab bar with icons; desktop keeps the top tabs', () => {
  assert.match(css, /\.tabs svg \{ display: none; \}/);
  const phone = css.slice(css.lastIndexOf('@media (max-width: 560px)'));
  assert.match(phone, /\.tabs \{[^}]*position: fixed;[^}]*bottom: 0/);
  assert.match(phone, /env\(safe-area-inset-bottom\)/);
  assert.match(phone, /\.tabs svg \{ display: block;/);
  assert.match(html, /viewport-fit=cover/);
  assert.equal((html.match(/<button data-tab="\w+"[^>]*><svg/g) || []).length, 4);
});

test('the open tab survives a reload', () => {
  assert.match(app, /showTab\(location\.hash\.slice\(1\) \|\| 'dashboard'\)/);
});

test('tapping an event opens its details', () => {
  assert.match(html, /<dialog id="event-sheet"/);
  assert.match(app, /function openEvent\(id, occurrence\)/);
  assert.match(app, /openEvent\(el\.dataset\.eventId, el\.dataset\.occurrence\)/);
  assert.match(app, /\['#calendar-grid', '#coming-up'\]/);
  assert.match(app, /class="cal-event" role="button" tabindex="0" data-event-id=/);
  assert.match(app, /role="button" tabindex="0" title=/);
});

test('CSV files preview as a table, other text formats as text', () => {
  assert.match(app, /const TEXT_PREVIEW = \/\^\(text\\\/plain\|text\\\/csv\|text\\\/markdown\|application\\\/json\)\$\/i;/);
  assert.match(app, /function parseCsv/);
  assert.match(app, /<pre>\$\{esc\(text/);
});
