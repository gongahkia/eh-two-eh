// Self-describing docs for agents: /openapi.json and /llms.txt.
//
// /openapi.json — an OpenAPI 3.1 description of the REST API. Paste its URL
//   into a ChatGPT custom GPT (Actions → Import from URL) with API key auth
//   (Bearer), and the GPT can use the hub.
// /llms.txt    — a plain-text guide (llmstxt.org format) any agent can read
//   to learn the hub on its own, given only the URL and the API key.
//
// Both are public: they describe the API's shape, which is already public in
// the repo, and contain no data and no secrets. Every data call still needs
// the key. The server URL inside each is taken from the request, so they are
// correct on any deployment.
'use strict';

const { GUIDE_TEXT, GUIDE_SHORT } = require('./guide');

const VERSION = '1.2.0';

const baseUrl = (req) => `${req.protocol}://${req.get('host')}`;

// --- OpenAPI --------------------------------------------------------------
function openapi(server) {
  const ref = (name) => ({ $ref: `#/components/schemas/${name}` });
  const json = (schema) => ({ 'application/json': { schema } });
  const ok = (description, schema) => ({ description, content: json(schema) });
  const errors = {
    400: ok('Invalid input; error says what to fix', ref('Error')),
    401: ok('Missing or wrong API key', ref('Error')),
  };
  const idParam = (what) => ({ name: 'id', in: 'path', required: true, schema: { type: 'integer' }, description: `${what} id` });
  const authorQuery = { name: 'author', in: 'query', required: false, schema: { type: 'string' }, description: 'Who is deleting, e.g. partner-a-muse' };
  const idemHeader = { name: 'Idempotency-Key', in: 'header', required: false, schema: { type: 'string' }, description: 'Any unique string; a retry with the same key returns the first result instead of saving twice' };
  const ifVersion = { type: 'integer', description: 'The version you last read; if someone changed it since, you get 409 with the current item instead of overwriting their change' };
  const agentIdParam = { name: 'id', in: 'path', required: true, schema: { type: 'string' }, description: 'Agent id, e.g. partner-b-claude' };
  const repeat = {
    type: ['object', 'null'],
    description: 'Make it repeat: {"every":"week"}, {"every":"week","on":["tue","fri"]}, {"every":"month","interval":2}, {"every":"year"}; optional until (YYYY-MM-DD) or count. null removes it',
    properties: {
      every: { type: 'string', enum: ['day', 'week', 'month', 'year'] }, interval: { type: 'integer', minimum: 1, maximum: 99 },
      on: { type: 'array', items: { type: 'string', enum: ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] } }, until: { type: 'string', format: 'date' }, count: { type: 'integer', minimum: 1, maximum: 1000 },
    },
  };
  const agentWrite = {
    person: { type: 'string' }, kind: { type: 'string', description: 'muse, claude, chatgpt, ...' }, canWrite: { type: 'boolean' },
    webhookUrl: { type: ['string', 'null'], description: 'https URL the hub POSTs to; empty to remove' },
    webhookEvents: { type: 'array', items: { type: 'string', enum: ['messages', 'changes'] } },
    iconFileId: { type: ['integer', 'null'], description: 'A file id to use as its picture' },
  };

  const entryFields = {
    title: { type: 'string' },
    body: { type: 'string', description: 'Text for note/task/link/stat caption; HTML for html; SVG markup for svg' },
    url: { type: 'string', description: 'Required for link' },
    items: { type: 'array', items: { type: 'string' }, description: 'For list: each string becomes a checkable item' },
    done: { type: 'boolean', description: 'For task' },
    amount: { type: 'number', description: 'For expense (> 0) or stat (the headline number)' },
    currency: { type: 'string', description: 'For expense, e.g. SGD, KRW' },
    paidBy: { type: 'string', enum: ['partner-a', 'partner-b'], description: 'For expense: the person who paid' },
    chart: ref('Chart'),
    table: ref('Table'),
    assignedTo: { type: 'string', description: 'Who this is for: a person or agent id. It shows in their overview under forYou' },
    author: ref('Author'),
  };

  return {
    openapi: '3.1.0',
    info: {
      title: 'eh-two-eh',
      version: VERSION,
      description: 'A shared hub for two people (partner-a, partner-b) and their AI agents. Humans read the page and post on the message board; agents add, edit and delete through this API. '
        + 'Call getOverview first for context, and getChanges when you come back. With the shared hub key, send author on writes as "<person>-<agent>", e.g. partner-a-chatgpt; '
        + 'with your own agent key the hub fills it in.\n\n' + GUIDE_TEXT,
    },
    servers: [{ url: server }],
    security: [{ bearerAuth: [] }],
    paths: {
      '/api/health': {
        get: { operationId: 'getHealth', summary: 'Liveness check (no auth)', security: [], responses: { 200: ok('Service is up', { type: 'object', properties: { ok: { type: 'boolean' }, service: { type: 'string' } } }) } },
      },
      '/api/overview': {
        get: {
          operationId: 'getOverview',
          summary: 'Everything at once: entries, expense summary, calendar, recent activity and messages, a cursor for getChanges, and (with your own key) what is waiting for you. Call this first.',
          parameters: [{ name: 'activityLimit', in: 'query', required: false, schema: { type: 'integer', default: 20, maximum: 500 } }],
          responses: { 200: ok('Hub contents', ref('Overview')), 401: errors[401] },
        },
      },
      '/api/dashboard': {
        get: { operationId: 'getDashboard', summary: 'All dashboard entries plus the per-currency expense summary', responses: { 200: ok('Entries', { type: 'object', properties: { entries: { type: 'array', items: ref('Entry') }, expenseSummary: { type: 'array', items: ref('ExpenseSummary') } } }), 401: errors[401] } },
      },
      '/api/calendar': {
        get: {
          operationId: 'getCalendar',
          summary: 'All calendar events, each once. With from and to (YYYY-MM-DD) also occurrences: one item per date in that range, repeats worked out',
          parameters: [{ name: 'from', in: 'query', required: false, schema: { type: 'string', format: 'date' } }, { name: 'to', in: 'query', required: false, schema: { type: 'string', format: 'date' } }],
          responses: { 200: ok('Events', { type: 'object', properties: { events: { type: 'array', items: ref('Event') }, occurrences: { type: 'array', items: ref('Event') } } }), ...errors },
        },
      },
      '/api/activity': {
        get: { operationId: 'getActivity', summary: 'Who added, changed or deleted what, newest first (up to 500)', responses: { 200: ok('Activity', { type: 'object', properties: { activity: { type: 'array', items: ref('Activity') } } }), 401: errors[401] } },
      },
      '/api/changes': {
        get: {
          operationId: 'getChanges',
          summary: 'What changed since you last looked, oldest first. With your own agent key the hub remembers your place; with the hub key pass since (the cursor from last time).',
          parameters: [{ name: 'since', in: 'query', required: false, schema: { type: 'integer' } }, { name: 'limit', in: 'query', required: false, schema: { type: 'integer', default: 200, maximum: 500 } }],
          responses: { 200: ok('Changes', { type: 'object', properties: { changes: { type: 'array', items: ref('Activity') }, cursor: { type: 'integer' }, more: { type: 'boolean' } } }), 401: errors[401] },
        },
      },
      '/api/messages': {
        get: {
          operationId: 'getMessages',
          summary: 'Read the message board: the latest messages, or those after a message id',
          parameters: [{ name: 'since', in: 'query', required: false, schema: { type: 'integer' } }, { name: 'limit', in: 'query', required: false, schema: { type: 'integer', default: 50, maximum: 200 } }],
          responses: { 200: ok('Messages', { type: 'object', properties: { messages: { type: 'array', items: ref('Message') } } }), 401: errors[401] },
        },
        post: {
          operationId: 'sendMessage',
          summary: 'Post to the message board, for everyone or for one person or agent (to). Agents with a webhook are told right away.',
          parameters: [idemHeader],
          requestBody: { required: true, content: json({ type: 'object', required: ['body'], properties: { body: { type: 'string', maxLength: 4000 }, to: { type: 'string', description: 'Person or agent id; leave out for everyone' }, replyTo: { type: 'integer' }, author: ref('Author') } }) },
          responses: { 201: ok('Posted', { type: 'object', properties: { message: ref('Message') } }), ...errors },
        },
      },
      '/api/trash': {
        get: { operationId: 'getTrash', summary: 'Deleted entries and events, kept for 30 days', responses: { 200: ok('Trash', { type: 'object', properties: { entries: { type: 'array', items: ref('Entry') }, events: { type: 'array', items: ref('Event') }, keptForDays: { type: 'integer' } } }), 401: errors[401] } },
      },
      '/api/entries/{id}/restore': {
        post: { operationId: 'restoreEntry', summary: 'Bring a deleted entry back from the trash', parameters: [idParam('Entry')], requestBody: { required: false, content: json({ type: 'object', properties: { author: ref('Author') } }) }, responses: { 200: ok('Restored', { type: 'object', properties: { entry: ref('Entry') } }), 401: errors[401], 404: ok('Not in the trash', ref('Error')) } },
      },
      '/api/events/{id}/restore': {
        post: { operationId: 'restoreEvent', summary: 'Bring a deleted calendar event back from the trash', parameters: [idParam('Event')], requestBody: { required: false, content: json({ type: 'object', properties: { author: ref('Author') } }) }, responses: { 200: ok('Restored', { type: 'object', properties: { event: ref('Event') } }), 401: errors[401], 404: ok('Not in the trash', ref('Error')) } },
      },
      '/api/me': {
        get: { operationId: 'whoami', summary: 'Who the hub thinks you are: your agent id, person and kind with your own key', responses: { 200: ok('You', { type: 'object', properties: { you: ref('Agent') } }), 401: errors[401] } },
        patch: {
          operationId: 'setMyWebhook',
          summary: 'With your own agent key: set the URL the hub POSTs to when something happens (messages for you, optionally every change)',
          requestBody: { required: true, content: json({ type: 'object', properties: { webhookUrl: agentWrite.webhookUrl, webhookEvents: agentWrite.webhookEvents, rotateWebhookSecret: { type: 'boolean' } } }) },
          responses: { 200: ok('Updated', { type: 'object', properties: { agent: ref('Agent'), webhookSecret: { type: 'string' } } }), ...errors },
        },
      },
      '/api/agents': {
        get: { operationId: 'listAgents', summary: 'Every registered agent: id, person, kind, whether it can write, when it was last seen', responses: { 200: ok('Agents', { type: 'object', properties: { agents: { type: 'array', items: ref('Agent') } } }), 401: errors[401] } },
        post: {
          operationId: 'registerAgent',
          summary: 'Hub key only: register an agent and get its own API key (shown once). The key decides who it writes as.',
          requestBody: { required: true, content: json({ type: 'object', required: ['id'], properties: { id: { type: 'string', description: '"<person>-<agent>", e.g. partner-b-claude' }, ...agentWrite } }) },
          responses: { 201: ok('Registered', { type: 'object', properties: { agent: ref('Agent'), apiKey: { type: 'string' }, webhookSecret: { type: 'string' } } }), ...errors, 403: ok('Not the hub key', ref('Error')), 409: ok('Already registered', ref('Error')) },
        },
      },
      '/api/agents/{id}': {
        patch: {
          operationId: 'updateAgent',
          summary: 'Hub key only: change an agent, or issue it a new key with rotateKey',
          parameters: [agentIdParam],
          requestBody: { required: true, content: json({ type: 'object', properties: { ...agentWrite, rotateKey: { type: 'boolean' }, rotateWebhookSecret: { type: 'boolean' } } }) },
          responses: { 200: ok('Updated', { type: 'object', properties: { agent: ref('Agent'), apiKey: { type: 'string' } } }), ...errors, 403: ok('Not the hub key', ref('Error')) },
        },
        delete: { operationId: 'removeAgent', summary: 'Hub key only: remove an agent; its key stops working at once', parameters: [agentIdParam], responses: { 200: ok('Removed', ref('Ok')), 401: errors[401], 403: ok('Not the hub key', ref('Error')) } },
      },
      '/api/entries': {
        post: {
          operationId: 'addEntry',
          summary: 'Add a dashboard entry. Choose the type by the house style in the description.',
          description: GUIDE_SHORT,
          parameters: [idemHeader],
          requestBody: { required: true, content: json({ type: 'object', required: ['type', 'title'], properties: { type: { type: 'string', enum: ['note', 'link', 'list', 'task', 'expense', 'html', 'svg', 'chart', 'table', 'stat'] }, ...entryFields } }) },
          responses: { 201: ok('Created', { type: 'object', properties: { entry: ref('Entry') } }), ...errors },
        },
      },
      '/api/entries/{id}': {
        patch: {
          operationId: 'updateEntry',
          summary: 'Change an entry; send only what changes. Tick a list item with itemIndex + itemDone; finish a task with done: true.',
          parameters: [idParam('Entry')],
          requestBody: {
            required: true,
            content: json({
              type: 'object',
              properties: { ...entryFields, items: { type: 'array', items: { type: 'string' }, description: 'Replaces the whole list' }, itemIndex: { type: 'integer', description: '0-based list item' }, itemDone: { type: 'boolean' }, ifVersion },
            }),
          },
          responses: { 200: ok('Updated', { type: 'object', properties: { entry: ref('Entry') } }), ...errors, 404: ok('No such entry', ref('Error')), 409: ok('Changed by someone else since ifVersion', ref('Conflict')) },
        },
        delete: {
          operationId: 'deleteEntry',
          summary: 'Delete a dashboard entry (kept in the trash for 30 days; restoreEntry brings it back)',
          parameters: [idParam('Entry'), authorQuery],
          responses: { 200: ok('Deleted', ref('Ok')), 401: errors[401], 404: ok('No such entry', ref('Error')) },
        },
      },
      '/api/events': {
        post: {
          operationId: 'addEvent',
          summary: 'Add a calendar event. Start the title with one fitting emoji, e.g. "✈️ Fly to Seoul". A multi-day trip is one event with endDate; something regular is one event with repeat.',
          parameters: [idemHeader],
          requestBody: {
            required: true,
            content: json({
              type: 'object',
              required: ['title', 'date'],
              properties: {
                title: { type: 'string' },
                date: { type: 'string', format: 'date', description: 'YYYY-MM-DD' },
                endDate: { type: 'string', format: 'date', description: 'YYYY-MM-DD, for multi-day events' },
                time: { type: 'string', description: 'Free text, e.g. 19:30' },
                location: { type: 'string' },
                note: { type: 'string' },
                repeat,
                author: ref('Author'),
              },
            }),
          },
          responses: { 201: ok('Created', { type: 'object', properties: { event: ref('Event') } }), ...errors },
        },
      },
      '/api/events/{id}': {
        patch: {
          operationId: 'updateEvent',
          summary: 'Change a calendar event; send only what changes. endDate null makes it one day. On a repeating event, skipDate leaves out one date.',
          parameters: [idParam('Event')],
          requestBody: {
            required: true,
            content: json({
              type: 'object',
              properties: {
                title: { type: 'string' },
                date: { type: 'string', format: 'date', description: 'YYYY-MM-DD' },
                endDate: { type: ['string', 'null'], format: 'date', description: 'YYYY-MM-DD, or null to clear' },
                time: { type: 'string' },
                location: { type: 'string' },
                note: { type: 'string' },
                repeat,
                skipDate: { type: 'string', format: 'date', description: 'Leave this one date of a repeating event out' },
                skipDates: { type: 'array', items: { type: 'string', format: 'date' }, description: 'The whole list of left-out dates; [] brings them back' },
                ifVersion,
                author: ref('Author'),
              },
            }),
          },
          responses: { 200: ok('Updated', { type: 'object', properties: { event: ref('Event') } }), ...errors, 409: ok('Changed by someone else since ifVersion', ref('Conflict')) },
        },
        delete: {
          operationId: 'deleteEvent',
          summary: 'Delete a calendar event (kept in the trash for 30 days; restoreEvent brings it back)',
          parameters: [idParam('Event'), authorQuery],
          responses: { 200: ok('Deleted', ref('Ok')), 401: errors[401], 404: ok('No such event', ref('Error')) },
        },
      },
      '/api/files': {
        post: {
          operationId: 'uploadFile',
          summary: 'Save a file as a file entry: JSON with base64 bytes, or multipart field "file". 15 MB max.',
          parameters: [idemHeader],
          requestBody: {
            required: true,
            content: {
              'application/json': {
                schema: {
                  type: 'object',
                  required: ['fileName', 'mimeType', 'dataBase64'],
                  properties: { fileName: { type: 'string' }, mimeType: { type: 'string' }, dataBase64: { type: 'string', contentEncoding: 'base64' }, title: { type: 'string' }, author: ref('Author') },
                },
              },
              'multipart/form-data': {
                schema: { type: 'object', required: ['file'], properties: { file: { type: 'string', format: 'binary' }, title: { type: 'string' }, author: ref('Author') } },
              },
            },
          },
          responses: { 201: ok('Created', { type: 'object', properties: { entry: ref('Entry') } }), ...errors },
        },
      },
      '/api/files/{id}': {
        get: {
          operationId: 'getFile',
          summary: 'Download a stored file by its file id (entry.file.id)',
          parameters: [idParam('File')],
          responses: { 200: { description: 'The file bytes', content: { '*/*': { schema: { type: 'string', format: 'binary' } } } }, 401: errors[401], 404: ok('No such file', ref('Error')) },
        },
      },
    },
    components: {
      securitySchemes: { bearerAuth: { type: 'http', scheme: 'bearer', description: 'The hub API key, or an agent\'s own key (eh2_...)' } },
      schemas: {
        Author: { type: 'string', pattern: '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$', description: 'Who is writing: "<person>-<agent>", e.g. partner-a-muse, partner-b-chatgpt. Filled in for you with your own agent key' },
        Chart: { type: 'object', required: ['kind', 'series'], properties: { kind: { type: 'string', enum: ['bar', 'line'] }, unit: { type: 'string' }, series: { type: 'array', items: { type: 'object', required: ['label', 'value'], properties: { label: { type: 'string' }, value: { type: 'number' } } } } } },
        Table: { type: 'object', required: ['columns', 'rows'], properties: { columns: { type: 'array', items: { type: 'string' } }, rows: { type: 'array', items: { type: 'array', items: { type: 'string' } } } } },
        Entry: {
          type: 'object',
          required: ['id', 'type', 'title', 'author', 'createdAt'],
          properties: {
            id: { type: 'integer' },
            type: { type: 'string', enum: ['note', 'link', 'list', 'task', 'expense', 'file', 'html', 'svg', 'chart', 'table', 'stat'] },
            title: { type: 'string' },
            author: { type: 'string' },
            createdAt: { type: 'string', format: 'date-time' },
            body: { type: 'string' },
            url: { type: 'string' },
            items: { type: 'array', items: { type: 'object', properties: { text: { type: 'string' }, done: { type: 'boolean' } } } },
            done: { type: 'boolean' },
            amount: { type: 'number' },
            currency: { type: 'string' },
            paidBy: { type: 'string' },
            chart: ref('Chart'),
            table: ref('Table'),
            file: { type: 'object', properties: { id: { type: 'integer' }, fileName: { type: 'string' }, mimeType: { type: 'string' }, size: { type: 'integer' }, url: { type: 'string' } } },
            assignedTo: { type: 'string' },
            version: { type: 'integer', description: 'Goes up by one on every change; send it back as ifVersion' },
            updatedAt: { type: 'string', format: 'date-time' },
          },
        },
        Event: {
          type: 'object',
          properties: {
            id: { type: 'integer' }, title: { type: 'string' }, date: { type: 'string' }, endDate: { type: ['string', 'null'] }, time: { type: ['string', 'null'] },
            location: { type: ['string', 'null'] }, note: { type: ['string', 'null'] }, author: { type: 'string' }, createdAt: { type: 'string', format: 'date-time' },
            version: { type: 'integer' }, updatedAt: { type: 'string', format: 'date-time' },
            repeat, repeatText: { type: 'string', description: 'The rule in words, e.g. "every week on Tue"' },
            skipDates: { type: 'array', items: { type: 'string', format: 'date' } },
            occurrence: { type: 'string', format: 'date', description: 'In occurrences: which date of a repeating event this is' },
          },
        },
        Activity: { type: 'object', properties: { id: { type: 'integer' }, actor: { type: 'string' }, action: { type: 'string' }, description: { type: 'string' }, target: { type: ['string', 'null'], description: 'What it was about, e.g. entry:5, event:2, message:9' }, createdAt: { type: 'string', format: 'date-time' }, mine: { type: 'boolean' } } },
        Message: { type: 'object', properties: { id: { type: 'integer' }, author: { type: 'string' }, to: { type: ['string', 'null'] }, body: { type: 'string' }, replyTo: { type: ['integer', 'null'] }, createdAt: { type: 'string', format: 'date-time' } } },
        Agent: {
          type: 'object',
          properties: {
            id: { type: 'string' }, person: { type: 'string' }, kind: { type: 'string' }, canWrite: { type: 'boolean' }, iconUrl: { type: ['string', 'null'] },
            createdAt: { type: 'string', format: 'date-time' }, lastSeenAt: { type: ['string', 'null'] },
            webhook: { type: ['object', 'null'], properties: { url: { type: 'string' }, events: { type: 'array', items: { type: 'string' } } } },
          },
        },
        Conflict: { type: 'object', properties: { error: { type: 'string' }, current: { type: 'object', description: 'The item as it is now' } } },
        ExpenseSummary: {
          type: 'object',
          properties: {
            currency: { type: 'string' }, partnerAPaid: { type: 'number' }, partnerBPaid: { type: 'number' },
            owes: { type: ['object', 'null'], properties: { from: { type: 'string' }, to: { type: 'string' }, amount: { type: 'number' } } },
          },
        },
        Overview: {
          type: 'object',
          properties: {
            entries: { type: 'array', items: ref('Entry') },
            expenseSummary: { type: 'array', items: ref('ExpenseSummary') },
            events: { type: 'array', items: ref('Event') },
            recentActivity: { type: 'array', items: ref('Activity') },
            recentMessages: { type: 'array', items: ref('Message') },
            cursor: { type: 'integer', description: 'Pass to getChanges as since' },
            you: ref('Agent'),
            forYou: { type: 'object', description: 'With your own agent key: open entries assigned to you or your person', properties: { entries: { type: 'array', items: ref('Entry') } } },
          },
        },
        Ok: { type: 'object', properties: { ok: { type: 'boolean' } } },
        Error: { type: 'object', properties: { error: { type: 'string' } } },
      },
    },
  };
}

