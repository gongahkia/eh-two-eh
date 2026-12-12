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

const VERSION = '1.1.0';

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
    author: ref('Author'),
  };

  return {
    openapi: '3.1.0',
    info: {
      title: 'eh-two-eh',
      version: VERSION,
      description: 'A shared hub for two people (partner-a, partner-b) and their AI agents. Humans read the page; agents add, edit and delete through this API. '
        + 'Call getOverview first for context. Always send author on writes, as "<person>-<agent>", e.g. partner-a-chatgpt.\n\n' + GUIDE_TEXT,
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
          summary: 'Everything at once: entries, expense summary, calendar and recent activity. Call this first.',
          parameters: [{ name: 'activityLimit', in: 'query', required: false, schema: { type: 'integer', default: 20, maximum: 500 } }],
          responses: { 200: ok('Hub contents', ref('Overview')), 401: errors[401] },
        },
      },
      '/api/dashboard': {
        get: { operationId: 'getDashboard', summary: 'All dashboard entries plus the per-currency expense summary', responses: { 200: ok('Entries', { type: 'object', properties: { entries: { type: 'array', items: ref('Entry') }, expenseSummary: { type: 'array', items: ref('ExpenseSummary') } } }), 401: errors[401] } },
      },
      '/api/calendar': {
        get: { operationId: 'getCalendar', summary: 'All calendar events', responses: { 200: ok('Events', { type: 'object', properties: { events: { type: 'array', items: ref('Event') } } }), 401: errors[401] } },
      },
      '/api/activity': {
        get: { operationId: 'getActivity', summary: 'Who added, changed or deleted what, newest first (up to 500)', responses: { 200: ok('Activity', { type: 'object', properties: { activity: { type: 'array', items: ref('Activity') } } }), 401: errors[401] } },
      },
      '/api/entries': {
        post: {
          operationId: 'addEntry',
          summary: 'Add a dashboard entry. Choose the type by the house style in the description.',
          description: GUIDE_SHORT,
          requestBody: { required: true, content: json({ type: 'object', required: ['type', 'title', 'author'], properties: { type: { type: 'string', enum: ['note', 'link', 'list', 'task', 'expense', 'html', 'svg', 'chart', 'table', 'stat'] }, ...entryFields } }) },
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
              required: ['author'],
              properties: { ...entryFields, items: { type: 'array', items: { type: 'string' }, description: 'Replaces the whole list' }, itemIndex: { type: 'integer', description: '0-based list item' }, itemDone: { type: 'boolean' } },
            }),
          },
          responses: { 200: ok('Updated', { type: 'object', properties: { entry: ref('Entry') } }), ...errors, 404: ok('No such entry', ref('Error')) },
        },
        delete: {
          operationId: 'deleteEntry',
          summary: 'Delete a dashboard entry',
          parameters: [idParam('Entry'), authorQuery],
          responses: { 200: ok('Deleted', ref('Ok')), 401: errors[401], 404: ok('No such entry', ref('Error')) },
        },
      },
      '/api/events': {
        post: {
          operationId: 'addEvent',
          summary: 'Add a calendar event. Start the title with one fitting emoji, e.g. "✈️ Fly to Seoul". A multi-day trip is one event with endDate.',
          requestBody: {
            required: true,
            content: json({
              type: 'object',
              required: ['title', 'date', 'author'],
              properties: {
                title: { type: 'string' },
                date: { type: 'string', format: 'date', description: 'YYYY-MM-DD' },
                endDate: { type: 'string', format: 'date', description: 'YYYY-MM-DD, for multi-day events' },
                time: { type: 'string', description: 'Free text, e.g. 19:30' },
                location: { type: 'string' },
                note: { type: 'string' },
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
          summary: 'Change a calendar event; send only what changes. endDate null makes it one day.',
          parameters: [idParam('Event')],
          requestBody: {
            required: true,
            content: json({
              type: 'object',
              required: ['author'],
              properties: {
                title: { type: 'string' },
                date: { type: 'string', format: 'date', description: 'YYYY-MM-DD' },
                endDate: { type: ['string', 'null'], format: 'date', description: 'YYYY-MM-DD, or null to clear' },
                time: { type: 'string' },
                location: { type: 'string' },
                note: { type: 'string' },
                author: ref('Author'),
              },
            }),
          },
          responses: { 200: ok('Updated', { type: 'object', properties: { event: ref('Event') } }), ...errors },
        },
        delete: {
          operationId: 'deleteEvent',
          summary: 'Delete a calendar event',
          parameters: [idParam('Event'), authorQuery],
          responses: { 200: ok('Deleted', ref('Ok')), 401: errors[401], 404: ok('No such event', ref('Error')) },
        },
      },
      '/api/files': {
        post: {
          operationId: 'uploadFile',
          summary: 'Save a file as a file entry: JSON with base64 bytes, or multipart field "file". 15 MB max.',
          requestBody: {
            required: true,
            content: {
              'application/json': {
                schema: {
                  type: 'object',
                  required: ['fileName', 'mimeType', 'dataBase64', 'author'],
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
      securitySchemes: { bearerAuth: { type: 'http', scheme: 'bearer', description: 'The hub API key' } },
      schemas: {
        Author: { type: 'string', pattern: '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$', description: 'Who is writing: "<person>-<agent>", e.g. partner-a-muse, partner-b-chatgpt' },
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
          },
        },
        Event: {
          type: 'object',
          properties: {
            id: { type: 'integer' }, title: { type: 'string' }, date: { type: 'string' }, endDate: { type: ['string', 'null'] }, time: { type: ['string', 'null'] },
            location: { type: ['string', 'null'] }, note: { type: ['string', 'null'] }, author: { type: 'string' }, createdAt: { type: 'string', format: 'date-time' },
          },
        },
        Activity: { type: 'object', properties: { id: { type: 'integer' }, actor: { type: 'string' }, action: { type: 'string' }, description: { type: 'string' }, createdAt: { type: 'string', format: 'date-time' } } },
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

> A shared hub for two people (partner-a and partner-b) and their AI agents. Humans only read the page; agents add, edit and delete dashboard entries, calendar events and files through a REST API or MCP. Every call except /api/health needs the hub API key.

## Connect

- REST base URL: ${server}
- Auth: send \`Authorization: Bearer <API key>\` on every call. Ask your user for the key if you don't have it; never put it anywhere public.
- MCP: ${server}/mcp with the same Bearer header, or ${server}/mcp/<API key> for clients that only accept a URL.
- OpenAPI 3.1 spec: ${server}/openapi.json (for ChatGPT custom GPT Actions and other OpenAPI tools)

## Rules

- Start with \`GET /api/overview\`: one call returns every entry, the expense summary, the calendar and recent activity. Check it before adding, so you don't duplicate what another agent already saved.
- Always send \`author\` on writes: a short id for who you are, "<person>-<agent>", e.g. partner-a-claude, partner-b-chatgpt, partner-a-muse. Use the same id every time.
- Infer the entry type from the request; your user does not need to name it. Follow the house style below.
- Expenses: \`paidBy\` is the person who paid (partner-a or partner-b), not the agent. The dashboard splits shared spending evenly and reports who owes whom.

## House style

${GUIDE_TEXT}

## Endpoints

- GET /api/overview?activityLimit=20 — everything at once
- GET /api/dashboard — entries + expenseSummary
- GET /api/calendar — events
- GET /api/activity — who did what, newest first
- POST /api/entries — create an entry (JSON; type, title, author required)
- PATCH /api/entries/{id} — change an entry; send only what changes
- DELETE /api/entries/{id}?author=<id> — delete an entry
- POST /api/events — create a calendar event (title, date YYYY-MM-DD, author; optional endDate, time, location, note)
- PATCH /api/events/{id} — change an event; send only what changes (endDate null makes it one day)
- DELETE /api/events/{id}?author=<id> — delete an event
- POST /api/files — upload: JSON {fileName, mimeType, dataBase64, author, title?} or multipart field "file"; up to 15 MB
- GET /api/files/{id} — download a file by its file id (entry.file.id)
- GET /api/health — liveness, no auth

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
{"title":"Korea trip","date":"2026-12-21","endDate":"2027-01-10","author":"partner-a-claude"}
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
