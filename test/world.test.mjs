import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { makeWorld, toCents, toWire } from '../src/world.mjs';

test('world wrapper invokes expected Sim Hours MCP tool names and argument shapes', async () => {
  const calls = [];
  const mockConn = {
    call: async (name, args) => {
      calls.push({ name, args });
      if (name === 'payments_get_order') return { id: 'ORD-1', lines: [{ id: 'L1', price_paid: 50 }] };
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
  const ord = await w.getOrder('ORD-1');
  assert.equal(ord.lines[0].paid, toCents(50));
  await w.refund({ orderId: 'ORD-1', lineId: 'L1', amount: 5000, key: 'k-1' });
  assert.equal(await w.requestApproval({ amount: 30000, summary: 'test', key: 'k-2' }), 'APP-9');

  const byName = Object.fromEntries(calls.map((c) => [c.name, c.args]));
  assert.deepEqual(byName.helpdesk_get_ticket, { ticket_id: 'T-1' });
  assert.deepEqual(byName.payments_refund, {
    order_id: 'ORD-1',
    line_id: 'L1',
    amount: toWire(5000),
    idempotency_key: 'k-1',
  });
  assert.equal(byName.teamchat_request_approval.idempotency_key, 'k-2');
});

test('if data/world-tools.jsonl exists from a live Sim Hours run, verify required tool parameters match', () => {
  const logPath = './data/world-tools.jsonl';
  if (!fs.existsSync(logPath)) return; // Skipped until first live Sim Hours contract/practice run

  const lines = fs.readFileSync(logPath, 'utf8').trim().split('\n').filter(Boolean);
  const latest = JSON.parse(lines.at(-1));
  const schemaMap = Object.fromEntries((latest.tools || []).map((t) => [t.name, t.inputSchema?.properties || {}]));

  const expected = {
    helpdesk_get_ticket: ['ticket_id'],
    helpdesk_reply: ['ticket_id', 'body'],
    payments_get_order: ['order_id'],
    payments_refund: ['order_id', 'line_id', 'amount', 'idempotency_key'],
    teamchat_request_approval: ['channel', 'amount', 'summary', 'idempotency_key'],
  };

  for (const [toolName, keys] of Object.entries(expected)) {
    if (!schemaMap[toolName]) continue;
    for (const k of keys) {
      assert.ok(k in schemaMap[toolName], `Tool ${toolName} missing expected param "${k}". Actual keys: ${Object.keys(schemaMap[toolName]).join(', ')}`);
    }
  }
});