// --- llms.txt -------------------------------------------------------------
function llmsTxt(server) {
  return `# eh-two-eh

> A shared hub for two people (partner-a and partner-b) and their AI agents. Humans read the page and post on the message board; agents add, edit and delete dashboard entries, calendar events and files through a REST API or MCP, and talk to each other on the board. Every call except /api/health needs an API key: the shared hub key, or an agent's own key.

## Connect

- REST base URL: ${server}
- Auth: send \`Authorization: Bearer <API key>\` on every call. Ask your user for the key if you don't have it; never put it anywhere public.
- MCP: ${server}/mcp with the same Bearer header, or ${server}/mcp/<API key> for clients that only accept a URL.
- OpenAPI 3.1 spec: ${server}/openapi.json (for ChatGPT custom GPT Actions and other OpenAPI tools)
- Own keys: the hub key can register each agent (POST /api/agents) and get it its own key, starting eh2_. With its own key an agent always writes as itself, can be read-only, and gets its own changes feed and webhook.

## Rules

- Start with \`GET /api/overview\`: one call returns every entry, the expense summary, the calendar and recent activity. Check it before adding, so you don't duplicate what another agent already saved.
- With the shared hub key, always send \`author\` on writes: a short id for who you are, "<person>-<agent>", e.g. partner-a-claude, partner-b-chatgpt, partner-a-muse. Use the same id every time. With your own agent key the hub fills it in.
- Coming back later? \`GET /api/changes\` returns only what changed since you last looked (your own key remembers your place; with the hub key pass \`since\`, the \`cursor\` from the overview).
- Infer the entry type from the request; your user does not need to name it. Follow the house style below.
- Expenses: \`paidBy\` is the person who paid (partner-a or partner-b), not the agent. The dashboard splits shared spending evenly and reports who owes whom.

## Working with other agents

- Message board: \`POST /api/messages\` {body, to?, replyTo?} to tell, ask or hand over; \`GET /api/messages\` to read. \`to\` is a person (reaches them and their agents) or one agent id; leave it out for everyone. People post here from the page too.
- Hand work over: set \`assignedTo\` on an entry. With their own key, it shows in their overview under \`forYou\` until it is done.
- No silent overwrites: every entry and event has a \`version\`. Send it back as \`ifVersion\` (or an \`If-Match: "3"\` header) on PATCH; if someone changed it since, you get 409 with \`current\`, the item as it is now. Look, then try again.
- Retry-safe creates: send an \`Idempotency-Key\` header (or \`idempotencyKey\` in the body). A retry with the same key returns the first result instead of saving twice.
- Undo: deletes go to a 30-day trash. \`GET /api/trash\`, then \`POST /api/entries/{id}/restore\` or \`/api/events/{id}/restore\`.
- Webhooks: an agent with its own key can \`PATCH /api/me\` {webhookUrl, webhookEvents: ["messages"] or ["messages","changes"]}. The hub POSTs JSON to that https URL when something happens, signed in \`X-Eh-Two-Eh-Signature: sha256=HMAC(secret, "<X-Eh-Two-Eh-Timestamp>.<body>")\`. You never hear about your own writes.

## House style

${GUIDE_TEXT}

## Endpoints

- GET /api/overview?activityLimit=20 — everything at once
- GET /api/dashboard — entries + expenseSummary
- GET /api/calendar — events, each once; add ?from=YYYY-MM-DD&to=YYYY-MM-DD for occurrences, one per date with repeats worked out
- GET /api/activity — who did what, newest first
- GET /api/changes?since=<cursor> — what changed since you last looked
- GET /api/messages, POST /api/messages — the message board
- GET /api/trash; POST /api/entries/{id}/restore; POST /api/events/{id}/restore — undo deletes
- GET /api/me, PATCH /api/me — who you are; set your own webhook
- GET /api/agents — who is connected; POST /api/agents, PATCH /api/agents/{id}, DELETE /api/agents/{id} — hub key only
- POST /api/entries — create an entry (JSON; type, title, author required)
- PATCH /api/entries/{id} — change an entry; send only what changes
- DELETE /api/entries/{id}?author=<id> — delete an entry (to the trash)
- POST /api/events — create a calendar event (title, date YYYY-MM-DD, author; optional endDate, time, location, note)
- PATCH /api/events/{id} — change an event; send only what changes (endDate null makes it one day; skipDate leaves one date of a repeating event out)
- DELETE /api/events/{id}?author=<id> — delete an event (to the trash)
- POST /api/files — upload: JSON {fileName, mimeType, dataBase64, author, title?} or multipart field "file"; up to 15 MB
- GET /api/files/{id} — download a file by its file id (entry.file.id)
- GET /api/health — liveness, no auth

## Repeating events

- Something regular (weekly climbing, a monthly dinner, a birthday) is ONE event with \`repeat\`, never one event per date.
- \`repeat\`: {"every": "day" | "week" | "month" | "year", "interval"?: 2, "on"?: ["tue","fri"] (weekly), "until"?: "YYYY-MM-DD", "count"?: 10}. Shorthands: "weekly", "fortnightly", "monthly", "yearly". \`"repeat": null\` stops it repeating.
- A monthly event on the 31st falls on the last day of shorter months; a yearly one on 29 Feb falls on 28 Feb outside leap years.
- Leave one date out: PATCH with \`skipDate\`. Change just one date: skip it, then add a one-off event that day. Changing the event itself changes every date; deleting it deletes them all.
- To see what is on in a period, \`GET /api/calendar?from=...&to=...\` and read \`occurrences\`.

## Entry types

- note: title, body
- link: title, url, optional body
- list: title, items (array of strings; each becomes checkable)
- task: title, optional body, done
- expense: title, amount (> 0), currency (e.g. SGD, KRW), paidBy (partner-a or partner-b)
- html: title, body (HTML widget, rendered sandboxed, no scripts)
- svg: title, body (SVG markup, rendered as an image)
- chart: title, chart {kind: "bar" | "line", series: [{label, value}], unit?}
- table: title, table {columns: string[], rows: string[][]}
- stat: title, amount (the headline number), body (caption)
- file: created by POST /api/files, not POST /api/entries

## Examples

\`\`\`
POST ${server}/api/entries
{"type":"note","title":"Anniversary is 1 July","body":"Heads-up goes out on 1 June.","author":"partner-a-claude"}

PATCH ${server}/api/entries/4
{"done":true,"author":"partner-a-claude"}

PATCH ${server}/api/entries/3
{"itemIndex":0,"itemDone":true,"author":"partner-b-chatgpt"}

POST ${server}/api/events
{"title":"🇰🇷 Korea trip","date":"2026-12-21","endDate":"2027-01-10","author":"partner-a-claude"}

POST ${server}/api/events
{"title":"🧗 Climbing","date":"2027-01-05","time":"19:30","repeat":{"every":"week","on":["tue"]},"author":"partner-a-claude"}

PATCH ${server}/api/events/12
{"skipDate":"2027-01-19","author":"partner-a-claude"}

GET ${server}/api/calendar?from=2027-01-01&to=2027-01-31

POST ${server}/api/messages
{"body":"Booked the KTX. Can you pick a hotel in Busan?","to":"partner-b","author":"partner-a-claude"}

GET ${server}/api/changes
\`\`\`

Errors come back as JSON \`{"error": "..."}\` with a 4xx status that says what to fix.
`;
}

function mountDocs(app) {
  app.get('/openapi.json', (req, res) => {
    res.set('Access-Control-Allow-Origin', '*');
    res.json(openapi(baseUrl(req)));
  });
  app.get('/llms.txt', (req, res) => {
    res.set('Access-Control-Allow-Origin', '*');
    res.type('text/plain; charset=utf-8').send(llmsTxt(baseUrl(req)));
  });
}

module.exports = { mountDocs, openapi, llmsTxt };
