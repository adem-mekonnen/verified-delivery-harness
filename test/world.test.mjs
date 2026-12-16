import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { makeWorld, toCents, inferMoneyUnit, validateWorldTools } from '../src/world.mjs';
import { makeFactory } from '../src/factory.mjs';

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

function isContractCheckEntry(entry) {
  if (/^check-/i.test(entry.order || '') || /contract check/i.test(entry.client || '')) return true;
  const byName = new Map((entry.tools || []).map((tool) => [tool.name, tool]));
  const statusEnum = byName.get('helpdesk_set_status')?.inputSchema?.properties?.status?.enum;
  const isContractStatuses = Array.isArray(statusEnum) && statusEnum.includes('open') && statusEnum.includes('closed') && !statusEnum.includes('waiting_on_customer');
  return (byName.has('payments_get') && !byName.has('payments_get_order')) || isContractStatuses;
}

const EXPECTED_HALDEN_TOOLS = {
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

function assertRecordedHaldenSchema(entry) {
  const toolsByName = new Map((entry.tools || []).map((tool) => [tool.name, tool]));
  for (const [toolName, keys] of Object.entries(EXPECTED_HALDEN_TOOLS)) {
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
}

test('if data/world-tools.jsonl exists from a live Halden run, verify required tool parameters match (skipping contract-check entries)', (t) => {
  const logPath = './data/world-tools.jsonl';
  if (!fs.existsSync(logPath)) {
    t.skip('No data/world-tools.jsonl recorded yet.');
    return;
  }

  const entries = fs.readFileSync(logPath, 'utf8').trim().split('\n').filter(Boolean).map((line) => JSON.parse(line));
  const haldenEntries = entries.filter((entry) => !isContractCheckEntry(entry));
  if (!haldenEntries.length) {
    t.skip('Only contract-check schemas recorded so far; skipping until Halden run records tools.');
    return;
  }
  const latest = haldenEntries.reverse().find((entry) => {
    const names = new Set((entry.tools || []).map((tool) => tool.name));
    return Object.keys(EXPECTED_HALDEN_TOOLS).every((toolName) => names.has(toolName));
  });
  assert.ok(latest, 'Recorded Halden world schema is missing required Factory service tools.');
  assertRecordedHaldenSchema(latest);
});

test('recorded schema check skips contract-check entries and validates Halden entries', () => {
  assert.equal(isContractCheckEntry({
    order: 'check-order-1',
    tools: [{ name: 'payments_get', inputSchema: {} }],
  }), true);
  assert.equal(isContractCheckEntry({
    tools: [
      { name: 'payments_get', inputSchema: {} },
      { name: 'helpdesk_set_status', inputSchema: { properties: { status: { enum: ['open', 'pending', 'solved', 'closed'] } } } },
    ],
  }), true);
  const haldenEntry = {
    order: 'halden-order-1',
    client: 'Halden Trail',
    tools: Object.entries(EXPECTED_HALDEN_TOOLS).map(([name, keys]) => ({
      name,
      inputSchema: {
        properties: Object.fromEntries(keys.map((k) => [k, {}])),
        required: keys,
        ...(name === 'mark_build_complete' ? {
          $defs: { Release: { properties: { commit_sha: {}, endpoints: {}, image_digest: {}, notes: {}, product_id: {}, repo_url: {}, version: {}, webhook_url: {} } } },
        } : {}),
      },
    })),
  };
  assert.equal(isContractCheckEntry(haldenEntry), false);
  assertRecordedHaldenSchema(haldenEntry);
});

test('money unit probe calls payments_get_order during build and sets cents when integers are returned', async () => {
  const calls = [];
  const logs = [];
  const store = {
    s: { run_id: null, orders: {}, products: {}, deliveries: {}, actions: {}, pending: {}, events: {}, relay_results: {}, policy: { active: '1.0.0', effectiveAt: null, history: [] } },
    save() {},
    log: (name, row) => logs.push({ name, row }),
    ledger() {},
  };
  const conn = {
    listTools: async () => [
      { name: 'payments_get_order', inputSchema: { properties: { order_id: { type: 'string' } }, required: ['order_id'] } },
      { name: 'payments_refund', inputSchema: { properties: { order_id: { type: 'string' }, line_id: { type: 'string' }, amount: { type: 'integer' }, reason: { type: 'string' }, idempotency_key: { type: 'string' } } } },
    ],
    call: async (name, args) => {
      calls.push({ name, args });
      if (name === 'view') return { personas: [] };
      if (name === 'payments_get_order' && args.order_id === 'ORD-1001') {
        return { id: 'ORD-1001', shipping_fee: 695, lines: [{ id: 'L1', name: 'Rain jacket', price_paid: 18000 }] };
      }
      if (name === 'payments_get_order') throw new Error('404 not found');
      return { ok: true };
    },
    close() {},
  };
  const factory = makeFactory({ store, connectWorld: async () => conn });
  factory.submitOrder({ order_id: 'build-1', run_id: 'r-cents', kind: 'new_product', world: { mcp_url: 'https://world.example/mcp', factory_token: 'ft', app_token: 'at' } });
  for (let i = 0; i < 100 && store.s.orders['build-1']?.state !== 'live'; i++) await new Promise((r) => setTimeout(r, 10));

  assert.equal(store.s.orders['build-1'].state, 'live');
  assert.ok(calls.some((c) => c.name === 'payments_get_order' && c.args.order_id === 'ORD-1001'));
  assert.equal(store.s.products['refund-desk'].moneyUnit, 'cents');
  const w = makeWorld(conn, { moneyUnit: store.s.products['refund-desk'].moneyUnit });
  const ord = await w.getOrder('ORD-1001');
  assert.equal(ord.lines[0].paid, 18000);
  assert.equal(ord.shippingFee, 695);
  assert.equal(inferMoneyUnit({ shipping_fee: 6.95, lines: [{ price_paid: 180 }] }, []), 'dollars');
});

test('validateWorldTools logs clear mismatches and build calls practice_reset after probing', async () => {
  const contractTools = [
    { name: 'helpdesk_set_status', inputSchema: { properties: { ticket_id: {}, status: { enum: ['open', 'pending', 'solved', 'closed'] }, idempotency_key: {} }, required: ['ticket_id', 'status', 'idempotency_key'] } },
    { name: 'payments_get', inputSchema: { properties: { order_id: {} }, required: ['order_id'] } },
    { name: 'practice_reset', inputSchema: { properties: { instance: {} } } },
  ];
  const mismatches = validateWorldTools(contractTools);
  assert.ok(mismatches.some((m) => m.tool === 'helpdesk_set_status' && m.status === 'waiting_on_customer'));
  assert.ok(mismatches.some((m) => m.tool === 'payments_get_order'));

  const calls = [];
  const logs = [];
  const store = {
    s: { run_id: null, orders: {}, products: {}, deliveries: {}, actions: {}, pending: {}, events: {}, relay_results: {}, policy: { active: '1.0.0', effectiveAt: null, history: [] } },
    save() {},
    log: (name, row) => logs.push({ name, row }),
    ledger() {},
  };
  const conn = {
    listTools: async () => [
      ...contractTools,
      { name: 'payments_get_order', inputSchema: { properties: { order_id: {} }, required: ['order_id'] } },
    ],
    call: async (name, args) => {
      calls.push({ name, args });
      if (name === 'view') return { personas: [] };
      if (name === 'payments_get_order' && args.order_id === 'ORD-1001') return { id: 'ORD-1001', lines: [{ price_paid: 5000 }] };
      if (name === 'payments_get_order') throw new Error('not found');
      return { ok: true };
    },
    close() {},
  };
  const factory = makeFactory({ store, connectWorld: async () => conn });
  factory.submitOrder({ order_id: 'build-2', run_id: 'r-schema', kind: 'new_product', world: { mcp_url: 'https://world.example/mcp', factory_token: 'ft', app_token: 'at' } });
  for (let i = 0; i < 100 && store.s.orders['build-2']?.state !== 'live'; i++) await new Promise((r) => setTimeout(r, 10));

  assert.equal(store.s.orders['build-2'].state, 'live');
  assert.ok(logs.some((l) => l.name === 'errors' && l.row.stage === 'schema_check' && l.row.mismatches.length > 0));
  const probeIdx = calls.findIndex((c) => c.name === 'payments_get_order');
  const resetIdx = calls.findIndex((c) => c.name === 'practice_reset');
  assert.ok(probeIdx >= 0 && resetIdx > probeIdx);
});
