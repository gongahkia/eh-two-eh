// Calendar dates: every day must land in its own cell in every time zone.
// The original page keyed cells with toISOString() (UTC), which put each
// event one day late for viewers in Singapore or Seoul.
'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { dayKey, monthCells, eventsOn, upcoming, weeks, weekSegments } = require('../public/dates.js');

const ZONES = ['Asia/Singapore', 'Asia/Seoul', 'UTC', 'America/Los_Angeles', 'Europe/London', 'Pacific/Kiritimati', 'Pacific/Pago_Pago'];

// Node re-reads TZ when it changes, so one process can test many zones.
function inZone(tz, fn) {
  const prev = process.env.TZ;
  process.env.TZ = tz;
  try { return fn(); } finally { if (prev === undefined) delete process.env.TZ; else process.env.TZ = prev; }
}

const nextDay = (key) => {
  const [y, m, d] = key.split('-').map(Number);
  const t = new Date(Date.UTC(y, m - 1, d + 1));
  return t.toISOString().slice(0, 10); // safe here: pure UTC arithmetic on a UTC date
};

test('dayKey is the local calendar day in every zone', () => {
  for (const tz of ZONES) {
    inZone(tz, () => {
      assert.equal(dayKey(new Date(2026, 11, 13)), '2026-12-13', tz);
      assert.equal(dayKey(new Date(2026, 11, 13, 0, 0, 1)), '2026-12-13', `${tz} just after midnight`);
      assert.equal(dayKey(new Date(2026, 11, 13, 23, 59, 59)), '2026-12-13', `${tz} just before midnight`);
      assert.equal(dayKey(new Date(2027, 0, 1)), '2027-01-01', `${tz} new year`);
    });
  }
});

test('December 2026 grid: Monday-first, right days in the right cells', () => {
  for (const tz of ZONES) {
    inZone(tz, () => {
      const cells = monthCells(2026, 11);
      assert.equal(cells.length, 35, tz); // 1 Dec 2026 is a Tuesday: 1 lead day + 31 + 3 trailing
      assert.deepEqual(cells[0], { key: '2026-11-30', day: 30, other: true }, tz);
      assert.deepEqual(cells[1], { key: '2026-12-01', day: 1, other: false }, tz);
      assert.deepEqual(cells[13], { key: '2026-12-13', day: 13, other: false }, tz);
      assert.deepEqual(cells[34], { key: '2027-01-03', day: 3, other: true }, tz);
    });
  }
});

test('every cell label matches its key, and keys run day by day with no gaps or repeats', () => {
  for (const tz of ZONES) {
    inZone(tz, () => {
      for (let year = 2026; year <= 2027; year++) {
        for (let month = 0; month < 12; month++) {
          const cells = monthCells(year, month);
          assert.equal(cells.length % 7, 0);
          assert.ok(cells.length >= 28 && cells.length <= 42);
          // Monday-first: the first cell is always a Monday.
          const [y0, m0, d0] = cells[0].key.split('-').map(Number);
          assert.equal(new Date(Date.UTC(y0, m0 - 1, d0)).getUTCDay(), 1, `${tz} ${year}-${month + 1} starts on a Monday`);
          for (let i = 0; i < cells.length; i++) {
            assert.equal(Number(cells[i].key.slice(8)), cells[i].day, `${tz} ${cells[i].key}`);
            assert.equal(cells[i].other, Number(cells[i].key.slice(5, 7)) !== month + 1);
            if (i) assert.equal(cells[i].key, nextDay(cells[i - 1].key), `${tz} ${year}-${month + 1} cell ${i}`);
          }
          assert.equal(cells.filter((c) => !c.other).length, new Date(year, month + 1, 0).getDate());
        }
      }
    });
  }
});

test('daylight-saving changes do not skip or repeat a day', () => {
  // US clocks change 8 Mar and 1 Nov 2026; UK 29 Mar and 25 Oct 2026.
  for (const [tz, month] of [['America/Los_Angeles', 2], ['America/Los_Angeles', 10], ['Europe/London', 2], ['Europe/London', 9]]) {
    inZone(tz, () => {
      const keys = monthCells(2026, month).map((c) => c.key);
      assert.equal(new Set(keys).size, keys.length, `${tz} month ${month + 1}`);
    });
  }
});

test('events land on their own day, and multi-day events on every day they span', () => {
  const events = [
    { id: 1, title: 'Christmas celebration', date: '2026-12-13', endDate: null },
    { id: 4, title: 'In Seoul', date: '2026-12-21', endDate: '2027-01-10' },
    { id: 5, title: 'Busan trip', date: '2026-12-25', endDate: '2026-12-27' },
  ];
  for (const tz of ZONES) {
    inZone(tz, () => {
      const byKey = Object.fromEntries(monthCells(2026, 11).map((c) => [c.key, eventsOn(c.key, events).map((e) => e.id)]));
      assert.deepEqual(byKey['2026-12-12'], [], tz);
      assert.deepEqual(byKey['2026-12-13'], [1], tz);
      assert.deepEqual(byKey['2026-12-14'], [], tz);
      assert.deepEqual(byKey['2026-12-20'], [], tz);
      assert.deepEqual(byKey['2026-12-21'], [4], tz);
      assert.deepEqual(byKey['2026-12-25'], [4, 5], tz);
      assert.deepEqual(byKey['2026-12-27'], [4, 5], tz);
      assert.deepEqual(byKey['2026-12-28'], [4], tz);
      assert.deepEqual(byKey['2027-01-03'], [4], tz); // trailing cell of the December grid
    });
  }
});

