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

  // --- repeating events -------------------------------------------------
  // An event can repeat: { every: "day" | "week" | "month" | "year",
  //   interval?: 1-99 (every 2 weeks...), on?: ["mon","thu"] (weeks only;
  //   default the start date's weekday), until?: "YYYY-MM-DD", count?: 1-1000 }
  // plus skipDates: dates left out. Occurrences are worked out on read, never
  // stored, so changing the rule changes every date at once. A monthly event
  // on the 31st falls on the last day of shorter months; a yearly one on
  // 29 February falls on the 28th outside leap years.
  const EVERY = ['day', 'week', 'month', 'year'];
  const WEEKDAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']; // Monday = 0
  const SHORTHAND = { daily: 'day', weekly: 'week', fortnightly: 'week', monthly: 'month', yearly: 'year', annually: 'year' };
  const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;
  const parse = (key) => { const [y, m, d] = key.split('-').map(Number); return new Date(y, m - 1, d, 12); };
  const addDays = (key, n) => { const d = parse(key); d.setDate(d.getDate() + n); return dayKey(d); };
  const daysBetween = (a, b) => Math.round((parse(b) - parse(a)) / 864e5);
  const weekdayIndex = (key) => (parse(key).getDay() + 6) % 7;
  function addMonths(key, n) {
    const [y, m, d] = key.split('-').map(Number);
    const first = new Date(y, m - 1 + n, 1, 12);
    const last = new Date(first.getFullYear(), first.getMonth() + 1, 0, 12).getDate();
    first.setDate(Math.min(d, last));
    return dayKey(first);
  }

  // Check and tidy a repeat rule. Returns { repeat } or { error }.
  // repeat may be null / "" (no repeat) or a shorthand like "weekly".
  function checkRepeat(raw, startKey) {
    if (raw === null || raw === undefined || raw === '' || raw === false) return { repeat: null };
    let r = raw;
    if (typeof r === 'string') {
      const every = SHORTHAND[r.toLowerCase()] || (EVERY.includes(r.toLowerCase()) ? r.toLowerCase() : null);
      if (!every) return { error: 'repeat must be an object like {"every":"week"} or one of daily, weekly, fortnightly, monthly, yearly' };
      r = { every, ...(r.toLowerCase() === 'fortnightly' ? { interval: 2 } : {}) };
    }
    if (typeof r !== 'object' || Array.isArray(r)) return { error: 'repeat must be an object like {"every":"week","on":["tue"]}' };
    const extra = Object.keys(r).filter((k) => !['every', 'interval', 'on', 'until', 'count'].includes(k));
    if (extra.length) return { error: `repeat does not take ${extra.join(', ')}; use every, interval, on, until, count` };
    const every = String(r.every || '').toLowerCase().replace(/s$/, '');
    if (!EVERY.includes(every)) return { error: 'repeat.every must be day, week, month or year' };
    const out = { every };
    if (r.interval !== undefined && r.interval !== null && r.interval !== 1) {
      if (!Number.isInteger(r.interval) || r.interval < 1 || r.interval > 99) return { error: 'repeat.interval must be a whole number from 1 to 99' };
      out.interval = r.interval;
    }
    if (r.on !== undefined && r.on !== null) {
      if (every !== 'week') return { error: 'repeat.on is only for weekly repeats' };
      const list = Array.isArray(r.on) ? r.on : [r.on];
      const days = [];
      for (const d of list) {
        const i = WEEKDAYS.indexOf(String(d).toLowerCase().slice(0, 3));
        if (i < 0) return { error: 'repeat.on takes weekdays: mon, tue, wed, thu, fri, sat, sun' };
        if (!days.includes(i)) days.push(i);
      }
      if (!days.length) return { error: 'repeat.on needs at least one weekday' };
      days.sort((a, b) => a - b);
      if (!(startKey && days.length === 1 && days[0] === weekdayIndex(startKey))) out.on = days.map((i) => WEEKDAYS[i]);
    }
    if (r.until !== undefined && r.until !== null && r.until !== '') {
      if (!DATE_RE.test(String(r.until))) return { error: 'repeat.until must be YYYY-MM-DD' };
      if (startKey && r.until < startKey) return { error: 'repeat.until is before the event starts' };
      out.until = r.until;
    }
    if (r.count !== undefined && r.count !== null) {
      if (!Number.isInteger(r.count) || r.count < 1 || r.count > 1000) return { error: 'repeat.count must be a whole number from 1 to 1000' };
      out.count = r.count;
    }
    return { repeat: out };
  }

  // Every start date of a repeating event, in order, from its first date.
  // Calls visit(dateKey) for each; stops when visit returns false.
  function eachStart(event, visit) {
    const r = event.repeat;
    if (!r) { visit(event.date); return; }
    const n = r.interval || 1;
    let made = 0;
    const emit = (key) => {
      if (r.until && key > r.until) return false;
      if (r.count && made >= r.count) return false;
      made++;
      return visit(key) !== false;
    };
    for (let k = 0; k < 100000; k++) {
      if (r.every === 'day') { if (!emit(addDays(event.date, k * n))) return; }
      else if (r.every === 'week') {
        const weekStart = addDays(event.date, -weekdayIndex(event.date) + k * n * 7);
        const days = r.on ? r.on.map((d) => WEEKDAYS.indexOf(d)) : [weekdayIndex(event.date)];
        for (const i of days) {
          const key = addDays(weekStart, i);
          if (key < event.date) continue;
          if (!emit(key)) return;
        }
      } else if (r.every === 'month') { if (!emit(addMonths(event.date, k * n))) return; }
      else if (!emit(addMonths(event.date, k * n * 12))) return;
    }
  }

  // Occurrences of one event that touch [fromKey, toKey]: [{ date, endDate }].
  // Skipped dates are left out. A non-repeating event is its own occurrence.
  function occurrences(event, fromKey, toKey, limit = 2000) {
    const span = event.endDate && event.endDate > event.date ? daysBetween(event.date, event.endDate) : 0;
    const skip = new Set(event.skipDates || []);
    const out = [];
    eachStart(event, (key) => {
      if (key > toKey || out.length >= limit) return false;
      const end = span ? addDays(key, span) : key;
      if (end >= fromKey && !skip.has(key)) out.push({ date: key, endDate: span ? end : null });
      return true;
    });
    return out;
  }

  // Turn a list of events into one item per occurrence within the range, so
  // the calendar code can treat repeats like any other event. Each copy keeps
  // the event's id; occurrence says which date it is.
  function expand(events, fromKey, toKey) {
    const out = [];
    for (const ev of events) {
      if (!ev.repeat) { out.push(ev); continue; }
      for (const o of occurrences(ev, fromKey, toKey)) out.push({ ...ev, date: o.date, endDate: o.endDate, occurrence: o.date });
    }
    return out.sort((a, b) => a.date.localeCompare(b.date));
  }

  // "every week on Tue", "every 2 months until 30 Jun 2027", "every year, 5 times"
  const DAY_NAMES = { mon: 'Mon', tue: 'Tue', wed: 'Wed', thu: 'Thu', fri: 'Fri', sat: 'Sat', sun: 'Sun' };
  function describeRepeat(r, startKey) {
    if (!r) return '';
    const n = r.interval || 1;
    let s = n === 1 ? `every ${r.every}` : `every ${n} ${r.every}s`;
    if (r.every === 'week') {
      const on = r.on || (startKey ? [WEEKDAYS[weekdayIndex(startKey)]] : []);
      if (on.length) s += ' on ' + on.map((d) => DAY_NAMES[d]).join(', ').replace(/, ([^,]*)$/, ' and $1');
    }
    if (r.until) s += ` until ${r.until}`;
    if (r.count) s += `, ${r.count} times`;
    return s;
  }

  return { dayKey, monthCells, eventsOn, upcoming, weeks, weekSegments, checkRepeat, occurrences, expand, describeRepeat, addDays };
}));
