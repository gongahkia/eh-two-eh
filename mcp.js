// MCP (Model Context Protocol) endpoint for eh-two-eh.
//
// Any MCP client — Claude (web, desktop, Code), ChatGPT connectors, Cursor,
// and so on — can read and write the hub through the same operations as the
// REST API. Implemented as a stateless Streamable HTTP server: every request
// is a plain POST of JSON-RPC, answered with plain JSON. No sessions, no SSE
// streams and no SDK, so each tool call is one HTTP request with nothing to
// set up or tear down.
//
// Auth (either works):
//   POST /mcp        with  Authorization: Bearer <API key>
//   POST /mcp/<key>  the key in the URL, for clients (e.g. chat apps) that
//                    only let you paste a connector URL. Treat that URL as
//                    a secret: anyone with it can read and write the hub.
'use strict';

const { GUIDE_TEXT, GUIDE_SHORT } = require('./guide');

const SUPPORTED_VERSIONS = ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05'];
const LATEST_VERSION = SUPPORTED_VERSIONS[0];
const MAX_BATCH = 50;
const MAX_INLINE_FILE = 5 * 1024 * 1024; // get_file returns bytes inline up to this size

const INSTRUCTIONS = `eh-two-eh is a shared hub for two people (partner-a and partner-b) and their AI agents. \
Humans only read the page; agents add, edit and delete through these tools.
- Start with get_overview: one call returns every entry, the calendar, the expense summary and recent activity. \
Check it before adding, so you do not duplicate what another agent already saved.
- Your user does not need to name the entry type: follow the house style below.
- Always pass author on writes: a short id for who you are, "<person>-<agent>", e.g. partner-a-claude, \
partner-b-chatgpt, partner-a-muse. Use the same id every time. With your own agent key the hub fills it in for you.
- Expenses: paidBy is the person who paid (partner-a or partner-b), not the agent.
- The dashboard and calendar are linked: an entry about something dated carries eventIds, an event with details carries entryIds, \
and the page opens one from the other. Link them every time, without being asked (see the house style below).
- Doing several things at once? Use batch: many operations in one call.
- When your user comes back, call get_changes first: with your own agent key it returns what others changed since you last \
told your user, so you don't have to remember. Tell your user about it, then call mark_changes_seen with the cursor. \
Until you do, the same changes come back, so nothing is missed if a conversation ends early.
- Hand work to someone with assignedTo; what is waiting for you shows in get_overview under forYou.
- Retrying a create after a timeout? Send the same idempotencyKey and you won't save it twice. \
Editing something another agent may also edit? Send ifVersion so you never overwrite their change.
- Deletes go to a 30-day trash (get_trash, restore_entry, restore_event).
- Entries come back in dashboard order: pinned first. Pin (pin_entry) or reorder (reorder_entries) only when your user asks: \
the people can't change the page themselves, so they ask you.
- Monthly clear-out: when get_overview or get_changes carries housekeeping, ask your user once whether to clear the calendar events \
that ended before this month, then call decide_monthly_cleanup with their answer. Only one user is asked each month: if you see it, it is yours to ask. \
Never clear without asking. get_storage shows how much space the hub uses, if your user asks.

${GUIDE_TEXT}`;

