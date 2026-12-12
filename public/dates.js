// Calendar date helpers, shared by the page (window.EhDates) and the tests
// (require). Event dates are plain "YYYY-MM-DD" strings meaning a day on the
// wall calendar, so everything here works in the viewer's LOCAL time zone.
// Never use toISOString() for a day: it converts to UTC, which shifts every
// day by one for anyone east of UTC (Singapore, Seoul) or west of it.
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.EhDates = api;
}(typeof self !== 'undefined' ? self : this, () => {
  'use strict';

  const pad = (n) => String(n).padStart(2, '0');

  // Local calendar day of a Date, as "YYYY-MM-DD".
  const dayKey = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

  // The cells of a Monday-first month grid: leading days from the previous
  // month, the month itself, trailing days to fill the last week.
  function monthCells(year, month) {
    const first = new Date(year, month, 1);
    const lead = (first.getDay() + 6) % 7; // Monday = 0
    const daysInMonth = new Date(year, month + 1, 0).getDate();
    const total = Math.ceil((lead + daysInMonth) / 7) * 7;
    const cells = [];
    for (let i = 0; i < total; i++) {
      const date = new Date(year, month, 1 - lead + i); // Date normalises overflow
      cells.push({ key: dayKey(date), day: date.getDate(), other: date.getMonth() !== month });
    }
    return cells;
  }

  // Events that fall on a day, counting multi-day events on every day they span.
  const eventsOn = (key, events) => events.filter((ev) => key >= ev.date && key <= (ev.endDate || ev.date));

  // Events that haven't finished yet as of `todayKey`, soonest first.
  const upcoming = (events, todayKey, limit = 20) => events
    .filter((ev) => (ev.endDate || ev.date) >= todayKey)
    .slice()
    .sort((a, b) => a.date.localeCompare(b.date))
    .slice(0, limit);

  // Split a grid's cells into weeks of seven.
  const weeks = (cells) => Array.from({ length: cells.length / 7 }, (_, i) => cells.slice(i * 7, i * 7 + 7));

  // Lay out one week's events as bars: each event that touches the week
  // becomes one segment covering its days in that week, placed in the first
  // lane (row) where it doesn't overlap another bar. Multi-day events are one
  // bar, not a label repeated in every day.
  //   week: 7 cells from monthCells; events: [{date, endDate?, ...}]
  //   -> { lanes, segments: [{ event, start, span, lane, fromBefore, toAfter }] }
  //      start is the 0-based weekday column; fromBefore / toAfter say the
  //      event carries on from the previous week / into the next one.
  function weekSegments(week, events) {
    const first = week[0].key;
    const last = week[6].key;
    const segs = [];
    for (const event of events) {
      const s = event.date;
      const e = event.endDate && event.endDate > event.date ? event.endDate : event.date;
      if (e < first || s > last) continue;
      const start = s < first ? 0 : week.findIndex((c) => c.key === s);
      const end = e > last ? 6 : week.findIndex((c) => c.key === e);
      segs.push({ event, start, span: end - start + 1, fromBefore: s < first, toAfter: e > last });
    }
    // Longest bars first, then earliest, so long trips sit on top and stay put.
    segs.sort((a, b) => b.span - a.span || a.start - b.start || a.event.date.localeCompare(b.event.date));
    const used = []; // used[lane] = array of 7 booleans
    for (const seg of segs) {
      let lane = 0;
      for (;; lane++) {
        used[lane] = used[lane] || Array(7).fill(false);
        let free = true;
        for (let c = seg.start; c < seg.start + seg.span; c++) if (used[lane][c]) { free = false; break; }
        if (free) break;
      }
      for (let c = seg.start; c < seg.start + seg.span; c++) used[lane][c] = true;
      seg.lane = lane;
    }
    segs.sort((a, b) => a.lane - b.lane || a.start - b.start);
    return { lanes: used.length, segments: segs };
  }

  return { dayKey, monthCells, eventsOn, upcoming, weeks, weekSegments };
}));
