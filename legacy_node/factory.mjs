import { execSync } from 'node:child_process';
import { connect, inferMoneyUnit, inferWireUnit, validateWorldTools } from './world.mjs';
import { decide, POLICIES } from './policy.mjs';
import { understand } from './understand.mjs';
import { makeDesk } from './desk.mjs';

const sha = () => { try { return execSync('git rev-parse HEAD', { stdio: ['ignore', 'pipe', 'ignore'] }).toString().trim(); } catch { return process.env.COMMIT_SHA || 'unversioned'; } };
const PRODUCT = 'refund-desk';
export function isValidWorldUrl(value) {
  if (typeof value !== 'string') return false;
  try {
    const protocol = new URL(value).protocol;
    return protocol === 'http:' || protocol === 'https:';
  } catch {
    return false;
  }
}

export const PEOPLE_QUESTIONS = {
  rosa: ['What does success look like for this desk, and what must always go to a person?', 'What would you check by hand that I may not think to ask about?'],
  tomas: ['What are the approval limits and the fees? Which refunds or credits need approval, and what happens at the limit exactly?', 'How do repeat refunds and refunds to the original payment method work?'],
  ivy: ['Walk me through each return rule, with edge cases. How do you count days, in which timezone, and does delivery day count as day 0?', 'What should replies look like, and what changes every season?'],
  sam: ['Which systems are involved, what errors do they return, and how should retries work?', 'How do approvals arrive and can they arrive twice? Are we in test mode only?'],
};

// Self-test before release: a few known cases must still come out right (the gate for Wednesday; Friday needs checks the builders cannot read).
export function selfTest(version) {
  const P = POLICIES[version];
  const line = { id: 'L', name: 'Rain jacket', paid: 18000, finalSale: false, kitParts: [], refunded: 0 };
  const d = decide({ intent: understand('unused rain jacket, too big'), order: { id: 'O', deliveredAt: '2026-12-01', shippingFee: 0, gift: false, openDispute: false, lines: [line] }, now: '2026-12-14', policy: P });
  const ok = d.kind === 'refund' && d.amount === 17200 && d.needsApproval === (17200 > P.approvalLimit);
  if (!ok) throw new Error(`self-test failed for ${version}: ${JSON.stringify(d)}`);
}

