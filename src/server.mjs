import crypto from 'node:crypto';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import express from 'express';
import { z } from 'zod';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/streamableHttp.js';
import { openStore } from './store.mjs';
import { makeFactory } from './factory.mjs';

// Sim Hours signs every call: X-SimHours-Signature: t=<unix>,v1=<hex HMAC-SHA256 of "<t>.<raw body>"> and Authorization: Bearer <secret>.
export function verify(secret, headers, raw, now = Date.now()) {
  const bearer = (headers.authorization || '').replace(/^Bearer\s+/i, '');
  const sig = Object.fromEntries(
    String(headers['x-simhours-signature'] || '')
      .split(',')
      .map((p) => p.split('='))
  );
  if (!secret || bearer.length !== secret.length || !crypto.timingSafeEqual(Buffer.from(bearer), Buffer.from(secret))) {
    return 'bad bearer token';
  }
  if (!sig.t || !sig.v1 || Math.abs(now / 1000 - Number(sig.t)) > 300) {
    return 'stale or missing signature';
  }
  const want = crypto.createHmac('sha256', secret).update(`${sig.t}.${raw}`).digest('hex');
  return want.length === sig.v1.length && crypto.timingSafeEqual(Buffer.from(want), Buffer.from(sig.v1))
    ? null
    : 'bad signature';
}

const asText = (obj) => ({ content: [{ type: 'text', text: JSON.stringify(obj) }], structuredContent: obj });

function withTimeout(promise, ms, label) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`${label} timed out after ${ms}ms`)), ms);
    }),
  ]).finally(() => clearTimeout(timer));
}

export function createApp({ secret = process.env.REGISTRATION_SECRET, store = openStore(), makeWorld, describeInfo } = {}) {
  const factory = makeFactory({ store, makeWorld, describeInfo });
  const deliverTimeoutMs = Number(process.env.DELIVER_TIMEOUT_MS || 55_000);

  const buildMcp = () => {
    const s = new McpServer({ name: 'verified-delivery-harness', version: '0.1.0' });

    s.registerTool(
      'describe',
      { description: 'Describe this harness (Factory contract v1).', inputSchema: {} },
      async () => asText(factory.describe())
    );

    s.registerTool(
      'submit_order',
      {
        description: 'Receive a client order (new_product or change). Works in the background.',
        inputSchema: {
          order_id: z.string(),
          run_id: z.string().optional(),
          kind: z.enum(['new_product', 'change']),
          product_id: z.string().optional(),
          client_name: z.string().optional(),
          request_text: z.string(),
          world: z
            .object({
              mcp_url: z.string(),
              factory_token: z.string(),
              app_token: z.string(),
              expires_at: z.string().optional(),
            })
            .passthrough(),
          virtual_now: z.string().optional(),
          model_gateway: z.any().optional(),
        },
      },
      async (a) => asText(factory.submitOrder(a))
    );

    s.registerTool(
      'order_status',
      { description: 'State of an order.', inputSchema: { order_id: z.string() } },
      async ({ order_id }) => asText(factory.orderStatus(order_id))
    );

    s.registerTool(
      'deliver',
      {
        description: "Deliver one live request to the product's live version.",
        inputSchema: {
          product_id: z.string(),
          request_id: z.string(),
          kind: z.string(),
          virtual_now: z.string(),
          payload: z.any().optional(),
        },
      },
      async (a) => {
        try {
          const res = await withTimeout(factory.deliver(a), deliverTimeoutMs, `deliver(${a.request_id})`);
          return asText(res);
        } catch (e) {
          store.log('errors', { request: a.request_id, product_id: a.product_id, error: String(e.stack) });
          return { isError: true, content: [{ type: 'text', text: String(e.message) }] };
        }
      }
    );

    return s;
  };

  const app = express();
  app.get('/healthz', (_q, r) => r.json({ ok: true }));

  app.post('/mcp', express.raw({ type: '*/*', limit: '2mb' }), async (req, res) => {
    const raw = req.body?.toString('utf8') ?? '';
    const why = verify(secret, req.headers, raw);
    store.log('requests', { ok: !why, why, body: raw.slice(0, 1500) });
    if (why) return res.status(401).json({ error: why });

    const server = buildMcp();
    const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined });
    res.on('close', () => {
      transport.close();
      server.close();
    });
    await server.connect(transport);
    await transport.handleRequest(req, res, raw ? JSON.parse(raw) : undefined);
  });

  app.all('/mcp', (_q, r) => r.status(405).json({ error: 'POST only' }));
  return { app, store, factory };
}

const isMain = process.argv[1] && path.resolve(fileURLToPath(import.meta.url)) === path.resolve(process.argv[1]);
if (isMain) {
  if (!process.env.REGISTRATION_SECRET) {
    console.error('Set REGISTRATION_SECRET (shown once by Sim Hours when you register).');
    process.exit(1);
  }
  const port = Number(process.env.PORT || 3000);
  createApp().app.listen(port, () => console.log(`front door on :${port}/mcp`));
}