test('upcoming keeps unfinished events, soonest first, and does not reorder the input', () => {
  const events = [
    { id: 'b', date: '2026-12-25', endDate: '2026-12-27' },
    { id: 'past', date: '2026-12-01', endDate: null },
    { id: 'ongoing', date: '2026-12-10', endDate: '2026-12-20' },
    { id: 'today', date: '2026-12-13', endDate: null },
  ];
  const before = events.map((e) => e.id);
  assert.deepEqual(upcoming(events, '2026-12-13').map((e) => e.id), ['ongoing', 'today', 'b']);
  assert.deepEqual(events.map((e) => e.id), before);
  assert.deepEqual(upcoming(events, '2026-12-13', 1).map((e) => e.id), ['ongoing']);
});

test('the page uses these helpers and never keys a day off UTC', () => {
  const html = fs.readFileSync(path.join(__dirname, '..', 'public', 'index.html'), 'utf8');
  assert.ok(html.indexOf('/dates.js') > -1 && html.indexOf('/dates.js') < html.indexOf('/app.js'), 'dates.js must load before app.js');
  const app = fs.readFileSync(path.join(__dirname, '..', 'public', 'app.js'), 'utf8');
  assert.doesNotMatch(app, /toISOString/, 'app.js must not use toISOString for calendar days');
  assert.match(app, /window\.EhDates/);
});

// The real December 2026 calendar: a three-week trip with a trip inside it.
const DEC = [
  { id: 1, title: 'Christmas celebration', date: '2026-12-13' },
  { id: 2, title: 'In Seoul', date: '2026-12-21', endDate: '2027-01-10' },
  { id: 3, title: 'Busan trip', date: '2026-12-25', endDate: '2026-12-27' },
  { id: 4, title: 'Fly home', date: '2027-01-10' },
];
const brief = ({ segments }) => segments.map((s) => `${s.event.id}@${s.start}+${s.span}L${s.lane}${s.fromBefore ? '<' : ''}${s.toAfter ? '>' : ''}`);

test('weeks splits a month grid into rows of seven', () => {
  const ws = weeks(monthCells(2026, 11));
  assert.ok(ws.length >= 5);
  for (const w of ws) assert.equal(w.length, 7);
  assert.equal(ws[0][0].key, '2026-11-30');
});

test('a multi-day event is one bar per week it touches', () => {
  const ws = weeks(monthCells(2026, 11)); // Mon 30 Nov .. Sun 3 Jan
  const w = (k) => ws.find((wk) => wk.some((c) => c.key === k));
  assert.deepEqual(brief(weekSegments(w('2026-12-13'), DEC)), ['1@6+1L0']);
  // Mon 21 – Sun 27: Seoul fills the week and carries on; Busan sits under it, Fri–Sun.
  assert.deepEqual(brief(weekSegments(w('2026-12-21'), DEC)), ['2@0+7L0>', '3@4+3L1']);
  // Mon 28 – Sun 3 Jan: Seoul carries in and out.
  assert.deepEqual(brief(weekSegments(w('2026-12-28'), DEC)), ['2@0+7L0<>']);
  // The week Seoul ends: it stops on Sunday 10 Jan, with the flight beside it on a new lane.
  const jan = weeks(monthCells(2027, 0));
  const last = jan.find((wk) => wk.some((c) => c.key === '2027-01-10'));
  assert.deepEqual(brief(weekSegments(last, DEC)), ['2@0+7L0<', '4@6+1L1']);
});

test('bars that do not overlap share a lane; empty weeks have none', () => {
  const ws = weeks(monthCells(2026, 11));
  const week = ws.find((wk) => wk.some((c) => c.key === '2026-12-14'));
  const evs = [
    { id: 'a', title: 'A', date: '2026-12-14', endDate: '2026-12-15' },
    { id: 'b', title: 'B', date: '2026-12-17', endDate: '2026-12-18' },
    { id: 'c', title: 'C', date: '2026-12-15' },
  ];
  const r = weekSegments(week, evs);
  assert.equal(r.lanes, 2);
  assert.deepEqual(brief(r), ['a@0+2L0', 'b@3+2L0', 'c@1+1L1']);
  assert.deepEqual(weekSegments(ws[0], []), { lanes: 0, segments: [] });
});

test('an end date before the start is treated as one day', () => {
  const ws = weeks(monthCells(2026, 11));
  const week = ws.find((wk) => wk.some((c) => c.key === '2026-12-16'));
  assert.deepEqual(brief(weekSegments(week, [{ id: 'x', date: '2026-12-16', endDate: '2026-12-10' }])), ['x@2+1L0']);
});
