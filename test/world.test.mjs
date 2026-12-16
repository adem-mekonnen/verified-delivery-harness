import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { makeWorld, toCents } from '../src/world.mjs';

test('world wrapper invokes expected Sim Hours MCP tool names and argument shapes', async () => {
  const calls = [];
  const mockConn = {
    call: async (name, args) => {
      calls.push({ name, args });
      if (name === 'payments_get_order') return { id: 'ORD-1', customer_id: 'C-1', lines: [{ id: 'L1', price_paid: 50 }] };
      if (name === 'payments_find_orders') return [{ id: 'ORD-1', lines: [] }];
      if (name === 'helpdesk_customer_returns') return { count: 2 };
      if (name === 'teamchat_request_approval') return { approval_id: 'APP-9' };
      return { ok: true };
    },
  };

  const w = makeWorld(mockConn);
  await w.getTicket('T-1');
  await w.reply('T-1', 'Hello');
  await w.note('T-1', 'Internal note');
  await w.setStatus('T-1', 'solved');
  assert.equal(await w.customerReturns('a@b.com', 90), 2);
  await w.resetPractice('refund-desk');
  await w.resetPractice();
  await w.findOrders('a@b.com');
  const ord = await w.getOrder('ORD-1');
  assert.equal(ord.lines[0].paid, toCents(50));
  assert.equal(ord.customerId, 'C-1');
  await w.refund({ orderId: 'ORD-1', lineId: 'L1', amount: 5000, reason: 'R1', key: 'k-1' });
  await w.credit({ orderId: 'ORD-1', lineId: 'L1', amount: 30000, customer: 'C-1', reason: 'R8', key: 'k-2' });
  await w.exchange({ orderId: 'ORD-1', lineId: 'L1', sku: 'SKU-1', key: 'k-3' });
  await w.replacement({ orderId: 'ORD-1', lineId: 'L1', key: 'k-4' });
  await w.label({ orderId: 'ORD-1', lineId: 'L1', key: 'k-5' });
  assert.equal(await w.requestApproval({ amount: 30000, subject: 'Refund approval', reason: 'R10', key: 'k-6' }), 'APP-9');
  await w.post('#refund-approvals', 'Approval requested');

  const byName = Object.fromEntries(calls.map((c) => [c.name, c.args]));
  const withHashedKey = (actual, expected) => {
    assert.deepEqual({ ...actual, idempotency_key: '<key>' }, { ...expected, idempotency_key: '<key>' });
    assert.match(actual.idempotency_key, /^[a-f0-9]{64}$/);
  };
  assert.deepEqual(byName.helpdesk_get_ticket, { ticket_id: 'T-1' });
  assert.deepEqual(byName.helpdesk_customer_returns, { customer: 'a@b.com', days: 90 });
  assert.deepEqual(calls.filter((c) => c.name === 'practice_reset').map((c) => c.args), [{ instance: 'refund-desk' }, {}]);
  assert.deepEqual(byName.payments_find_orders, { query: 'a@b.com' });
  withHashedKey(byName.helpdesk_reply, { ticket_id: 'T-1', text: 'Hello' });
  withHashedKey(byName.helpdesk_note, { ticket_id: 'T-1', text: 'Internal note' });
  withHashedKey(byName.helpdesk_set_status, { ticket_id: 'T-1', status: 'solved' });
  withHashedKey(byName.payments_refund, { order_id: 'ORD-1', line_id: 'L1', amount: 5000, reason: 'R1' });
  withHashedKey(byName.payments_credit, { order_id: 'ORD-1', line_id: 'L1', amount: 30000, customer: 'C-1', reason: 'R8' });
  withHashedKey(byName.payments_exchange, { order_id: 'ORD-1', line_id: 'L1', sku: 'SKU-1' });
  withHashedKey(byName.payments_replacement, { order_id: 'ORD-1', line_id: 'L1' });
  withHashedKey(byName.payments_label, { order_id: 'ORD-1', line_id: 'L1', free: true });
  withHashedKey(byName.teamchat_request_approval, { channel: '#refund-approvals', amount: 30000, subject: 'Refund approval', reason: 'R10' });
  withHashedKey(byName.teamchat_post, { channel: '#refund-approvals', text: 'Approval requested' });
});

test('if data/world-tools.jsonl exists from a live Sim Hours run, verify required tool parameters match', () => {
  const logPath = './data/world-tools.jsonl';
  if (!fs.existsSync(logPath)) return; // Skipped until first live Sim Hours contract/practice run

  const expected = {
    view: [],
    ask_person: ['persona_id', 'question'],
    helpdesk_customer_returns: ['customer', 'days'],
    helpdesk_get_ticket: ['ticket_id'],
    helpdesk_note: ['ticket_id', 'text', 'idempotency_key'],
    helpdesk_reply: ['ticket_id', 'text', 'idempotency_key'],
    helpdesk_set_status: ['ticket_id', 'status', 'idempotency_key'],
    practice_reset: ['instance'],
    payments_find_orders: ['query'],
    payments_get_order: ['order_id'],
    payments_refund: ['order_id', 'line_id', 'amount', 'reason', 'idempotency_key'],
    payments_credit: ['order_id', 'line_id', 'amount', 'customer', 'reason', 'idempotency_key'],
    payments_exchange: ['order_id', 'line_id', 'sku', 'idempotency_key'],
    payments_replacement: ['order_id', 'line_id', 'idempotency_key'],
    payments_label: ['order_id', 'line_id', 'free', 'idempotency_key'],
    teamchat_request_approval: ['channel', 'subject', 'amount', 'reason', 'idempotency_key'],
    teamchat_post: ['channel', 'text', 'idempotency_key'],
    mark_build_complete: ['order_id', 'release'],
    report_change_live: ['order_id', 'version', 'commit_sha'],
  };

  const entries = fs.readFileSync(logPath, 'utf8').trim().split('\n').filter(Boolean).map((line) => JSON.parse(line));
  const latest = entries.reverse().find((entry) => {
    const names = new Set((entry.tools || []).map((tool) => tool.name));
    return Object.keys(expected).every((toolName) => names.has(toolName));
  });
  assert.ok(latest, 'No recorded world schema contains the required Factory service tools.');
  const toolsByName = new Map((latest.tools || []).map((tool) => [tool.name, tool]));

  for (const [toolName, keys] of Object.entries(expected)) {
    const tool = toolsByName.get(toolName);
    assert.ok(tool, `Tool ${toolName} was not found in the recorded world schema.`);
    const properties = tool.inputSchema?.properties ?? {};
    for (const k of keys) {
      assert.ok(k in properties, `Tool ${toolName} missing expected param "${k}". Actual keys: ${Object.keys(properties).join(', ')}`);
    }
    for (const required of tool.inputSchema.required ?? []) {
      assert.ok(keys.includes(required), `Tool ${toolName} has unhandled required param "${required}".`);
    }
  }
  const release = toolsByName.get('mark_build_complete')?.inputSchema?.$defs?.Release;
  assert.deepEqual(Object.keys(release?.properties ?? {}).sort(), ['commit_sha', 'endpoints', 'image_digest', 'notes', 'product_id', 'repo_url', 'version', 'webhook_url'].sort());
});
