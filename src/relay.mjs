import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import { Agent, setGlobalDispatcher } from 'undici';
import { openStore } from './store.mjs';
import { createApp } from './server.mjs';

const RELAY_URL = 'https://simhours.10academy.org/api/mcp/relay';

const asData = (result) => {
  if (result?.structuredContent != null) return result.structuredContent;
  const text = (result?.content || [])
    .filter((content) => content.type === 'text')
    .map((content) => content.text)
    .join('');
  if (!text) return result;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
};

const unwrapItem = (value) => {
  const data = asData(value);
  if (!data) return null;
  if (typeof data === 'object' && Object.prototype.hasOwnProperty.call(data, 'item')) return data.item ?? null;
  if (data.message) return data.message;
  if (data.next) return data.next;
  return data;
};

const firstDefined = (...values) => values.find((value) => value !== undefined && value !== null);
const headerValue = (headers, name) => {
  if (!headers || typeof headers !== 'object') return undefined;
  const target = name.toLowerCase();
  for (const [k, v] of Object.entries(headers)) {
    if (k.toLowerCase() === target) return v;
  }
  return undefined;
};
const parseBody = (val) => {
  if (val && typeof val === 'object' && !Array.isArray(val)) return val;
  if (typeof val === 'string') {
    try {
      const parsed = JSON.parse(val);
      return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
    } catch {
      return {};
    }
  }
  return {};
};
const sensitiveField = /(?:secret|token|key|password|authorization|signature|credential)/i;