// --- tool schemas ---------------------------------------------------------
const author = { type: 'string', description: 'Who is writing: "<person>-<agent>", e.g. partner-a-claude, partner-b-muse. With your own agent key this is filled in for you.' };
const ifVersion = { type: 'integer', description: 'Optional: the version you last read. The change only applies if nobody else changed it since; otherwise you get the current one back.' };
const idempotencyKey = { type: 'string', description: 'Optional: any unique string for this write. If you retry with the same key, you get the first result back instead of a duplicate.' };
const repeat = {
  type: ['object', 'null'],
  description: 'Optional: make it repeat. {"every":"week"} (on the start date\'s weekday), {"every":"week","on":["tue","fri"]}, {"every":"week","interval":2}, '
    + '{"every":"month"}, {"every":"year"} (birthdays, anniversaries); add "until":"YYYY-MM-DD" or "count":10 to stop. null removes the repeat.',
  properties: {
    every: { type: 'string', enum: ['day', 'week', 'month', 'year'] },
    interval: { type: 'integer', description: 'Every N days/weeks/months/years (default 1).' },
    on: { type: 'array', items: { type: 'string', enum: ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] }, description: 'Weekly only.' },
    until: { type: 'string', description: 'YYYY-MM-DD, last possible date.' },
    count: { type: 'integer', description: 'Stop after this many times.' },
  },
};
const assignedTo = { type: 'string', description: 'Optional: who this is for, a person or agent id (e.g. partner-b, partner-b-muse). It shows in their get_overview under forYou.' };
const id = { type: 'integer', description: 'Id from get_overview / get_dashboard.' };
const eventIds = { type: 'array', items: { type: 'integer' }, description: 'Calendar event ids this entry is about (from get_calendar). The card then opens the event, and the event shows this entry. On update it replaces the whole list; [] unlinks.' };
const entryIds = { type: 'array', items: { type: 'integer' }, description: 'Dashboard entry ids with the details of this event (from get_dashboard). The event then opens them, and their cards open it. On update it replaces the whole list; [] unlinks.' };
const newEvent = {
  type: 'object',
  description: 'Optional: also put it on the calendar in the same call. Adds this event (title defaults to the entry title; start it with one emoji) and links the two.',
  properties: {
    title: { type: 'string' }, date: { type: 'string', description: 'YYYY-MM-DD' }, endDate: { type: 'string', description: 'YYYY-MM-DD, for multi-day events.' },
    time: { type: 'string' }, location: { type: 'string' }, note: { type: 'string' }, repeat,
  },
  required: ['date'],
};
const entryFields = {
  title: { type: 'string' },
  body: { type: 'string', description: 'Text for note/task/link/stat caption; HTML for html; SVG markup for svg.' },
  url: { type: 'string', description: 'Required for link.' },
  items: { type: 'array', items: { type: 'string' }, description: 'For list: each string becomes a checkable item.' },
  done: { type: 'boolean', description: 'For task.' },
  amount: { type: 'number', description: 'For expense (> 0) or stat (the headline number).' },
  currency: { type: 'string', description: 'For expense, e.g. SGD, KRW.' },
  paidBy: { type: 'string', enum: ['partner-a', 'partner-b'], description: 'For expense: the person who paid.' },
  chart: {
    type: 'object',
    description: 'For chart.',
    properties: {
      kind: { type: 'string', enum: ['bar', 'line'] },
      unit: { type: 'string' },
      series: { type: 'array', items: { type: 'object', properties: { label: { type: 'string' }, value: { type: 'number' } }, required: ['label', 'value'] } },
    },
    required: ['kind', 'series'],
  },
  table: {
    type: 'object',
    description: 'For table.',
    properties: {
      columns: { type: 'array', items: { type: 'string' } },
      rows: { type: 'array', items: { type: 'array', items: { type: 'string' } } },
    },
    required: ['columns', 'rows'],
  },
};
const writeTypes = ['note', 'link', 'list', 'task', 'expense', 'html', 'svg', 'chart', 'table', 'stat'];

const READ = { readOnlyHint: true, openWorldHint: false };
const WRITE = { readOnlyHint: false, destructiveHint: false, openWorldHint: false };
const DELETE = { readOnlyHint: false, destructiveHint: true, idempotentHint: true, openWorldHint: false };

