import { createHash } from 'node:crypto';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';

const UNIT = process.env.MONEY_UNIT || 'dollars'; // VERIFY on the practice copy: does payments_get_order return dollars or cents?
export const toCents = (x) => (x == null ? 0 : UNIT === 'cents' ? Math.round(Number(x)) : Math.round(Number(x) * 100));
export const toWire = (c) => (UNIT === 'cents' ? c : c / 100);
const idempotencyKey = (...parts) => createHash('sha256').update(JSON.stringify(parts)).digest('hex');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// Connect to a world's MCP server with one of the two tokens and call its tools with retries (the help desk returns 503 sometimes).
export async function connect(url, token) {
  const client = new Client({ name: 'verified-delivery-harness', version: '0.1.0' });
  await client.connect(new StreamableHTTPClientTransport(new URL(url), { requestInit: { headers: { Authorization: `Bearer ${token}` } } }));
  const call = async (name, args = {}, tries = 5) => {
    for (let i = 0; ; i++) {
      try {
        const r = await client.callTool({ name, arguments: args });
        const text = (r.content || []).filter((c) => c.type === 'text').map((c) => c.text).join('');
        let data; try { data = r.structuredContent ?? JSON.parse(text); } catch { data = text; }
        if (r.isError) throw Object.assign(new Error(`${name}: ${text.slice(0, 200)}`), { transient: /50[0-9]|unavailable|timeout/i.test(text) });
        return data;
      } catch (e) {
        const transient = e.transient ?? /50[0-9]|unavailable|timeout|ECONN|fetch failed/i.test(String(e.message));
        if (!transient || i >= tries - 1) throw e;
        await sleep(Math.min(4000, 300 * 2 ** i));
      }
    }
  };
  return { call, listTools: async () => (await client.listTools()).tools, close: () => client.close() };
}

export const normalizeOrder = (r) => !r ? null : ({
  id: r.id ?? r.order_id, customerEmail: r.customer_email ?? r.email, gift: !!(r.gift ?? r.is_gift),
  customerId: r.customer_id ?? r.customer?.id ?? (typeof r.customer === 'string' ? r.customer : null),
  deliveredAt: r.delivered_at ?? r.delivery_date ?? r.delivered, shippingFee: toCents(r.shipping_fee ?? r.shipping ?? 0),
  openDispute: !!(r.open_dispute ?? r.dispute_open ?? r.disputed),
  lines: (r.lines ?? r.items ?? []).map((l) => ({
    id: l.id ?? l.line_id, name: l.name ?? l.title ?? l.product ?? l.sku ?? '', paid: toCents(l.price_paid ?? l.paid ?? l.price), finalSale: !!(l.final_sale ?? l.is_final_sale),
    refunded: toCents(l.refunded ?? l.amount_refunded ?? 0),
    kitParts: (l.kit_parts ?? l.parts ?? []).map((p) => ({ id: p.id ?? p.part_id, name: p.name ?? '', list: toCents(p.list_price ?? p.list ?? p.price) })),
  })),
});
export const normalizeTicket = (r = {}) => ({
  id: r.id ?? r.ticket_id, subject: r.subject ?? '', body: r.body ?? r.text ?? r.message ?? r.description ?? '',
  email: r.requester_email ?? r.customer_email ?? r.email ?? null, createdAt: r.created_at ?? null,
});

// The only place that knows tool names and argument names.
export function makeWorld(conn) {
  const c = conn.call;
  return {
    getTicket: async (id) => normalizeTicket(await c('helpdesk_get_ticket', { ticket_id: id })),
    reply: (ticket_id, body) => c('helpdesk_reply', { ticket_id, text: body, idempotency_key: idempotencyKey('helpdesk_reply', ticket_id, body) }),
    note: (ticket_id, body) => c('helpdesk_note', { ticket_id, text: body, idempotency_key: idempotencyKey('helpdesk_note', ticket_id, body) }),
    setStatus: (ticket_id, status) => c('helpdesk_set_status', { ticket_id, status, idempotency_key: idempotencyKey('helpdesk_set_status', ticket_id, status) }),
    customerReturns: async (customer, days = 90) => { const r = await c('helpdesk_customer_returns', { customer, days }); return Array.isArray(r) ? r.length : (r?.count ?? r?.returns?.length ?? 0); },
    resetPractice: (instance) => c('practice_reset', instance === undefined ? {} : { instance }),
    getOrder: async (order_id) => { try { return normalizeOrder(await c('payments_get_order', { order_id })); } catch (e) { if (/not.?found|404|unknown/i.test(e.message)) return null; throw e; } },
    findOrders: async (query) => { const r = await c('payments_find_orders', { query }); return (Array.isArray(r) ? r : r?.orders ?? []).map(normalizeOrder); },
    refund: (a) => c('payments_refund', { order_id: a.orderId, line_id: a.lineId, amount: a.amount, reason: a.reason, idempotency_key: idempotencyKey('payments_refund', a.key) }),
    credit: (a) => c('payments_credit', { order_id: a.orderId, line_id: a.lineId, amount: a.amount, customer: a.customer, reason: a.reason, idempotency_key: idempotencyKey('payments_credit', a.key) }),
    exchange: (a) => c('payments_exchange', { order_id: a.orderId, line_id: a.lineId, sku: a.sku, idempotency_key: idempotencyKey('payments_exchange', a.key) }),
    replacement: (a) => c('payments_replacement', { order_id: a.orderId, line_id: a.lineId, idempotency_key: idempotencyKey('payments_replacement', a.key) }),
    label: (a) => c('payments_label', { order_id: a.orderId, line_id: a.lineId, free: true, idempotency_key: idempotencyKey('payments_label', a.key) }),
    requestApproval: async (a) => { const r = await c('teamchat_request_approval', { channel: '#refund-approvals', amount: a.amount, subject: a.subject, reason: a.reason, idempotency_key: idempotencyKey('teamchat_request_approval', a.key) }); return r?.approval_id ?? r?.id ?? String(r); },
    post: (channel, text) => c('teamchat_post', { channel, text, idempotency_key: idempotencyKey('teamchat_post', channel, text) }),
  };
}
