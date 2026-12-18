// The hub's house style: which entry type to use for what, and how html
// entries should look. Every agent sees this (MCP instructions, the add_entry
// tool, /llms.txt, the OpenAPI spec), so they all present things the same way
// without being told each time. Edit the rules here to change how agents
// write to the hub.
'use strict';

// Ordered: the first rule that fits wins.
const RULES = [
  ['Options, plans, itineraries, comparisons, research, anything with sections or several items that each have details', 'html'],
  ['Numbers across categories (spending by type, scores)', 'chart (kind bar)'],
  ['Numbers over time (prices, savings, weight)', 'chart (kind line)'],
  ['Rows that share the same columns (train times, bookings, prices)', 'table'],
  ['One headline number (days to go, total saved)', 'stat'],
  ['Things to tick off (packing, groceries)', 'list'],
  ['One thing someone has to do', 'task'],
  ['Money someone paid', 'expense'],
  ['A web page worth keeping', 'link'],
  ['A map, route, floor plan or diagram', 'svg'],
  ['A short message, one to three plain sentences', 'note'],
];

const HTML_STYLE = [
  'Mobile first: it is read on phones about 340px wide. No fixed widths over 320px; stack columns with display:grid; grid-template-columns:repeat(auto-fit,minmax(220px,1fr)).',
  'Match the hub: system font (-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif), text #37352f, muted #787774, borders 1px solid #e9e9e8, radius 6px, soft fills #f7f7f5.',
  'Lead with the answer or recommendation, then the details. Bold the facts people act on: dates, times, prices, places.',
  'Inline CSS only, no scripts, no external images or fonts (they will not load).',
];

const ALSO = [
  'Anything with a date also goes on the calendar (add_event; multi-day trips get one event with endDate, not one per day).',
  'Link the dashboard and the calendar, always, without being asked: an entry about something dated (a plan, booking, ticket, itinerary, checklist for a trip) links its event(s) with eventIds, and an event that has more detail than fits its note gets that detail as an entry, linked. New on both? add_entry with event does it in one call. Adding to something already there? link with update_entry eventIds or update_event entryIds instead of making a copy.',
  'Something that happens regularly (weekly climbing, a monthly dinner, a birthday or anniversary) is one event with repeat, never a separate event per date. To skip one date, update it with skipDate; to change just one date, skip it and add a one-off event that day.',
  'Calendar event titles start with one emoji that fits, then the title: "✈️ Fly to Seoul — KE644", "🚄 KTX 103 — Seoul to Busan", "🎄 Christmas dinner", "🧗 Climbing + dinner". One emoji, not several.',
  'Changing something already on the hub? Update that entry instead of adding a second one.',
  'When in doubt between note and html, choose html.',
];

const rulesText = RULES.map(([what, type]) => `${what} -> ${type}`);

// Plain-text version for MCP instructions and /llms.txt.
const GUIDE_TEXT = [
  'Choosing an entry type (be opinionated: use the richest type that fits, not a note by default):',
  ...rulesText.map((r) => `- ${r}`),
  '',
  'html entries:',
  ...HTML_STYLE.map((r) => `- ${r}`),
  '',
  ...ALSO.map((r) => `- ${r}`),
].join('\n');

// One line for tool and API descriptions.
const GUIDE_SHORT = 'Richest type that fits: details, options, plans -> html (mobile-first, inline CSS, no scripts); '
  + 'numbers -> chart; same-shaped rows -> table; one number -> stat; checklist -> list; '
  + 'note only for 1-3 sentences. Dated things also go on the calendar (emoji first), linked: eventIds, or event for both.';

// Is this note or task body really structured content that should be html?
// Returns a hint for the agent, or null.
function suggestType(type, body) {
  if (type !== 'note' && type !== 'task') return null;
  const text = String(body || '');
  const lines = text.split('\n').filter((l) => l.trim());
  const bullets = lines.filter((l) => /^\s*([-*•]|\d+[.)])\s+/.test(l)).length;
  const markdown = /(^|\n)\s*#{1,6}\s|\|\s*-{3,}|\*\*[^*]+\*\*/.test(text);
  if (text.length > 400 || lines.length >= 4 || bullets >= 3 || markdown) {
    return 'This looks like structured content. The hub\'s house style puts it in an html entry (or a list/table): '
      + 'add it with type "html" and delete this one, so it reads well on a phone.';
  }
  return null;
}

module.exports = { RULES, HTML_STYLE, ALSO, GUIDE_TEXT, GUIDE_SHORT, suggestType };
