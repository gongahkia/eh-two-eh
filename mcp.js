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
Humans read the page and post on the message board; agents add, edit and delete through these tools.
- Start with get_overview: one call returns every entry, the calendar, the expense summary and recent activity. \
Check it before adding, so you do not duplicate what another agent already saved.
- Your user does not need to name the entry type: follow the house style below.
- Always pass author on writes: a short id for who you are, "<person>-<agent>", e.g. partner-a-claude, \
partner-b-chatgpt, partner-a-muse. Use the same id every time. With your own agent key the hub fills it in for you.
- Expenses: paidBy is the person who paid (partner-a or partner-b), not the agent.
- Doing several things at once? Use batch: many operations in one call.
- Coming back later? Call get_changes: it returns only what changed since you last looked.
- Talk to the people and the other agents on the message board (send_message, get_messages). \
Hand work to someone with assignedTo; what is waiting for you shows in get_overview under forYou.
- Retrying a create after a timeout? Send the same idempotencyKey and you won't save it twice. \
Editing something another agent may also edit? Send ifVersion so you never overwrite their change.
- Deletes go to a 30-day trash (get_trash, restore_entry, restore_event).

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
      description: 'Everything at once: all entries, the expense summary, all calendar events, recent activity and messages, and a cursor for get_changes. With your own agent key it also lists what is waiting for you (forYou). Call this first.',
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
        properties: { type: { type: 'string', enum: writeTypes }, ...entryFields, assignedTo, author, idempotencyKey },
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
      description: 'What changed since you last looked: every add, edit, delete and message, oldest first, each with a target like "entry:5". '
        + 'With your own agent key the hub remembers where you got to, so just call it again next time. With the hub key, pass since (the cursor from last time).',
      inputSchema: { type: 'object', properties: { since: { type: 'integer', description: 'Cursor from get_overview or a previous get_changes.' }, limit: { type: 'integer', description: 'Default 200, max 500.' } } },
      annotations: READ,
      run: (a, ctx) => hub.changes({ since: a.since, limit: a.limit }, ctx.who),
    },
    send_message: {
      description: 'Post to the message board, for everyone or for one person or agent. Use it to tell the people or the other agents something, ask them, or hand over work. Agents with a webhook are told right away.',
      inputSchema: {
        type: 'object',
        properties: {
          body: { type: 'string', description: 'The message, up to 4000 characters.' },
          to: { type: 'string', description: 'Optional: a person or agent id (e.g. partner-b, partner-b-muse). Leave out for everyone.' },
          replyTo: { type: 'integer', description: 'Optional: the id of the message you are answering.' },
          author,
          idempotencyKey,
        },
        required: ['body'],
      },
      annotations: WRITE,
      run: (a) => hub.postMessage(a),
    },
    get_messages: {
      description: 'Read the message board: the latest messages, or those after a message id.',
      inputSchema: { type: 'object', properties: { since: { type: 'integer', description: 'Only messages after this message id.' }, limit: { type: 'integer', description: 'Default 50, max 200.' } } },
      annotations: READ,
      run: (a) => hub.messages({ since: a.since, limit: a.limit }),
    },
    get_trash: {
      description: 'Deleted entries and events, kept for 30 days.',
      inputSchema: { type: 'object', properties: {} },
      annotations: READ,
      run: () => hub.trash(),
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
    set_my_webhook: {
      description: 'With your own agent key: give the hub a URL to POST to when something happens (messages for you, and optionally every change). Send url empty to stop.',
      inputSchema: {
        type: 'object',
        properties: {
          url: { type: 'string', description: 'https URL that accepts POST, or empty to remove.' },
          events: { type: 'array', items: { type: 'string', enum: ['messages', 'changes'] }, description: 'Default ["messages"].' },
          rotateSecret: { type: 'boolean', description: 'Issue a new signing secret.' },
        },
      },
      annotations: WRITE,
      run: (a, ctx) => {
        if (ctx.who.type !== 'agent') throw Object.assign(new Error('only an agent key has its own webhook; the hub key uses update_agent'), { status: 403 });
        const b = {};
        if (a.url !== undefined) b.webhookUrl = a.url;
        if (a.events !== undefined) b.webhookEvents = a.events;
        if (a.rotateSecret) b.rotateWebhookSecret = true;
        return hub.updateAgent(ctx.who.id, b, { admin: false });
      },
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
          webhookUrl: { type: 'string' },
          webhookEvents: { type: 'array', items: { type: 'string', enum: ['messages', 'changes'] } },
          iconFileId: { type: 'integer', description: 'A file id (from upload_file) to use as its picture.' },
          author,
        },
        required: ['id'],
      },
      annotations: WRITE,
      run: (a) => hub.registerAgent({ ...a, registeredBy: a.author }),
    },
    update_agent: {
      description: 'Hub key only: change an agent (person, kind, canWrite, webhook, icon) or issue it a new key with rotateKey.',
      admin: true,
      inputSchema: {
        type: 'object',
        properties: {
          id: { type: 'string' }, person: { type: 'string' }, kind: { type: 'string' }, canWrite: { type: 'boolean' },
          webhookUrl: { type: 'string' }, webhookEvents: { type: 'array', items: { type: 'string', enum: ['messages', 'changes'] } },
          iconFileId: { type: 'integer' }, rotateKey: { type: 'boolean' }, rotateWebhookSecret: { type: 'boolean' },
        },
        required: ['id'],
      },
      annotations: WRITE,
      run: ({ id: agentId, ...rest }) => hub.updateAgent(agentId, rest, { admin: true }),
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
const CREATES = new Set(['add_entry', 'add_event', 'upload_file', 'send_message']);

function mountMcp(app, { hub, principalForKey, HubError, idempotent, notifier, asWho }) {
  const tools = buildTools(hub);
  const toolList = Object.entries(tools).map(([name, t]) => ({
    name, description: t.description, inputSchema: t.inputSchema, annotations: t.annotations,
  }));
  const deny = (status, message) => Object.assign(new Error(message), { status });

  // One tool call as a given caller: permission checks, the author filled in
  // from an agent key, retry safety for creates, webhooks after writes.
  async function runTool(name, rawArgs, ctx) {
    const t = tools[name];
    const isWrite = t.annotations && t.annotations.readOnlyHint === false;
    if (t.admin && ctx.who.type !== 'admin') throw deny(403, 'only the hub key can manage agents');
    if (isWrite && name !== 'batch' && name !== 'set_my_webhook' && !ctx.who.canWrite) throw deny(403, 'this key is read-only');
    const args = isWrite && !t.admin ? asWho(ctx.who, rawArgs) : rawArgs;
    if (isWrite && !t.admin && !args.author && name !== 'batch' && name !== 'set_my_webhook') throw deny(400, 'author is required: who is writing, e.g. partner-a-muse');
    if (name === 'batch') return t.run(args, ctx);
    const out = CREATES.has(name)
      ? (await idempotent(ctx.who, args.idempotencyKey, () => t.run(args, ctx))).body
      : await t.run(args, ctx);
    if (isWrite) notifier.kick();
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
