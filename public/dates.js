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

  return { dayKey, monthCells, eventsOn, upcoming };
}));
