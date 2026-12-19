import { createHash } from 'node:crypto';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';

const defaultUnit = () => process.env.MONEY_UNIT || 'dollars';
export const toCents = (x, unit = defaultUnit()) => (x == null ? 0 : unit === 'cents' ? Math.round(Number(x)) : Math.round(Number(x) * 100));
export const toWire = (c, unit = defaultUnit()) => (unit === 'cents' ? c : c / 100);
const idempotencyKey = (...parts) => createHash('sha256').update(JSON.stringify(parts)).digest('hex');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export function inferMoneyUnit(order, tools = []) {
  if (process.env.MONEY_UNIT) return process.env.MONEY_UNIT;
  const nums = [];
  if (order) {
    const ship = order.shipping_fee ?? order.shipping;
    if (ship != null) nums.push(Number(ship));
    for (const l of order.lines ?? order.items ?? []) {
      const p = l.price_paid ?? l.paid ?? l.price;
      if (p != null) nums.push(Number(p));
      const ref = l.refunded ?? l.amount_refunded;
      if (ref != null) nums.push(Number(ref));
    }
  }
  const finite = nums.filter((n) => Number.isFinite(n) && n > 0);
  if (finite.some((n) => !Number.isInteger(n))) return 'dollars';
  const payTool = tools.find((t) => ['payments_refund', 'payments_credit', 'payments_issue_credit', 'teamchat_request_approval'].includes(t.name));
  const amtType = payTool?.inputSchema?.properties?.amount?.type;
  const amtDesc = payTool?.inputSchema?.properties?.amount?.description || '';
  if (amtType === 'integer' || /minor|cent|pence/i.test(amtDesc)) return 'cents';
  if (finite.some((n) => n >= 500)) return 'cents';
  return 'dollars';
}

export function inferWireUnit(tools = []) {
  const payTool = tools.find((t) => ['payments_refund', 'payments_credit', 'payments_issue_credit', 'teamchat_request_approval'].includes(t.name));
  return payTool?.inputSchema?.properties?.amount?.type === 'number' ? 'dollars' : 'cents';
}

export const EXPECTED_WORLD_TOOLS = {
  helpdesk_get_ticket: { params: ['ticket_id'] },
  helpdesk_reply: { params: ['ticket_id', 'text', 'idempotency_key'] },
  helpdesk_note: { params: ['ticket_id', 'text', 'idempotency_key'] },
  helpdesk_set_status: { params: ['ticket_id', 'status', 'idempotency_key'], statuses: ['solved', 'waiting_on_customer', 'with_person'] },
  helpdesk_customer_returns: { params: ['customer', 'days'] },
  practice_reset: { params: ['instance'] },
  payments_get_order: { params: ['order_id'] },
  payments_find_orders: { params: ['query'] },
  payments_refund: { params: ['order_id', 'line_id', 'amount', 'reason', 'idempotency_key'] },
  payments_credit: { params: ['order_id', 'line_id', 'amount', 'customer', 'reason', 'idempotency_key'] },
  payments_exchange: { params: ['order_id', 'line_id', 'sku', 'idempotency_key'] },
  payments_replacement: { params: ['order_id', 'line_id', 'idempotency_key'] },
  payments_label: { params: ['order_id', 'line_id', 'free', 'idempotency_key'] },
  teamchat_request_approval: { params: ['channel', 'amount', 'subject', 'reason', 'idempotency_key'] },
  teamchat_post: { params: ['channel', 'text', 'idempotency_key'] },
};

export function validateWorldTools(tools = []) {
  if (!Array.isArray(tools) || !tools.length) return [];
  const byName = new Map(tools.map((t) => [t.name, t]));
  const mismatches = [];
  for (const [name, spec] of Object.entries(EXPECTED_WORLD_TOOLS)) {
    const tool = byName.get(name);
    if (!tool) {
      mismatches.push({ tool: name, error: `Missing tool "${name}" in world tools` });
      continue;
    }
    const schema = tool.inputSchema || {};
    const props = schema.properties || {};
    const required = schema.required || [];
    for (const param of spec.params) {
      if (!(param in props)) {
        mismatches.push({ tool: name, param, error: `Tool "${name}" missing argument "${param}" (actual: ${Object.keys(props).join(', ')})` });
      }
    }
    for (const req of required) {
      if (!spec.params.includes(req)) {
        mismatches.push({ tool: name, param: req, error: `Tool "${name}" requires unexpected argument "${req}"` });
      }
    }
    if (spec.statuses && Array.isArray(props.status?.enum)) {
      for (const st of spec.statuses) {
        if (!props.status.enum.includes(st)) {
          mismatches.push({ tool: name, status: st, allowed: props.status.enum, error: `Tool "${name}" status "${st}" not in allowed enum [${props.status.enum.join(', ')}]` });
        }
      }
    }
  }
  return mismatches;
}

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
        // Sim Hours worlds wrap every result as {ok, data, error, grade}: unwrap it, and treat ok:false as an error.
        if (data && typeof data === 'object' && !Array.isArray(data) && 'ok' in data && ('data' in data || 'error' in data)) {
          if (data.ok === false) { const msg = JSON.stringify(data.error ?? data).slice(0, 200); throw Object.assign(new Error(`${name}: ${msg}`), { transient: /50[0-9]|unavailable|timeout|brownout/i.test(msg) }); }
          return data.data;
        }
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

