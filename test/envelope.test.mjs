import test from 'node:test';
import assert from 'node:assert/strict';
import { makeFactory } from '../src/factory.mjs';
test('discovery asks only the personas listed by view (data.personas) and never unknown ones', async () => {
  const asked = [];
  const conn = { listTools: async () => [], close() {}, call: async (n, a) => { if (n === 'view') return { personas: [{ id: 'sam', role: 'shop-owner' }] }; if (n === 'ask_person') { asked.push(a.persona_id); return { reply: 'ok' }; } return {}; } };
  const logs = [];
  const store = { s: { orders: {}, products: {}, deliveries: {}, policy: { active: '1.0.0', effectiveAt: null, history: [] } }, save() {}, log: (n, r) => logs.push([n, r]), ledger() {}, once: (k, f) => f() };
  const f = makeFactory({ store, connectWorld: async () => conn, describeInfo: {} });
  f.submitOrder({ order_id: 'o1', run_id: 'r1', kind: 'new_product', world: { mcp_url: 'https://x.test/mcp', factory_token: 't' } });
  await new Promise((r) => setTimeout(r, 300));
  assert.ok(asked.length > 0 && asked.every((p) => p === 'sam'), JSON.stringify(asked));
});
