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
partner-b-chatgpt, partner-a-muse. Use the same id every time.
- Expenses: paidBy is the person who paid (partner-a or partner-b), not the agent.
- Doing several things at once? Use batch: many operations in one call.

${GUIDE_TEXT}`;

// --- tool schemas ---------------------------------------------------------
const author = { type: 'string', description: 'Who is writing: "<person>-<agent>", e.g. partner-a-claude, partner-b-muse.' };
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
      description: 'Everything at once: all entries, the expense summary, all calendar events and recent activity. Call this first.',
      inputSchema: { type: 'object', properties: { activityLimit: { type: 'integer', description: 'Recent activity rows (default 20, max 500).' } } },
      annotations: READ,
      run: (a) => hub.overview(a.activityLimit),
    },
    get_dashboard: {
      description: 'All dashboard entries plus the per-currency expense summary (who owes whom).',
      inputSchema: { type: 'object', properties: {} },
      annotations: READ,
      run: () => hub.dashboard(),
    },
    get_calendar: {
      description: 'All calendar events.',
      inputSchema: { type: 'object', properties: {} },
      annotations: READ,
      run: () => hub.calendar(),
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
        properties: { type: { type: 'string', enum: writeTypes }, ...entryFields, author },
        required: ['type', 'title', 'author'],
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
          author,
        },
        required: ['id', 'author'],
      },
      annotations: WRITE,
      run: ({ id: entryId, ...rest }) => hub.updateEntry(entryId, rest),
    },
    delete_entry: {
      description: 'Delete a dashboard entry.',
      inputSchema: { type: 'object', properties: { id, author }, required: ['id', 'author'] },
      annotations: DELETE,
      run: (a) => hub.deleteEntry(a.id, a.author),
    },
    add_event: {
      description: 'Add a calendar event. Start the title with one emoji that fits, e.g. "✈️ Fly to Seoul". A multi-day trip is one event with endDate.',
      inputSchema: {
        type: 'object',
        properties: {
          title: { type: 'string' },
          date: { type: 'string', description: 'YYYY-MM-DD' },
          endDate: { type: 'string', description: 'YYYY-MM-DD, for multi-day events.' },
          time: { type: 'string', description: 'Free text, e.g. 19:30.' },
          location: { type: 'string' },
          note: { type: 'string' },
          author,
        },
        required: ['title', 'date', 'author'],
      },
      annotations: WRITE,
      run: (a) => hub.createEvent(a),
    },
    update_event: {
      description: 'Change a calendar event. Send only what changes; send endDate null to make it a one-day event. Titles start with one fitting emoji.',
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
          author,
        },
        required: ['id', 'author'],
      },
      annotations: WRITE,
      run: (a) => hub.updateEvent(a.id, a),
    },
    delete_event: {
      description: 'Delete a calendar event.',
      inputSchema: { type: 'object', properties: { id, author }, required: ['id', 'author'] },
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
        },
        required: ['fileName', 'mimeType', 'dataBase64', 'author'],
      },
      annotations: WRITE,
      run: (a) => hub.storeFile({ fileName: a.fileName, mimeType: a.mimeType, buffer: Buffer.from(String(a.dataBase64 || ''), 'base64'), author: a.author, title: a.title }),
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
  const batchable = Object.keys(tools).filter((n) => n !== 'get_file');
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
    run: async (a) => {
      const ops = Array.isArray(a.operations) ? a.operations : [];
      if (!ops.length) throw Object.assign(new Error('operations must be a non-empty array'), { status: 400 });
      if (ops.length > MAX_BATCH) throw Object.assign(new Error(`at most ${MAX_BATCH} operations per batch`), { status: 400 });
      const results = [];
      for (const op of ops) {
        const t = tools[op && op.tool];
        if (!t || op.tool === 'batch' || op.tool === 'get_file') { results.push({ tool: op && op.tool, ok: false, error: 'unknown or non-batchable tool' }); continue; }
        try {
          results.push({ tool: op.tool, ok: true, result: await t.run(op.args || {}) });
        } catch (err) {
          if (!err.status) throw err;
          results.push({ tool: op.tool, ok: false, error: err.message });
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

function mountMcp(app, { hub, isApiKey, HubError }) {
  const tools = buildTools(hub);
  const toolList = Object.entries(tools).map(([name, t]) => ({
    name, description: t.description, inputSchema: t.inputSchema, annotations: t.annotations,
  }));

  async function callTool(params) {
    const t = tools[params && params.name];
    if (!t) return { error: [-32602, `Unknown tool: ${params && params.name}`] };
    try {
      const out = await t.run((params && params.arguments) || {});
      if (out && out.__content) return { result: { content: out.__content } };
      return { result: { content: [{ type: 'text', text: JSON.stringify(out) }] } };
    } catch (err) {
      // Bad input is the agent's to fix: report it as a tool error it can read.
      if (err instanceof HubError || err.status) return { result: { isError: true, content: [{ type: 'text', text: err.message }] } };
      console.error('[eh-two-eh] mcp tool error:', err && err.message ? err.message : err);
      return { result: { isError: true, content: [{ type: 'text', text: 'internal error' }] } };
    }
  }

  async function handle(msg) {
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
        const { result, error } = await callTool(msg.params);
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
    if (isApiKey(key)) return next();
    return res.status(401).json(rpcError(null, -32001, 'Unauthorized: send Authorization: Bearer <API key>, or use the /mcp/<API key> URL'));
  }

  async function post(req, res, next) {
    try {
      const body = req.body;
      if (Array.isArray(body)) {
        if (!body.length) return res.status(400).json(rpcError(null, -32600, 'Invalid Request: empty batch'));
        const replies = (await Promise.all(body.map(handle))).filter(Boolean);
        return replies.length ? res.json(replies) : res.sendStatus(202);
      }
      const reply = await handle(body);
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