export const normalizeOrder = (r, unit = defaultUnit()) => !r ? null : ({
  id: r.id ?? r.order_id, customerEmail: r.customer_email ?? r.email, gift: !!(r.gift ?? r.is_gift),
  customerId: r.customer_id ?? r.customer?.id ?? (typeof r.customer === 'string' ? r.customer : null),
  deliveredAt: r.delivered_at ?? r.delivery_date ?? r.delivered, shippingFee: toCents(r.shipping_fee ?? r.shipping ?? 0, unit),
  openDispute: !!(r.open_dispute ?? r.dispute_open ?? r.disputed),
  lines: (r.lines ?? r.items ?? []).map((l) => ({
    id: l.id ?? l.line_id, name: l.name ?? l.title ?? l.product ?? l.sku ?? '', paid: toCents(l.price_paid ?? l.paid ?? l.price, unit), finalSale: !!(l.final_sale ?? l.is_final_sale),
    refunded: toCents(l.refunded ?? l.amount_refunded ?? 0, unit),
    kitParts: (l.kit_parts ?? l.parts ?? []).map((p) => ({ id: p.id ?? p.part_id, name: p.name ?? '', list: toCents(p.list_price ?? p.list ?? p.price, unit) })),
  })),
});
export const normalizeTicket = (r = {}) => ({
  id: r.id ?? r.ticket_id, subject: r.subject ?? '', body: r.body ?? r.text ?? r.message ?? r.description ?? '',
  email: r.requester_email ?? r.customer_email ?? r.email ?? null, createdAt: r.created_at ?? null,
});

// The only place that knows tool names and argument names.
export function makeWorld(conn, opts = {}) {
  const c = conn.call;
  const unit = opts.moneyUnit || defaultUnit();
  const wireUnit = opts.wireUnit || 'cents';
  const wireAmt = (cents) => (wireUnit === 'dollars' ? toWire(cents, 'dollars') : cents);
  return {
    getTicket: async (id) => normalizeTicket(await c('helpdesk_get_ticket', { ticket_id: id })),
    reply: (ticket_id, body) => c('helpdesk_reply', { ticket_id, text: body, idempotency_key: idempotencyKey('helpdesk_reply', ticket_id, body) }),
    note: (ticket_id, body) => c('helpdesk_note', { ticket_id, text: body, idempotency_key: idempotencyKey('helpdesk_note', ticket_id, body) }),
    setStatus: (ticket_id, status) => c('helpdesk_set_status', { ticket_id, status, idempotency_key: idempotencyKey('helpdesk_set_status', ticket_id, status) }),
    customerReturns: async (customer, days = 90) => { const r = await c('helpdesk_customer_returns', { customer, days }); return Array.isArray(r) ? r.length : (r?.count ?? r?.returns?.length ?? 0); },
    resetPractice: (instance) => c('practice_reset', instance === undefined ? {} : { instance }),
    getOrder: async (order_id) => { try { return normalizeOrder(await c('payments_get_order', { order_id }), unit); } catch (e) { if (/not.?found|404|unknown/i.test(e.message)) return null; throw e; } },
    findOrders: async (query) => { const r = await c('payments_find_orders', { query }); return (Array.isArray(r) ? r : r?.orders ?? []).map((o) => normalizeOrder(o, unit)); },
    refund: (a) => c('payments_refund', { order_id: a.orderId, line_id: a.lineId, amount: wireAmt(a.amount), reason: a.reason, idempotency_key: idempotencyKey('payments_refund', a.key) }),
    credit: (a) => c('payments_credit', { order_id: a.orderId, line_id: a.lineId, amount: wireAmt(a.amount), customer: a.customer, reason: a.reason, idempotency_key: idempotencyKey('payments_credit', a.key) }),
    exchange: (a) => c('payments_exchange', { order_id: a.orderId, line_id: a.lineId, sku: a.sku, idempotency_key: idempotencyKey('payments_exchange', a.key) }),
    replacement: (a) => c('payments_replacement', { order_id: a.orderId, line_id: a.lineId, idempotency_key: idempotencyKey('payments_replacement', a.key) }),
    label: (a) => c('payments_label', { order_id: a.orderId, line_id: a.lineId, free: true, idempotency_key: idempotencyKey('payments_label', a.key) }),
    requestApproval: async (a) => { const r = await c('teamchat_request_approval', { channel: '#refund-approvals', amount: wireAmt(a.amount), subject: a.subject, reason: a.reason, idempotency_key: idempotencyKey('teamchat_request_approval', a.key) }); return r?.approval_id ?? r?.id ?? String(r); },
    post: (channel, text) => c('teamchat_post', { channel, text, idempotency_key: idempotencyKey('teamchat_post', channel, text) }),
  };
}