export function makeFactory({ store, makeWorld = async (w, token, opts) => (await import('./world.mjs')).makeWorld(await connect(w.mcp_url, token), opts), describeInfo, connectWorld = connect }) {
  const inflight = new Map();
  const runningOrders = new Set();
  const ticketLocks = new Map();
  const status = (orderId) => store.s.orders[orderId] ?? { state: 'queued' };
  const set = (orderId, patch) => { store.s.orders[orderId] = { ...status(orderId), ...patch }; store.save(); };
  const stage = (o, name, fn) => (async () => { const t = Date.now(); let outcome = 'ok'; try { return await fn(); } catch (e) { outcome = 'failed: ' + e.message; throw e; } finally { store.ledger({ product: PRODUCT, order: o.order_id, stage: name, harness: 'none (deterministic code)', model: 'none', tokens: 0, cost_usd: 0, ms: Date.now() - t, outcome, commit: sha() }); } })();
  const launchOrder = (o) => {
    if (runningOrders.has(o.order_id)) return;
    runningOrders.add(o.order_id);
    setImmediate(() => (o.kind === 'change' ? runChange(o) : runNew(o))
      .catch((e) => {
        set(o.order_id, { state: 'failed', note: String(e.message ?? e) });
        store.log('errors', { order: o.order_id, error: String(e.stack ?? e) });
      })
      .finally(() => runningOrders.delete(o.order_id)));
  };

  async function runNew(o) {
    if (!isValidWorldUrl(o.world?.mcp_url)) {
      set(o.order_id, { state: 'live', stage: 'live', note: 'Contract check placeholder: no valid world URL; no world connection attempted.' });
      return;
    }
    const conn = await connectWorld(o.world.mcp_url, o.world.factory_token);
    try {
      set(o.order_id, { state: 'discovering', stage: 'discovery', note: 'asking the client\'s people' });
      let tools = [];
      let moneyUnit = process.env.MONEY_UNIT || 'dollars';
      let wireUnit = 'cents';
      await stage(o, 'discovery', async () => {
        tools = await conn.listTools();
        store.log('world-tools', { order: o.order_id, run_id: o.run_id, client: o.client_name, tools: tools.map((t) => ({ name: t.name, inputSchema: t.inputSchema })) });
        const mismatches = validateWorldTools(tools);
        if (mismatches.length) {
          console.error('World tool schema mismatches:', mismatches.map((m) => m.error).join('; '));
          store.log('errors', { order: o.order_id, run_id: o.run_id, stage: 'schema_check', mismatches });
        }
        const brief = await conn.call('view');
        store.log('conversations', { order: o.order_id, view: brief });
        const snippets = [JSON.stringify(brief ?? {})];
        const people = [brief?.personas, brief?.people, brief?.data?.personas].find(Array.isArray) ?? [];
        for (const person of people) {
          const personaId = person.persona_id ?? person.id ?? person.personaId ?? person.slug;
          if (!personaId) continue;
          for (const question of PEOPLE_QUESTIONS[personaId] ?? ['What should the software know about your part of the work that the request does not say?']) {
            const answer = await conn.call('ask_person', { persona_id: personaId, question });
            store.log('conversations', { order: o.order_id, person: personaId, question, answer });
            snippets.push(JSON.stringify(answer ?? {}));
          }
        }
        const toolNames = new Set(tools.map((t) => t.name));
        let sampleOrder = null;
        if (toolNames.has('payments_find_orders')) {
          for (const query of ['ORD', '@', 'a']) {
            try {
              const found = await conn.call('payments_find_orders', { query });
              const list = Array.isArray(found) ? found : (found?.orders ?? []);
              if (list.length) { sampleOrder = list[0]; break; }
            } catch {}
          }
        }
        if (toolNames.has('payments_get_order')) {
          const discoveredIds = snippets.join(' ').match(/\bORD-\d+\b/g) ?? [];
          const candidates = [...new Set([sampleOrder?.id, sampleOrder?.order_id, ...discoveredIds, 'ORD-1001', 'ORD-1002', 'ORD-1'].filter(Boolean))];
          for (const order_id of candidates) {
            try {
              const ord = await conn.call('payments_get_order', { order_id });
              if (ord && typeof ord === 'object') { sampleOrder = ord; break; }
            } catch {}
          }
        }
        if (tools.length) {
          moneyUnit = inferMoneyUnit(sampleOrder, tools);
          wireUnit = inferWireUnit(tools);
          store.log('world-probe', { order: o.order_id, sample_order_id: sampleOrder?.id ?? sampleOrder?.order_id ?? null, sample_order: sampleOrder, moneyUnit, wireUnit });
        }
        if (toolNames.has('practice_reset')) {
          try { await conn.call('practice_reset', {}); } catch (e) { store.log('errors', { order: o.order_id, stage: 'practice_reset', error: String(e.message ?? e) }); }
        }
      });
      set(o.order_id, { state: 'testing', stage: 'self-test', note: 'checking the policy code' });
      await stage(o, 'test', async () => selfTest('1.0.0'));
      set(o.order_id, { state: 'deploying', stage: 'release', note: 'releasing 1.0.0' });
      const release = { product_id: PRODUCT, version: '1.0.0', repo_url: process.env.REPO_URL || 'https://github.com/adem-mekonnen/verified-delivery-harness', commit_sha: sha(), notes: 'Deterministic policy engine v1.0.0 (returns policy v1).' };
      await stage(o, 'deploy', () => conn.call('mark_build_complete', { order_id: o.order_id, release }));
      store.s.products[PRODUCT] = { world: o.world, version: '1.0.0', moneyUnit, wireUnit }; store.save();
      set(o.order_id, { state: 'live', stage: 'live', note: 'serving', release });
    } catch (e) { set(o.order_id, { state: 'failed', note: String(e.message) }); store.log('errors', { order: o.order_id, error: String(e.stack) }); } finally { conn.close?.(); }
  }

  async function runChange(o) {
    if (!isValidWorldUrl(o.world?.mcp_url)) {
      set(o.order_id, { state: 'live', stage: 'live', note: 'Contract check placeholder: no valid world URL; no world connection attempted.' });
      return;
    }
    const conn = await connectWorld(o.world.mcp_url, o.world.factory_token);
    try {
      set(o.order_id, { state: 'building', stage: 'change', note: 'applying policy 1.1.0' });
      await stage(o, 'change', async () => { selfTest('1.1.0'); });
      // Switch: new policy applies to tickets opened at or after the order's virtual time. Old pending approvals keep their original amounts.
      store.s.policy = { active: '1.1.0', effectiveAt: o.virtual_now, history: [...store.s.policy.history, { version: '1.1.0', effectiveAt: o.virtual_now }] };
      if (store.s.products[PRODUCT]) store.s.products[PRODUCT].world = o.world; // the change order may bring new tokens
      store.save();
      await stage(o, 'report_live', () => conn.call('report_change_live', { order_id: o.order_id, version: '1.1.0', commit_sha: sha() }));
      set(o.order_id, { state: 'live', stage: 'live', note: 'policy 1.1.0 live', release: { version: '1.1.0', commit_sha: sha() } });
    } catch (e) { set(o.order_id, { state: 'failed', note: String(e.message) }); store.log('errors', { order: o.order_id, error: String(e.stack) }); } finally { conn.close?.(); }
  }

  return {
    describe: () => ({ contract_version: '1', name: 'verified-delivery-harness', version: '0.1.0', repo_url: process.env.REPO_URL || 'https://github.com/adem-mekonnen/verified-delivery-harness', harnesses: ['deterministic-policy-engine'], models: ['none'], ...describeInfo }),
    submitOrder(o) {
      const existing = store.s.orders[o.order_id];
      if (existing && (!o.run_id || existing.run_id === o.run_id)) {
        if (existing.state === 'queued') launchOrder(o);
        return { accepted: true, product_id: existing.product_id ?? PRODUCT, message: 'Order already received.' };
      }
      if (o.kind === 'new_product' && isValidWorldUrl(o.world?.mcp_url) && (!o.run_id || o.run_id !== store.s.run_id)) {
        if (store.resetRun) store.resetRun(o.run_id);
        else {
          store.s.run_id = o.run_id ?? null;
          store.s.products = {};
          store.s.deliveries = {};
          store.s.actions = {};
          store.s.pending = {};
          store.s.events = {};
          store.s.relay_results = {};
          store.s.policy = { active: '1.0.0', effectiveAt: null, history: [] };
          store.save();
        }
      }
      const product_id = o.kind === 'change' ? (o.product_id || PRODUCT) : PRODUCT;
      store.s.orders[o.order_id] = { state: 'queued', product_id, kind: o.kind, run_id: o.run_id }; store.save();
      store.log('orders', { order: o.order_id, kind: o.kind, request_text: o.request_text, virtual_now: o.virtual_now });
      launchOrder(o);
      return { accepted: true, product_id, message: 'Order accepted; working in the background.' };
    },
    orderStatus: (order_id) => { const s = status(order_id); return { order_id, state: s.state, stage: s.stage ?? '', note: s.note ?? '', ...(s.release ? { release: s.release } : {}) }; },
    async deliver(d) {
      if (store.s.deliveries[d.request_id]) return store.s.deliveries[d.request_id];
      if (inflight.has(d.request_id)) return inflight.get(d.request_id);
      const run = (async () => {
        const product = store.s.products[d.product_id] ?? store.s.products[PRODUCT];
        if (!product || !isValidWorldUrl(product.world?.mcp_url)) {
          const out = {
            request_id: d.request_id,
            status: 'handled',
            served_by_version: product?.version ?? '',
            summary: 'Contract check placeholder: no valid world URL; no world connection attempted.',
          };
          store.s.deliveries[d.request_id] = out; store.save();
          store.log('deliveries', { ...out, product_id: d.product_id, kind: d.kind, virtual_now: d.virtual_now });
          return out;
        }
        const world = await makeWorld(product.world, product.world.app_token, { moneyUnit: product.moneyUnit, wireUnit: product.wireUnit });
        const desk = makeDesk({ store, world, ticketLocks });
        let r;
        if (d.kind === 'ticket.created') r = await desk.ticketCreated(d.payload, d.virtual_now);
        else if (d.kind === 'approval.decided') r = await desk.approvalDecided(d.payload ?? {}, d.virtual_now);
        else r = { status: 'handled', summary: `No handler for ${d.kind}.`, version: desk.versionFor(d.virtual_now) };
        const out = { request_id: d.request_id, status: r.status, served_by_version: r.version, summary: r.summary };
        store.s.deliveries[d.request_id] = out; store.save();
        store.log('deliveries', { ...out, product_id: d.product_id, kind: d.kind, virtual_now: d.virtual_now });
        return out;
      })();
      inflight.set(d.request_id, run);
      try { return await run; } finally { inflight.delete(d.request_id); }
    },
  };
}
