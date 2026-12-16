import test from 'node:test';
import assert from 'node:assert/strict';
import { isValidWorldUrl, makeFactory } from '../src/factory.mjs';
import { makeRelay, redactRelayItem } from '../src/relay.mjs';

function memoryStore() {
  const s = {
    run_id: null,
    orders: {},
    products: {},
    deliveries: {},
    actions: {},
    pending: {},
    events: {},
    relay_results: {},
    policy: { active: '1.0.0', effectiveAt: null, history: [] },
  };
  return {
    s,
    save() {},
    log() {},
    ledger() {},
    async once(key, fn) {
      if (key in s.actions) return s.actions[key];
      const v = (await fn()) ?? null;
      s.actions[key] = v;
      return v;
    },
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

test('new_product order resets leaked run state while keeping dedupe within a run', async () => {
  const store = memoryStore();
  store.s.run_id = 'run-old';
  store.s.policy = { active: '1.1.0', effectiveAt: '2026-01-05T09:02:30Z', history: [{ version: '1.1.0', effectiveAt: '2026-01-05T09:02:30Z' }] };
  store.s.deliveries['REQ-1'] = { request_id: 'REQ-1', status: 'handled', served_by_version: '1.1.0', summary: 'old' };
  store.s.actions['pay:T1'] = { ok: true };
  store.s.pending['AP-1'] = { ticketId: 'T1' };
  store.s.events['EV-1'] = { status: 'handled' };
  store.s.relay_results['call:deliver:run-old:REQ-1'] = { request_id: 'REQ-1', status: 'handled' };

  const conn = {
    call: async (name) => (name === 'view' ? { personas: [] } : { ok: true }),
    listTools: async () => [],
    close() {},
  };
  const relay = makeRelay({ relayKey: 'test-key', store });
  // Placeholder invalid-URL order must NOT wipe active state
  relay.factory.submitOrder({ order_id: 'check-order_id', run_id: 'check-run_id', kind: 'new_product', world: { mcp_url: 'check-mcp_url' } });
  assert.equal(store.s.policy.active, '1.1.0');
  assert.ok(store.s.deliveries['REQ-1']);

  const factory = makeFactory({ store, connectWorld: async () => conn });
  factory.submitOrder({ order_id: 'order-1', run_id: 'run-new', kind: 'new_product', world: { mcp_url: 'https://world.example/mcp', factory_token: 'ft', app_token: 'at' } });
  await waitForLiveOrder(store, 'order-1');

  assert.equal(store.s.run_id, 'run-new');
  assert.equal(store.s.policy.active, '1.0.0');
  assert.equal(store.s.policy.effectiveAt, null);
  assert.deepEqual(store.s.deliveries, {});
  assert.deepEqual(store.s.actions, {});
  assert.deepEqual(store.s.pending, {});
  assert.deepEqual(store.s.events, {});
  assert.deepEqual(store.s.relay_results, {});

  // Within the same run, relay dedupes deliver by request_id
  let deliverCalls = 0;
  const relay2 = makeRelay({
    relayKey: 'test-key',
    store,
    makeWorld: async () => ({
      getTicket: async () => ({ id: 'T1', subject: '', body: 'no order', email: null, createdAt: '2026-12-16T09:00:00Z' }),
      reply: async () => { deliverCalls += 1; },
      setStatus: async () => {},
    }),
  });
  store.s.products['refund-desk'] = { world: { mcp_url: 'https://world.example/mcp', app_token: 'at' }, version: '1.0.0' };
  store.once = async (k, fn) => { if (k in store.s.actions) return store.s.actions[k]; const v = await fn(); store.s.actions[k] = v ?? null; return v; };
  const dItem = { kind: 'call', tool: 'deliver', run_id: 'run-new', args: { product_id: 'refund-desk', request_id: 'REQ-1', kind: 'ticket.created', virtual_now: '2026-12-16T09:00:00Z', payload: { ticket: { id: 'T1', body: 'where is my refund?' } } } };
  const first = await relay2.processItem(dItem);
  const second = await relay2.processItem(dItem);
  assert.deepEqual(second, first);
  assert.equal(deliverCalls, 1);
});

test('approval webhook reads body {type, timestamp, data}, dedupes on webhook-id, and logs redacted item', async () => {
  const store = memoryStore();
  const logs = [];
  store.log = (name, entry) => logs.push({ name, entry });
  store.once = async (k, fn) => { if (k in store.s.actions) return store.s.actions[k]; const v = await fn(); store.s.actions[k] = v ?? null; return v; };

  const refunds = [];
  const replies = [];
  const statuses = [];
  const fakeWorld = {
    refund: async (a) => { refunds.push(a); return { ok: true }; },
    reply: async (id, b) => { replies.push([id, b]); },
    setStatus: async (id, s) => { statuses.push([id, s]); },
  };
  store.s.products['refund-desk'] = { world: { mcp_url: 'https://world.example/mcp', app_token: 'at' }, version: '1.0.0' };
  store.s.pending['AP-99'] = { kind: 'refund', orderId: 'ORD-99', lineId: 'L1', amount: 41200, clauses: ['R1', 'R5', 'R10'], ticketId: 'T-99', version: '1.0.0' };

  const relay = makeRelay({ relayKey: 'test-key', store, makeWorld: async () => fakeWorld });
  const webhookItem = {
    kind: 'webhook',
    run_id: 'run-wh',
    headers: { 'webhook-id': 'wh_dup_1', 'webhook-signature': 'whsec_supersecret' },
    body: JSON.stringify({
      type: 'approval.decided',
      timestamp: '2026-12-16T10:05:00Z',
      data: { approval_id: 'AP-99', decision: 'approved' },
    }),
  };

  const first = await relay.processItem(webhookItem);
  const duplicate = await relay.processItem({ ...webhookItem, message_id: 'msg_retry_2' });

  assert.equal(first.status, 'handled');
  assert.match(first.summary, /Approved: refund \$412\.00 paid once/);
  assert.deepEqual(duplicate, first);
  assert.equal(refunds.length, 1);
  assert.equal(replies.length, 1);
  assert.deepEqual(statuses, [['T-99', 'solved']]);

  const whLog = logs.find((l) => l.name === 'webhooks');
  assert.ok(whLog);
  assert.equal(whLog.entry.headers['webhook-signature'], '[REDACTED]');
  assert.doesNotMatch(JSON.stringify(whLog.entry), /whsec_supersecret/);
});

test('shared ticketLocks serializes concurrent deliveries for the same ticket while allowing other tickets concurrently', async () => {
  const store = memoryStore();
  store.once = async (k, fn) => { if (k in store.s.actions) return store.s.actions[k]; const v = await fn(); store.s.actions[k] = v ?? null; return v; };
  store.s.products['refund-desk'] = { world: { mcp_url: 'https://world.example/mcp', app_token: 'at' }, version: '1.0.0' };

  const events = [];
  let releaseFirst;
  const firstStarted = new Promise((r) => { releaseFirst = r; });
  let unblockFirst;
  const firstGate = new Promise((r) => { unblockFirst = r; });

  const world = {
    getTicket: async (id) => {
      events.push(`get:${id}:start`);
      if (id === 'T-LOCK' && events.filter((e) => e === 'get:T-LOCK:start').length === 1) {
        releaseFirst();
        await firstGate;
      }
      events.push(`get:${id}:end`);
      return { id, subject: '', body: 'no order', email: null, createdAt: '2026-12-16T09:00:00Z' };
    },
    reply: async () => {},
    setStatus: async () => {},
  };

  const factory = makeFactory({ store, makeWorld: async () => world });
  const p1 = factory.deliver({ product_id: 'refund-desk', request_id: 'REQ-A', kind: 'ticket.created', virtual_now: '2026-12-16T09:00:00Z', payload: { ticket_id: 'T-LOCK' } });
  await firstStarted;
  const p2 = factory.deliver({ product_id: 'refund-desk', request_id: 'REQ-B', kind: 'ticket.created', virtual_now: '2026-12-16T09:01:00Z', payload: { ticket_id: 'T-LOCK' } });
  const p3 = factory.deliver({ product_id: 'refund-desk', request_id: 'REQ-C', kind: 'ticket.created', virtual_now: '2026-12-16T09:01:00Z', payload: { ticket_id: 'T-OTHER' } });

  await p3;
  // T-OTHER finished while T-LOCK #1 is still blocked, and T-LOCK #2 has not started yet
  assert.equal(events.filter((e) => e === 'get:T-LOCK:start').length, 1);
  assert.ok(events.includes('get:T-OTHER:end'));

  unblockFirst();
  await Promise.all([p1, p2]);
  assert.deepEqual(
    events.filter((e) => e.startsWith('get:T-LOCK:')),
    ['get:T-LOCK:start', 'get:T-LOCK:end', 'get:T-LOCK:start', 'get:T-LOCK:end'],
  );
});

test('relay loop acks immediately and processes up to 4 items concurrently', async () => {
  const store = memoryStore();
  store.s.products['refund-desk'] = { world: { mcp_url: 'https://world.example/mcp', app_token: 'at' }, version: '1.0.0' };

  const ackedBeforeReply = [];
  const replies = [];
  let activeDeliveries = 0;
  let maxObservedConcurrency = 0;
  const releaseGates = [];

  const queue = Array.from({ length: 6 }, (_, i) => ({
    message_id: `msg_${i}`,
    run_id: 'run-conc',
    kind: 'call',
    tool: 'deliver',
    args: {
      product_id: 'refund-desk',
      request_id: `REQ-${i}`,
      kind: 'ticket.created',
      virtual_now: '2026-12-16T09:00:00Z',
      payload: { ticket: { id: `T-${i}`, body: 'help' } },
    },
  }));

  let relay;
  const mockClient = {
    async callTool({ name, arguments: args }) {
      if (name === 'endpoint_inbox_next') {
        const item = queue.shift() ?? null;
        if (!item) {
          if (replies.length >= 6) await relay.stop();
          else await new Promise((r) => setTimeout(r, 10));
        }
        return { structuredContent: { item } };
      }
      if (name === 'endpoint_inbox_ack') {
        ackedBeforeReply.push({ id: args.message_id, repliesAtAck: replies.length });
        return { structuredContent: { status: 'acked' } };
      }
      if (name === 'endpoint_reply') {
        replies.push(args.message_id);
        if (replies.length === 6) setImmediate(() => relay.stop());
        return { structuredContent: { status: 'accepted' } };
      }
      throw new Error(`Unexpected tool ${name}`);
    },
    async close() {},
  };

  relay = makeRelay({
    relayKey: 'test-key',
    store,
    connectClient: async () => mockClient,
    makeWorld: async () => ({
      getTicket: async (id) => ({ id, subject: '', body: 'no order', email: null, createdAt: '2026-12-16T09:00:00Z' }),
      reply: async () => {
        activeDeliveries += 1;
        maxObservedConcurrency = Math.max(maxObservedConcurrency, activeDeliveries);
        await new Promise((r) => releaseGates.push(r));
        activeDeliveries -= 1;
      },
      setStatus: async () => {},
    }),
  });

  const runPromise = relay.run();
  for (let i = 0; i < 100 && releaseGates.length < 4; i++) await new Promise((r) => setTimeout(r, 5));
  assert.equal(releaseGates.length, 4);
  assert.equal(maxObservedConcurrency, 4);
  assert.equal(ackedBeforeReply.length, 4);
  assert.ok(ackedBeforeReply.every((a) => a.repliesAtAck === 0));

  while (releaseGates.length || replies.length < 6) {
    while (releaseGates.length) releaseGates.shift()();
    await new Promise((r) => setTimeout(r, 5));
  }
  await runPromise;
  assert.equal(replies.length, 6);
  assert.equal(maxObservedConcurrency, 4);
});
