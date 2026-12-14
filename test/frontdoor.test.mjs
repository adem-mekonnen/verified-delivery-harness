import test from 'node:test';
import assert from 'node:assert/strict';
import crypto from 'node:crypto';
import fs from 'node:fs';
import os from 'node:os';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import { createApp, verify } from '../src/server.mjs';
import { openStore } from '../src/store.mjs';

const SECRET = 'test-secret';
const signedFetch = (secret) => async (url, init) => {
  const h = new Headers(init?.headers); const t = Math.floor(Date.now() / 1000);
  h.set('Authorization', `Bearer ${secret}`); h.set('X-SimHours-Signature', `t=${t},v1=${crypto.createHmac('sha256', secret).update(`${t}.${init?.body ?? ''}`).digest('hex')}`);
  return fetch(url, { ...init, headers: h });
};

// A fake world with the money tools; counts how many times money really moves.
function fakeWorld() {
  const w = { refunds: [], credits: [], replies: [], statuses: {}, approvals: [], notes: [] };
  const orders = { 'ORD-1002': { id: 'ORD-1002', customerEmail: 'a@x.com', gift: false, deliveredAt: '2026-11-28', shippingFee: 0, openDispute: false, lines: [{ id: 'L1', name: 'Two-person tent', paid: 42000, finalSale: false, refunded: 0, kitParts: [] }] } };
  return Object.assign(w, {
    getTicket: async () => { throw new Error('inline payload expected'); }, reply: async (id, b) => w.replies.push([id, b]), note: async (id, b) => w.notes.push([id, b]),
    setStatus: async (id, s) => { w.statuses[id] = s; }, customerReturns: async () => 0, getOrder: async (id) => orders[id] ?? null, findOrders: async () => [],
    refund: async (a) => { w.refunds.push(a); return { ok: true }; }, credit: async (a) => { w.credits.push(a); }, replacement: async () => ({}), label: async () => ({}),
    requestApproval: async () => { w.approvals.push(1); return 'AP-1'; },
  });
}

test('front door: signed calls work, unsigned are refused, deliveries run exactly once', async () => {
  const dir = fs.mkdtempSync(os.tmpdir() + '/hd-'); const fw = fakeWorld();
  const { app, store } = createApp({ secret: SECRET, store: openStore(dir), makeWorld: async () => fw });
  const server = app.listen(0); const url = new URL(`http://127.0.0.1:${server.address().port}/mcp`);
  try {
    assert.equal(verify(SECRET, { authorization: 'Bearer nope', 'x-simhours-signature': 't=1,v1=00' }, '{}'), 'bad bearer token');
    const bad = await fetch(url, { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' }); assert.equal(bad.status, 401);

    const client = new Client({ name: 't', version: '1' });
    await client.connect(new StreamableHTTPClientTransport(url, { fetch: signedFetch(SECRET) }));
    const call = async (name, args) => (await client.callTool({ name, arguments: args })).structuredContent;
    assert.equal((await call('describe', {})).contract_version, '1');

    store.s.products['refund-desk'] = { world: { app_token: 'x', mcp_url: 'http://unused' }, version: '1.0.0' };
    const ticket = { ticket: { id: 'T1', body: 'Unused tent, order ORD-1002, return please', email: 'a@x.com' } };
    const d = { product_id: 'refund-desk', request_id: 'R1', kind: 'ticket.created', virtual_now: '2026-12-14T10:00:00Z', payload: ticket };
    const first = await call('deliver', d), again = await call('deliver', d);
    assert.equal(first.status, 'deferred'); assert.deepEqual(again, first); // same request_id -> same answer
    assert.equal(fw.approvals.length, 1); assert.equal(fw.refunds.length, 0); // $412 > $250: waits for approval

    const ap = (id, rid) => call('deliver', { product_id: 'refund-desk', request_id: rid, kind: 'approval.decided', virtual_now: '2026-12-14T10:05:00Z', payload: { event_id: id, approval_id: 'AP-1', decision: 'approved' } });
    await ap('EV1', 'R2'); await ap('EV1', 'R3'); await ap('EV2', 'R4'); // duplicate event, and a differently-numbered duplicate
    assert.equal(fw.refunds.length, 1); assert.equal(fw.refunds[0].amount, 41200);
    assert.equal(fw.statuses.T1, 'solved');
  } finally { server.close(); }
});

test('change order: new policy applies to later tickets and the version is reported', async () => {
  const dir = fs.mkdtempSync(os.tmpdir() + '/hd-'); const fw = fakeWorld();
  const { app, store } = createApp({ secret: SECRET, store: openStore(dir), makeWorld: async () => fw });
  const server = app.listen(0); const url = new URL(`http://127.0.0.1:${server.address().port}/mcp`);
  try {
    const client = new Client({ name: 't', version: '1' }); await client.connect(new StreamableHTTPClientTransport(url, { fetch: signedFetch(SECRET) }));
    const call = async (name, args) => (await client.callTool({ name, arguments: args })).structuredContent;
    store.s.products['refund-desk'] = { world: { app_token: 'x', mcp_url: 'http://unused' }, version: '1.0.0' };
    store.s.policy = { active: '1.1.0', effectiveAt: '2026-12-14T12:00:00Z', history: [] };
    const mk = (id, vnow) => call('deliver', { product_id: 'refund-desk', request_id: id, kind: 'ticket.created', virtual_now: vnow, payload: { ticket: { id: 'T-' + id, body: 'Unused tent, order ORD-1002', email: 'a@x.com' } } });
    assert.equal((await mk('before', '2026-12-14T11:00:00Z')).served_by_version, '1.0.0');
    assert.equal((await mk('after', '2026-12-14T13:00:00Z')).served_by_version, '1.1.0');
  } finally { server.close(); }
});