// Each tool: schema for tools/list, plus run(args, ctx) -> JSON-able result.
function buildTools(hub) {
  const tools = {
    get_overview: {
      description: 'Everything at once: all entries, the expense summary, all calendar events, recent activity, and a cursor for get_changes. With your own agent key it also lists what is waiting for you (forYou). Call this first.',
      inputSchema: { type: 'object', properties: { activityLimit: { type: 'integer', description: 'Recent activity rows (default 20, max 500).' } } },
      annotations: READ,
      run: (a, ctx) => hub.overview(a.activityLimit, ctx.who),
    },
    get_dashboard: {
      description: 'All dashboard entries plus the per-currency expense summary (who owes whom).',
      inputSchema: { type: 'object', properties: {} },
      annotations: READ,
      run: () => hub.dashboard(),
    },
    get_calendar: {
      description: 'All calendar events, each once (a repeating one carries its repeat rule). Pass from and to (YYYY-MM-DD) to also get occurrences: '
        + 'one item per date in that range with repeats worked out. Use that to answer "what is on next week?".',
      inputSchema: { type: 'object', properties: { from: { type: 'string', description: 'YYYY-MM-DD' }, to: { type: 'string', description: 'YYYY-MM-DD, at most 3 years after from' } } },
      annotations: READ,
      run: (a) => hub.calendar({ from: a.from, to: a.to }),
    },
    get_activity: {
      description: 'Who added, changed or deleted what, newest first.',
      inputSchema: { type: 'object', properties: { limit: { type: 'integer', description: 'Rows to return (default 50, max 500).' } } },
      annotations: READ,
      run: (a) => hub.activity(a.limit ?? 50),
    },
    add_entry: {
      description: `Add a dashboard entry; fill only the fields its type uses. House style: ${GUIDE_SHORT}`,
      inputSchema: {
        type: 'object',
        properties: { type: { type: 'string', enum: writeTypes }, ...entryFields, eventIds, event: newEvent, assignedTo, pinned: { type: 'boolean', description: 'Optional: pin it to the top of the dashboard. Only when your user asks.' }, author, idempotencyKey },
        required: ['type', 'title'],
      },
      annotations: WRITE,
      run: (a) => hub.createEntry(a),
    },
    update_entry: {
      description: 'Change an entry. Send only what changes. To tick one list item, send itemIndex (0-based) and itemDone; to finish a task, send done: true.',
      inputSchema: {
        type: 'object',
        properties: {
          id,
          ...entryFields,
          items: { type: 'array', items: { type: 'string' }, description: 'Replaces the whole list (all unchecked).' },
          itemIndex: { type: 'integer', description: '0-based list item to tick or untick.' },
          itemDone: { type: 'boolean' },
          eventIds,
          assignedTo: { ...assignedTo, description: 'Who this is for; empty string to unassign.' },
          ifVersion,
          author,
        },
        required: ['id'],
      },
      annotations: WRITE,
      run: ({ id: entryId, ...rest }) => hub.updateEntry(entryId, rest),
    },
    delete_entry: {
      description: 'Delete a dashboard entry. It goes to the trash for 30 days; restore_entry brings it back.',
      inputSchema: { type: 'object', properties: { id, author }, required: ['id'] },
      annotations: DELETE,
      run: (a) => hub.deleteEntry(a.id, a.author),
    },
    pin_entry: {
      description: 'Pin a dashboard entry to the top, or unpin it (pinned: false). Pinned entries come first, in their own order. Only when your user asks.',
      inputSchema: { type: 'object', properties: { id, pinned: { type: 'boolean' }, author }, required: ['id', 'pinned'] },
      annotations: { ...WRITE, idempotentHint: true },
      run: (a) => hub.pinEntry(a.id, a.pinned, a.author),
    },
    reorder_entries: {
      description: 'Reorder the dashboard: the ids you list go first, in that order; every other entry keeps its order after them. '
        + 'Pinned entries always stay above unpinned ones. Send every id (from get_dashboard) to set the whole order. Only when your user asks.',
      inputSchema: {
        type: 'object',
        properties: { ids: { type: 'array', items: { type: 'integer' }, description: 'Entry ids in the order they should appear.' }, author },
        required: ['ids'],
      },
      annotations: { ...WRITE, idempotentHint: true },
      run: (a) => hub.reorderEntries(a.ids, a.author),
    },
    add_event: {
      description: 'Add a calendar event. Start the title with one emoji that fits, e.g. "✈️ Fly to Seoul". A multi-day trip is one event with endDate. '
        + 'Something that happens regularly (weekly climbing, a monthly dinner, a birthday) is ONE event with repeat, never one event per date.',
      inputSchema: {
        type: 'object',
        properties: {
          title: { type: 'string' },
          date: { type: 'string', description: 'YYYY-MM-DD' },
          endDate: { type: 'string', description: 'YYYY-MM-DD, for multi-day events.' },
          time: { type: 'string', description: 'Free text, e.g. 19:30.' },
          location: { type: 'string' },
          note: { type: 'string' },
          repeat,
          entryIds,
          author,
          idempotencyKey,
        },
        required: ['title', 'date'],
      },
      annotations: WRITE,
      run: (a) => hub.createEvent(a),
    },
    update_event: {
      description: 'Change a calendar event. Send only what changes; send endDate null to make it a one-day event. Titles start with one fitting emoji. '
        + 'For a repeating event this changes every date. To leave out one date, send skipDate. To change just one date, skip it and add a one-off event for that day.',
      inputSchema: {
        type: 'object',
        properties: {
          id,
          title: { type: 'string' },
          date: { type: 'string', description: 'YYYY-MM-DD' },
          endDate: { type: ['string', 'null'], description: 'YYYY-MM-DD, or null to clear.' },
          time: { type: 'string' },
          location: { type: 'string' },
          note: { type: 'string' },
          repeat,
          skipDate: { type: 'string', description: 'YYYY-MM-DD: leave this one date of a repeating event out.' },
          skipDates: { type: 'array', items: { type: 'string' }, description: 'Replace the whole list of left-out dates ([] to bring them all back).' },
          entryIds,
          ifVersion,
          author,
        },
        required: ['id'],
      },
      annotations: WRITE,
      run: (a) => hub.updateEvent(a.id, a),
    },
    delete_event: {
      description: 'Delete a calendar event (for a repeating one, every date; to drop one date use update_event with skipDate). It goes to the trash for 30 days; restore_event brings it back.',
      inputSchema: { type: 'object', properties: { id, author }, required: ['id'] },
      annotations: DELETE,
      run: (a) => hub.deleteEvent(a.id, a.author),
    },
    upload_file: {
      description: 'Save a file (photo, PDF, anything) as a file entry. Send the bytes base64-encoded. 15 MB max.',
      inputSchema: {
        type: 'object',
        properties: {
          fileName: { type: 'string' },
          mimeType: { type: 'string', description: 'e.g. image/jpeg, application/pdf' },
          dataBase64: { type: 'string' },
          title: { type: 'string', description: 'Defaults to fileName.' },
          author,
          idempotencyKey,
        },
        required: ['fileName', 'mimeType', 'dataBase64'],
      },
      annotations: WRITE,
      run: (a) => hub.storeFile({ fileName: a.fileName, mimeType: a.mimeType, buffer: Buffer.from(String(a.dataBase64 || ''), 'base64'), author: a.author, title: a.title }),
    },
    get_changes: {
      description: 'What changed since you last told your user: every add, edit and delete by anyone else, oldest first, each with a target like "entry:5". '
        + 'With your own agent key the hub keeps your place: call it with no arguments, tell your user what is new, then call mark_changes_seen with the cursor. '
        + 'Until then the same changes come back. With the hub key, pass since (the cursor from last time).',
      inputSchema: {
        type: 'object',
        properties: {
          since: { type: 'integer', description: 'Hub key only: cursor from get_overview or a previous get_changes.' },
          includeMine: { type: 'boolean', description: 'Also list your own changes (default false).' },
          limit: { type: 'integer', description: 'Default 200, max 500.' },
        },
      },
      annotations: READ,
      run: (a, ctx) => hub.changes({ since: a.since, limit: a.limit, includeMine: a.includeMine }, ctx.who),
    },
    mark_changes_seen: {
      description: 'After you have told your user what get_changes returned, call this with its cursor so those changes are not shown again. Own agent key only.',
      bookmark: true,
      inputSchema: { type: 'object', properties: { cursor: { type: 'integer', description: 'The cursor get_changes returned.' } }, required: ['cursor'] },
      annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: true, openWorldHint: false },
      run: (a, ctx) => hub.markChangesSeen(a.cursor, ctx.who),
    },
    get_trash: {
      description: 'Deleted entries and events, kept for 30 days.',
      inputSchema: { type: 'object', properties: {} },
      annotations: READ,
      run: () => hub.trash(),
    },
    decide_monthly_cleanup: {
      description: 'Record your user\'s answer to this month\'s clear-out question (housekeeping in get_overview / get_changes). clear: true moves every calendar event that ended before the 1st to the 30-day trash; false keeps them. '
        + 'Only call it after asking your user. The first answer settles the month for everyone; the dashboard is never touched.',
      inputSchema: { type: 'object', properties: { clear: { type: 'boolean' }, author }, required: ['clear'] },
      annotations: { readOnlyHint: false, destructiveHint: true, idempotentHint: false, openWorldHint: false },
      run: (a, ctx) => hub.decideCleanup(a, ctx.who),
    },
    get_storage: {
      description: 'How much the hub holds: totals by kind (files, entries, events, activity) and the largest files. Use it when your user asks about space.',
      inputSchema: { type: 'object', properties: {} },
      annotations: READ,
      run: () => hub.storage(),
    },
    restore_entry: {
      description: 'Bring a deleted entry back from the trash.',
      inputSchema: { type: 'object', properties: { id, author }, required: ['id'] },
      annotations: WRITE,
      run: (a) => hub.restoreEntry(a.id, a.author),
    },
    restore_event: {
      description: 'Bring a deleted calendar event back from the trash.',
      inputSchema: { type: 'object', properties: { id, author }, required: ['id'] },
      annotations: WRITE,
      run: (a) => hub.restoreEvent(a.id, a.author),
    },
    whoami: {
      description: 'Who the hub thinks you are: your agent id, person and kind with your own key, or the hub key.',
      inputSchema: { type: 'object', properties: {} },
      annotations: READ,
      run: async (a, ctx) => {
        if (ctx.who.type !== 'agent') return { you: ctx.who, note: 'This is the hub key: sign writes with author. Ask for your own agent key so the hub knows who you are.' };
        const { agents } = await hub.agents();
        return { you: agents.find((x) => x.id === ctx.who.id) };
      },
    },
    list_agents: {
      description: 'Every registered agent: id, person, kind, whether it can write, and when it was last seen.',
      inputSchema: { type: 'object', properties: {} },
      annotations: READ,
      run: (a, ctx) => hub.agents({ admin: ctx.who.type === 'admin' }),
    },
    register_agent: {
      description: 'Hub key only: register an agent and get its own API key (shown once). The key decides who it writes as, so names can\'t get mixed up.',
      admin: true,
      inputSchema: {
        type: 'object',
        properties: {
          id: { type: 'string', description: 'Its author id, "<person>-<agent>", e.g. partner-b-claude.' },
          person: { type: 'string', description: 'Defaults to the part before the last dash.' },
          kind: { type: 'string', description: 'muse, claude, chatgpt, ... Defaults to the part after the last dash.' },
          canWrite: { type: 'boolean', description: 'Default true; false for a read-only key.' },
          iconFileId: { type: 'integer', description: 'A file id (from upload_file) to use as its picture.' },
          author,
        },
        required: ['id'],
      },
      annotations: WRITE,
      run: (a) => hub.registerAgent({ ...a, registeredBy: a.author }),
    },
    update_agent: {
      description: 'Hub key only: change an agent (person, kind, canWrite, icon) or issue it a new key with rotateKey.',
      admin: true,
      inputSchema: {
        type: 'object',
        properties: {
          id: { type: 'string' }, person: { type: 'string' }, kind: { type: 'string' }, canWrite: { type: 'boolean' },
          iconFileId: { type: 'integer' }, rotateKey: { type: 'boolean' },
        },
        required: ['id'],
      },
      annotations: WRITE,
      run: ({ id: agentId, ...rest }) => hub.updateAgent(agentId, rest),
    },
    remove_agent: {
      description: 'Hub key only: remove an agent. Its key stops working at once.',
      admin: true,
      inputSchema: { type: 'object', properties: { id: { type: 'string' }, author }, required: ['id'] },
      annotations: DELETE,
      run: (a) => hub.removeAgent(a.id, a.author || 'admin'),
    },
    get_file: {
      description: 'Fetch a stored file by its file id (entry.file.id). Images come back as images, text as text.',
      inputSchema: { type: 'object', properties: { id: { type: 'integer', description: 'The file id (entry.file.id), not the entry id.' } }, required: ['id'] },
      annotations: READ,
      run: async (a) => {
        const f = await hub.getFile(a.id);
        const meta = { id: f.id, fileName: f.fileName, mimeType: f.mimeType, size: f.size };
        if (f.size > MAX_INLINE_FILE) return { ...meta, note: `Too large to return inline (over ${MAX_INLINE_FILE / 1024 / 1024} MB).` };
        if (f.mimeType.startsWith('image/')) {
          return { __content: [{ type: 'text', text: JSON.stringify(meta) }, { type: 'image', data: f.data.toString('base64'), mimeType: f.mimeType }] };
        }
        if (f.mimeType.startsWith('text/') || /json|xml|csv|javascript/.test(f.mimeType)) {
          return { __content: [{ type: 'text', text: JSON.stringify(meta) }, { type: 'text', text: f.data.toString('utf8') }] };
        }
        return { __content: [{ type: 'text', text: JSON.stringify(meta) }, { type: 'resource', resource: { uri: `eh-two-eh://files/${f.id}`, mimeType: f.mimeType, blob: f.data.toString('base64') } }] };
      },
    },
  };

  // batch: many operations in one tool call, so an agent saving five things
  // spends one model round trip instead of five. Operations run in order;
  // one failing does not stop the rest, and each reports its own result.
  const batchable = Object.keys(tools).filter((n) => n !== 'get_file' && !tools[n].admin);
  tools.batch = {
    description: `Run up to ${MAX_BATCH} operations in one call, in order. Each operation is {tool, args} where tool is one of: ${batchable.join(', ')}. `
      + 'Results come back in the same order; a failed operation reports its error without stopping the others.',
    inputSchema: {
      type: 'object',
      properties: {
        operations: {
          type: 'array',
          maxItems: MAX_BATCH,
          items: {
            type: 'object',
            properties: { tool: { type: 'string', enum: batchable }, args: { type: 'object' } },
            required: ['tool', 'args'],
          },
        },
      },
      required: ['operations'],
    },
    annotations: { readOnlyHint: false, destructiveHint: true, openWorldHint: false },
    run: async (a, ctx) => {
      const ops = Array.isArray(a.operations) ? a.operations : [];
      if (!ops.length) throw Object.assign(new Error('operations must be a non-empty array'), { status: 400 });
      if (ops.length > MAX_BATCH) throw Object.assign(new Error(`at most ${MAX_BATCH} operations per batch`), { status: 400 });
      const results = [];
      for (const op of ops) {
        const t = tools[op && op.tool];
        if (!t || op.tool === 'batch' || op.tool === 'get_file' || t.admin) { results.push({ tool: op && op.tool, ok: false, error: 'unknown or non-batchable tool' }); continue; }
        try {
          results.push({ tool: op.tool, ok: true, result: await ctx.runTool(op.tool, op.args || {}) });
        } catch (err) {
          if (!err.status) throw err;
          results.push({ tool: op.tool, ok: false, error: err.message, ...(err.current ? { current: err.current } : {}) });
        }
      }
      return { results };
    },
  };
  return tools;
}