export function redactRelayItem(value, relayKey) {
  if (Array.isArray(value)) return value.map((item) => redactRelayItem(item, relayKey));
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [
      key,
      sensitiveField.test(key) ? '[REDACTED]' : redactRelayItem(item, relayKey),
    ]));
  }
  if (typeof value === 'string') {
    const withRelayKeyRedacted = relayKey ? value.split(relayKey).join('[REDACTED]') : value;
    return withRelayKeyRedacted
      .replace(/\bBearer\s+[^\s"'`]+/gi, 'Bearer [REDACTED]')
      .replace(/\bwhsec_[A-Za-z0-9_-]+\b/gi, '[REDACTED]');
  }
  return value;
}

export function makeRelay({ relayKey = process.env.RELAY_KEY, store = openStore(), makeWorld, describeInfo, relayUrl = RELAY_URL, connectClient, maxConcurrent = 4 } = {}) {
  if (!relayKey) throw new Error('Set RELAY_KEY (shown for the Sim Hours relay endpoint).');

  const { factory } = createApp({ store, makeWorld, describeInfo });
  store.s.relay_results ||= {};
  store.save();
  const relayDispatcher = new Agent({ connect: { timeout: 30_000 } });

  const dedupeKey = (item) => {
    const args = item?.args && typeof item.args === 'object' ? item.args : {};
    const payload = item?.payload && typeof item.payload === 'object' ? item.payload : {};
    const runId = firstDefined(item?.run_id, args.run_id);
    const runPrefix = runId !== undefined && runId !== null && String(runId).length ? `${String(runId)}:` : '';
    if (item?.kind === 'call') {
      const name = item.tool ?? item.name;
      if (name === 'submit_order' || name === 'submitOrder') {
        const orderId = firstDefined(item.order_id, args.order_id);
        if (orderId === undefined || orderId === null) return null;
        const scope = runPrefix ? `${runPrefix}${String(orderId)}` : String(orderId);
        return [`call:submit_order:${scope}`];
      }
      if (name === 'deliver') {
        const requestId = firstDefined(item.request_id, args.request_id);
        return requestId === undefined || requestId === null ? null : [`call:${name}:${runPrefix}${String(requestId)}`];
      }
      return null;
    }
    if (item?.kind !== 'webhook') return null;
    const body = parseBody(firstDefined(item?.body, item?.raw_body, args.body));
    const webhookId = firstDefined(
      headerValue(item?.headers, 'webhook-id'),
      headerValue(args?.headers, 'webhook-id'),
      item?.['webhook-id'],
      item?.webhook_id,
      body['webhook-id'],
      body.webhook_id,
      payload['webhook-id'],
      payload.webhook_id,
    );
    const ids = [
      webhookId,
      firstDefined(item?.request_id, args.request_id, payload.request_id),
      firstDefined(item?.order_id, args.order_id, payload.order_id),
    ].filter((id) => id !== undefined && id !== null && String(id).length);
    return ids.length ? ids.map((id) => `webhook:${runPrefix}${String(id)}`) : null;
  };

  const cachedResult = (keys) => {
    if (!keys) return undefined;
    for (const key of keys) {
      if (Object.prototype.hasOwnProperty.call(store.s.relay_results, key)) {
        return store.s.relay_results[key];
      }
    }
    return undefined;
  };

  const remember = (keys, result) => {
    if (!keys) return;
    for (const key of keys) store.s.relay_results[key] = result;
    store.save();
  };

  const routeCall = async (item) => {
    const name = item.tool ?? item.name;
    const args = item.args ?? {};
    switch (name) {
      case 'describe':
        return factory.describe();
      case 'submit_order':
      case 'submitOrder':
        return factory.submitOrder(args);
      case 'order_status':
      case 'orderStatus':
        return factory.orderStatus(args.order_id);
      case 'deliver':
        return factory.deliver(args);
      default:
        throw new Error(`Unknown call name: ${String(name)}`);
    }
  };

  const webhookResult = async (item) => {
    store.log('webhooks', redactRelayItem(item, relayKey));
    const args = item.args && typeof item.args === 'object' ? item.args : {};
    const body = parseBody(firstDefined(item.body, item.raw_body, args.body));
    const payload = item.payload && typeof item.payload === 'object'
      ? item.payload
      : args.payload && typeof args.payload === 'object'
        ? args.payload
        : body;
    const webhookId = firstDefined(
      headerValue(item.headers, 'webhook-id'),
      headerValue(args.headers, 'webhook-id'),
      item['webhook-id'],
      item.webhook_id,
      body['webhook-id'],
      body.webhook_id,
      payload['webhook-id'],
      payload.webhook_id,
    );
    const kind = String(firstDefined(
      body.type,
      body.event,
      body.event_type,
      item.event,
      item.kind_name,
      item.type,
      args.kind,
      payload.type,
      payload.kind,
      payload.event_type,
      '',
    ));
    const webhookKind = kind === 'approval.decided' || kind === 'refund.settled' ? kind : '';

    if (!webhookKind) throw new Error(`Unknown webhook kind: ${kind}`);

    const data = body.data && typeof body.data === 'object'
      ? body.data
      : payload.data && typeof payload.data === 'object'
        ? payload.data
        : payload;
    const virtualNow = firstDefined(
      item.virtual_now,
      args.virtual_now,
      body.timestamp,
      payload.timestamp,
      payload.virtual_now,
      item.sent_at,
      new Date().toISOString(),
    );
    const requestId = firstDefined(
      webhookId,
      item.request_id,
      args.request_id,
      data.request_id,
      payload.request_id,
      `${webhookKind}:${data.event_id || data.id || payload.event_id || payload.id || 'unknown'}`,
    );
    const deliverPayload = {
      ...payload,
      ...data,
      ...(body.type ? { type: body.type } : {}),
      ...(body.timestamp ? { timestamp: body.timestamp } : {}),
      ...(body.data && typeof body.data === 'object' ? { data: body.data } : {}),
      ...(webhookId ? { 'webhook-id': webhookId, event_id: webhookId } : {}),
    };
    return factory.deliver({
      product_id: firstDefined(item.product_id, args.product_id, data.product_id, payload.product_id, 'refund-desk'),
      request_id: String(requestId),
      kind: webhookKind,
      virtual_now: String(virtualNow),
      payload: deliverPayload,
    });
  };

  const probeResult = (item) => {
    const candidates = [
      item.output,
      item.response,
      item.answer,
      item.probe_output,
      item.args?.output,
      item.args?.response,
      item.args?.answer,
      item.payload?.output,
      item.payload?.response,
      item.payload?.answer,
      item.payload?.probe_output,
      item.probe,
    ];
    const explicit = candidates.find((value) => value !== undefined);
    if (explicit !== undefined) return explicit;
    return {
      ok: true,
      relay: 'verified-delivery-harness',
      pid: process.pid,
      uptime_s: Math.round(process.uptime()),
    };
  };

  const processItem = async (item) => {
    if (!item || typeof item !== 'object') throw new Error('Inbox item is missing');

    const keys = dedupeKey(item);
    const cached = cachedResult(keys);
    if (cached !== undefined) return cached;

    let result;
    switch (item.kind) {
      case 'call':
        result = await routeCall(item);
        break;
      case 'health':
        result = factory.describe();
        break;
      case 'webhook':
        result = await webhookResult(item);
        break;
      case 'probe':
        result = probeResult(item);
        break;
      default:
        throw new Error(`Unknown item kind: ${String(item.kind)}`);
    }

    remember(keys, result);
    return result;
  };

  let client;
  let transport;

  const connect = async () => {
    if (connectClient) {
      client = await connectClient();
      console.log('relay connected');
      return;
    }
    setGlobalDispatcher(relayDispatcher);
    client = new Client({ name: 'verified-delivery-harness-relay', version: '0.1.0' });
    transport = new StreamableHTTPClientTransport(new URL(relayUrl), {
      requestInit: { headers: { Authorization: `Bearer ${relayKey}` } },
    });
    await client.connect(transport);
    console.log('relay connected');
  };

  const callTool = async (name, args = {}) => {
    const result = await client.callTool({ name, arguments: args });
    if (result.isError) {
      const message = (result.content || [])
        .filter((content) => content.type === 'text')
        .map((content) => content.text)
        .join('');
      throw new Error(`${name}: ${message || 'MCP tool returned an error.'}`);
    }
    return asData(result);
  };

  let running = false;
  const run = async () => {
    running = true;
    let reconnectAttempt = 0;
    let lastReconnectError;
    while (running) {
      try {
        await connect();
        lastReconnectError = undefined;
        const inFlight = new Set();
        const activeIds = new Set();
        const handleItem = async (item, messageId, pollMs) => {
          const startedAt = Date.now();
          try {
            console.log('RELAY INBOX ITEM:', JSON.stringify({
              kind: item.kind,
              tool: item.tool ?? item.name,
              poll_ms: pollMs,
              deadline: item.deadline,
            }));
            const output = await processItem(item);
            const processedAt = Date.now();
            const reply = await callTool('endpoint_reply', { message_id: messageId, output });
            const repliedAt = Date.now();
            console.log('RELAY ITEM RESULT:', JSON.stringify({
              kind: item.kind,
              tool: item.tool ?? item.name,
              reply_status: reply?.status,
              process_ms: processedAt - startedAt,
              reply_ms: repliedAt - processedAt,
              elapsed_ms: Date.now() - startedAt,
            }));
          } catch (error) {
            try {
              await callTool('endpoint_reply', { message_id: messageId, error: String(error?.message || error) });
            } catch (replyError) {
              console.error('relay reply failed:', redactRelayItem(String(replyError?.message || replyError), relayKey));
            }
          } finally {
            activeIds.delete(messageId);
          }
        };

        try {
          while (running) {
            if (inFlight.size >= maxConcurrent) {
              await Promise.race(inFlight);
              continue;
            }
            const pollStartedAt = Date.now();
            const next = await callTool('endpoint_inbox_next', { wait_s: 5 });
            const pollMs = Date.now() - pollStartedAt;
            reconnectAttempt = 0;
            const item = unwrapItem(next);
            if (!item) continue;
            console.log('RAW RELAY ITEM:', JSON.stringify(redactRelayItem(item, relayKey), null, 2));
            const messageId = firstDefined(item.message_id, item.id, item.message?.id);
            if (!messageId) throw new Error('Inbox item is missing message_id');

            const ack = await callTool('endpoint_inbox_ack', { message_id: messageId });
            console.log('RELAY ACK RESULT:', JSON.stringify({ status: ack?.status }));

            if (activeIds.has(messageId)) continue;
            activeIds.add(messageId);
            const task = handleItem(item, messageId, pollMs).finally(() => inFlight.delete(task));
            inFlight.add(task);
          }
        } finally {
          if (inFlight.size) await Promise.allSettled(inFlight);
        }
      } catch (error) {
        if (!running) break;
        const reason = redactRelayItem(
          `${error?.name || 'Error'}: ${error?.cause?.code || error?.code || ''} ${error?.cause?.message || error?.message || String(error)}`,
          relayKey,
        );
        if (reason !== lastReconnectError) console.error('relay loop error:', reason);
        lastReconnectError = reason;
        try {
          await client?.close?.();
        } catch (closeError) {
          console.error('relay close failed:', closeError);
        }
        client = undefined;
        transport = undefined;
        const delay = Math.min(30_000, 1_000 * (2 ** reconnectAttempt));
        reconnectAttempt += 1;
        await new Promise((resolve) => setTimeout(resolve, delay));
      }
    }
  };

  let dispatcherClosed = false;
  const stop = async () => {
    running = false;
    await client?.close?.();
    if (!dispatcherClosed) {
      dispatcherClosed = true;
      await relayDispatcher.close().catch(() => {});
    }
  };

  return { processItem, run, stop, factory, store };
}

const isMain = process.argv[1] && path.resolve(fileURLToPath(import.meta.url)) === path.resolve(process.argv[1]);
if (isMain) {
  if (process.env.RELAY_KEY) {
    const relay = makeRelay();
    const stop = () => relay.stop().finally(() => process.exit(0));
    process.once('SIGINT', stop);
    process.once('SIGTERM', stop);
    relay.run().catch((error) => {
      console.error(error);
      process.exit(1);
    });
  } else {
    if (!process.env.REGISTRATION_SECRET) {
      console.error('Set RELAY_KEY for relay mode or REGISTRATION_SECRET for server mode.');
      process.exit(1);
    }
    const port = Number(process.env.PORT || 3000);
    createApp().app.listen(port, () => console.log(`front door on :${port}/mcp`));
  }
}
