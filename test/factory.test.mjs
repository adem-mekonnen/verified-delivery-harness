import test from 'node:test';
import assert from 'node:assert/strict';
import { isValidWorldUrl, makeFactory } from '../src/factory.mjs';
import { makeRelay, redactRelayItem } from '../src/relay.mjs';

function memoryStore() {
  return {
    s: {
      orders: {},
      products: {},
      deliveries: {},
      policy: { active: '1.0.0', history: [] },
    },
    save() {},
    log() {},
    ledger() {},
  };
}

async function waitForLiveOrder(store, orderId) {
  for (let attempt = 0; attempt < 200; attempt += 1) {
    if (store.s.orders[orderId]?.state === 'live') return;
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
  assert.equal(store.s.orders[orderId]?.state, 'live');
}

test('world URL validation accepts only absolute HTTP and HTTPS URLs', () => {
  assert.equal(isValidWorldUrl('http://world.example/mcp'), true);
  assert.equal(isValidWorldUrl('https://world.example/mcp'), true);
  for (const value of [undefined, null, '', '/mcp', 'ftp://world.example', 'not a URL']) {
    assert.equal(isValidWorldUrl(value), false);
  }
});

test('orders with invalid world URLs go live without connecting', async () => {
  const store = memoryStore();
  const factory = makeFactory({ store });
  factory.submitOrder({ order_id: 'new-1', kind: 'new_product', world: { mcp_url: 'file:///tmp/world' } });
  factory.submitOrder({ order_id: 'change-1', kind: 'change', world: {} });

  await Promise.all([waitForLiveOrder(store, 'new-1'), waitForLiveOrder(store, 'change-1')]);
  assert.equal(store.s.orders['new-1'].state, 'live');
  assert.equal(store.s.orders['change-1'].state, 'live');
  assert.match(store.s.orders['new-1'].note, /no world connection attempted/);
});

test('delivery with an invalid world URL returns a cached contract-check placeholder', async () => {
  const store = memoryStore();
  let makeWorldCalls = 0;
  const factory = makeFactory({
    store,
    makeWorld: async () => { makeWorldCalls += 1; },
  });
  store.s.products['refund-desk'] = { world: { mcp_url: 'ftp://world.example' }, version: '1.0.0' };

  const request = { product_id: 'refund-desk', request_id: 'delivery-1', kind: 'ticket.created' };
  const result = await factory.deliver(request);
  assert.deepEqual(result, await factory.deliver(request));
  assert.equal(result.status, 'handled');
  assert.match(result.summary, /Contract check placeholder/);
  assert.equal(makeWorldCalls, 0);
});

test('delivery without a live product returns a handled contract-check placeholder', async () => {
  const store = memoryStore();
  const factory = makeFactory({ store });

  const result = await factory.deliver({ product_id: 'refund-desk', request_id: 'delivery-no-product', kind: 'ticket.created' });
  assert.equal(result.status, 'handled');
  assert.match(result.summary, /Contract check placeholder/);
});

test('new product discovery and release calls follow the factory contract', async () => {
  const store = memoryStore();
  const calls = [];
  const logs = [];
  store.log = (name, entry) => logs.push({ name, entry });
  const brief = {
    people: [
      { persona_id: 'persona-a', id: 'rosa' },
      { id: 'persona-b' },
      { personaId: 'persona-c' },
      { slug: 'persona-d' },
    ],
  };
  const conn = {
    call: async (name, args = {}) => {
      calls.push({ name, args });
      if (name === 'view') return brief;
      return { ok: true };
    },
    listTools: async () => [],
    close() {},
  };
  const factory = makeFactory({ store, connectWorld: async () => conn });
  factory.submitOrder({ order_id: 'new-contract-1', kind: 'new_product', world: { mcp_url: 'https://world.example/mcp' } });

  await waitForLiveOrder(store, 'new-contract-1');
  assert.equal(store.s.orders['new-contract-1'].state, 'live');
  assert.deepEqual(calls[0], { name: 'view', args: {} });
  const asks = calls.filter((call) => call.name === 'ask_person');
  assert.deepEqual(asks.map((call) => call.args.persona_id), ['persona-a', 'persona-b', 'persona-c', 'persona-d']);
  assert.ok(asks.every((call) => typeof call.args.question === 'string'));
  assert.ok(logs.some((log) => log.name === 'conversations' && log.entry.view === brief));
  const build = calls.find((call) => call.name === 'mark_build_complete');
  assert.deepEqual(Object.keys(build.args).sort(), ['order_id', 'release']);
  assert.deepEqual(Object.keys(build.args.release).sort(), ['commit_sha', 'notes', 'product_id', 'repo_url', 'version']);
});

test('discovery does not ask fallback persona IDs when view returns no people', async () => {
  const store = memoryStore();
  const calls = [];
  const conn = {
    call: async (name, args = {}) => {
      calls.push({ name, args });
      if (name === 'view') return { people: [] };
      return { ok: true };
    },
    listTools: async () => [],
    close() {},
  };
  const factory = makeFactory({ store, connectWorld: async () => conn });
  factory.submitOrder({ order_id: 'empty-people-contract-1', kind: 'new_product', world: { mcp_url: 'https://world.example/mcp' } });

  await waitForLiveOrder(store, 'empty-people-contract-1');
  assert.equal(calls.some((call) => call.name === 'ask_person'), false);
  assert.ok(calls.some((call) => call.name === 'mark_build_complete'));
});

test('change release report uses the contract argument shape', async () => {
  const store = memoryStore();
  const calls = [];
  const conn = {
    call: async (name, args = {}) => { calls.push({ name, args }); return { ok: true }; },
    close() {},
  };
  const factory = makeFactory({ store, connectWorld: async () => conn });
  factory.submitOrder({ order_id: 'change-contract-1', kind: 'change', virtual_now: '2026-12-16T00:00:00Z', world: { mcp_url: 'https://world.example/mcp' } });

  await waitForLiveOrder(store, 'change-contract-1');
  assert.equal(store.s.orders['change-contract-1'].state, 'live');
  const report = calls.find((call) => call.name === 'report_change_live');
  assert.deepEqual(Object.keys(report.args).sort(), ['commit_sha', 'order_id', 'version']);
  assert.equal(report.args.version, '1.1.0');
});

test('relay dedupes writes by tool and returns fresh order status', async () => {
  const store = memoryStore();
  store.s.orders['resume-order'] = { state: 'queued', product_id: 'refund-desk', kind: 'new_product', run_id: 'old-run' };
  const relay = makeRelay({ relayKey: 'test-key', store });
  store.s.relay_results['call:submit_order:resume-order'] = {
    accepted: true,
    product_id: 'refund-desk',
    message: 'Order already received.',
  };
  const submit = {
    kind: 'call',
    tool: 'submit_order',
    args: { order_id: 'resume-order', kind: 'new_product', run_id: 'new-run', world: { mcp_url: 'invalid' } },
  };

  const accepted = await relay.processItem(submit);
  await waitForLiveOrder(store, 'resume-order');
  const status = await relay.processItem({ kind: 'call', tool: 'order_status', args: { order_id: 'resume-order' } });
  const duplicate = await relay.processItem(submit);

  assert.equal(status.state, 'live');
  assert.equal(store.s.orders['resume-order'].run_id, 'new-run');
  assert.deepEqual(duplicate, accepted);
});

test('relay returns the first webhook result when retries change timestamps and identifiers', async () => {
  const store = memoryStore();
  const relay = makeRelay({ relayKey: 'test-key', store });
  const base = (webhookId, requestId, orderId, sentAt) => ({
    kind: 'webhook',
    event: 'refund.settled',
    'webhook-id': webhookId,
    request_id: requestId,
    order_id: orderId,
    sent_at: sentAt,
  });
  const cases = [
    [base('hook-1', 'request-1', 'order-1', '2026-12-16T00:00:00Z'), base('hook-1', 'request-2', 'order-2', '2026-12-16T00:01:00Z')],
    [base('hook-2', 'request-3', 'order-3', '2026-12-16T00:00:00Z'), base('hook-3', 'request-3', 'order-4', '2026-12-16T00:01:00Z')],
    [base('hook-4', 'request-5', 'order-5', '2026-12-16T00:00:00Z'), base('hook-5', 'request-6', 'order-5', '2026-12-16T00:01:00Z')],
  ];

  for (const [firstItem, retryItem] of cases) {
    const first = await relay.processItem(firstItem);
    assert.deepEqual(await relay.processItem(retryItem), first);
  }

  assert.equal(Object.keys(store.s.deliveries).length, 3);
});

test('relay item diagnostics redact relay and webhook secrets', () => {
  const item = redactRelayItem({
    kind: 'call',
    tool: 'submit_order',
    args: {
      world: { factory_token: 'world-token' },
      relay_key: 'rotated-relay-key',
      note: 'Authorization: Bearer bearer-secret',
      signature: 'whsec_signing-secret',
    },
  }, 'rotated-relay-key');

  assert.equal(item.tool, 'submit_order');
  assert.equal(item.args.world.factory_token, '[REDACTED]');
  assert.equal(item.args.relay_key, '[REDACTED]');
  assert.equal(item.args.note, 'Authorization: Bearer [REDACTED]');
  assert.equal(item.args.signature, '[REDACTED]');
  assert.doesNotMatch(JSON.stringify(item), /rotated-relay-key|world-token|bearer-secret|whsec_signing-secret/);
});