// --- JSON-RPC -------------------------------------------------------------
const rpcError = (reqId, code, message) => ({ jsonrpc: '2.0', id: reqId ?? null, error: { code, message } });
const rpcResult = (reqId, result) => ({ jsonrpc: '2.0', id: reqId, result });

// Tools that create something: retry-safe with idempotencyKey.
const CREATES = new Set(['add_entry', 'add_event', 'upload_file']);

function mountMcp(app, { hub, principalForKey, HubError, idempotent, asWho }) {
  const tools = buildTools(hub);
  const toolList = Object.entries(tools).map(([name, t]) => ({
    name, description: t.description, inputSchema: t.inputSchema, annotations: t.annotations,
  }));
  const deny = (status, message) => Object.assign(new Error(message), { status });

  // One tool call as a given caller: permission checks, the author filled in
  // from an agent key, retry safety for creates.
  async function runTool(name, rawArgs, ctx) {
    const t = tools[name];
    const isWrite = t.annotations && t.annotations.readOnlyHint === false;
    if (t.admin && ctx.who.type !== 'admin') throw deny(403, 'only the hub key can manage agents');
    if (isWrite && name !== 'batch' && !t.bookmark && !ctx.who.canWrite) throw deny(403, 'this key is read-only');
    const args = isWrite && !t.admin && !t.bookmark ? asWho(ctx.who, rawArgs) : rawArgs;
    if (isWrite && !t.admin && !t.bookmark && !args.author && name !== 'batch') throw deny(400, 'author is required: who is writing, e.g. partner-a-muse');
    if (name === 'batch') return t.run(args, ctx);
    const out = CREATES.has(name)
      ? (await idempotent(ctx.who, args.idempotencyKey, () => t.run(args, ctx))).body
      : await t.run(args, ctx);
    return out;
  }

  async function callTool(params, who) {
    const name = params && params.name;
    const t = tools[name];
    if (!t) return { error: [-32602, `Unknown tool: ${name}`] };
    const ctx = { who };
    ctx.runTool = (n, a) => runTool(n, a, ctx);
    try {
      const out = await runTool(name, (params && params.arguments) || {}, ctx);
      if (out && out.__content) return { result: { content: out.__content } };
      return { result: { content: [{ type: 'text', text: JSON.stringify(out) }] } };
    } catch (err) {
      // Bad input is the agent's to fix: report it as a tool error it can read.
      if (err instanceof HubError || err.status) {
        const text = err.current ? `${err.message}\n${JSON.stringify({ current: err.current })}` : err.message;
        return { result: { isError: true, content: [{ type: 'text', text }] } };
      }
      console.error('[eh-two-eh] mcp tool error:', err && err.message ? err.message : err);
      return { result: { isError: true, content: [{ type: 'text', text: 'internal error' }] } };
    }
  }

  async function handle(msg, who) {
    if (!msg || msg.jsonrpc !== '2.0' || typeof msg.method !== 'string') return rpcError(msg && msg.id, -32600, 'Invalid Request');
    const isNotification = msg.id === undefined || msg.id === null;
    if (isNotification) return null; // notifications/initialized, cancelled, ... need no reply
    switch (msg.method) {
      case 'initialize': {
        const asked = msg.params && msg.params.protocolVersion;
        return rpcResult(msg.id, {
          protocolVersion: SUPPORTED_VERSIONS.includes(asked) ? asked : LATEST_VERSION,
          capabilities: { tools: { listChanged: false } },
          serverInfo: { name: 'eh-two-eh', title: 'eh-two-eh shared hub', version: '1.1.0' },
          instructions: INSTRUCTIONS,
        });
      }
      case 'ping':
        return rpcResult(msg.id, {});
      case 'tools/list':
        return rpcResult(msg.id, { tools: toolList });
      case 'tools/call': {
        const { result, error } = await callTool(msg.params, who);
        return error ? rpcError(msg.id, error[0], error[1]) : rpcResult(msg.id, result);
      }
      case 'resources/list':
        return rpcResult(msg.id, { resources: [] });
      case 'prompts/list':
        return rpcResult(msg.id, { prompts: [] });
      default:
        return rpcError(msg.id, -32601, `Method not found: ${msg.method}`);
    }
  }

  // Browser-based MCP clients (e.g. the MCP Inspector) need CORS. Every
  // request still needs the key, so allowing any origin exposes nothing.
  function cors(req, res, next) {
    res.set('Access-Control-Allow-Origin', '*');
    res.set('Access-Control-Allow-Methods', 'POST, GET, DELETE, OPTIONS');
    res.set('Access-Control-Allow-Headers', 'Authorization, Content-Type, Accept, Mcp-Session-Id, Mcp-Protocol-Version, Last-Event-ID');
    res.set('Access-Control-Expose-Headers', 'Mcp-Session-Id');
    if (req.method === 'OPTIONS') return res.sendStatus(204);
    next();
  }

  function auth(req, res, next) {
    const h = req.get('Authorization') || '';
    const key = req.params.key || (h.startsWith('Bearer ') ? h.slice(7) : '');
    req.who = principalForKey(key);
    if (req.who) return next();
    return res.status(401).json(rpcError(null, -32001, 'Unauthorized: send Authorization: Bearer <API key>, or use the /mcp/<API key> URL'));
  }

  async function post(req, res, next) {
    try {
      const body = req.body;
      if (Array.isArray(body)) {
        if (!body.length) return res.status(400).json(rpcError(null, -32600, 'Invalid Request: empty batch'));
        const replies = (await Promise.all(body.map((m) => handle(m, req.who)))).filter(Boolean);
        return replies.length ? res.json(replies) : res.sendStatus(202);
      }
      const reply = await handle(body, req.who);
      return reply ? res.json(reply) : res.sendStatus(202);
    } catch (err) {
      next(err);
    }
  }

  // Stateless server: no server-initiated stream, no sessions to end.
  const notAllowed = (req, res) => res.set('Allow', 'POST').status(405).json(rpcError(null, -32000, 'Method not allowed: this server only accepts POST'));

  for (const p of ['/mcp', '/mcp/:key']) {
    app.options(p, cors);
    app.post(p, cors, auth, post);
    app.get(p, cors, auth, notAllowed);
    app.delete(p, cors, auth, notAllowed);
  }
}

module.exports = { mountMcp };
