import { decide, POLICIES, usd, refundReply, creditReply } from './policy.mjs';
import { understand } from './understand.mjs';
import { normalizeTicket } from './world.mjs';

const versionFor = (store, vnow) => { const p = store.s.policy; return p.effectiveAt && String(vnow) >= String(p.effectiveAt) ? p.active : '1.0.0'; };

export function makeDesk({ store, world, ticketLocks = new Map() }) {
  const serial = (id, fn) => {
    if (!id) return fn();
    const prev = ticketLocks.get(id) || Promise.resolve();
    const next = prev.catch(() => {}).then(fn);
    const tail = next.then(() => {}, () => {}).then(() => {
      if (ticketLocks.get(id) === tail) ticketLocks.delete(id);
    });
    ticketLocks.set(id, tail);
    return next;
  };

  async function findOrder(intent, ticket) {
    if (intent.orderRef) { const o = await world.getOrder(intent.orderRef); if (o) return o; }
    const email = ticket.email || intent.email;
    if (!email) return null;
    const orders = await world.findOrders(email);
    if (!orders.length) return null;
    const mentions = (o) => o.lines.some((l) => [l.name, ...l.kitParts.map((p) => p.name)].join(' ').toLowerCase().split(/\W+/).some((w) => w.length > 2 && (intent.words.includes(w) || intent.words.includes(w.replace(/s$/, '')))));
    const hit = orders.filter(mentions);
    return hit.length === 1 ? hit[0] : orders.length === 1 && !intent.orderRef ? orders[0] : null;
  }

  async function pay(kind, p, ticketId, vnow) {
    const key = `${ticketId}:${p.lineId}:${p.partId ?? 'all'}:${kind}`;
    if (kind === 'credit' && !p.customer) throw new Error('Cannot issue a credit without the order customer ID.');
    const args = {
      orderId: p.orderId,
      lineId: p.lineId,
      amount: p.amount,
      customer: p.customer,
      reason: `${kind} under ${p.clauses.join(', ')}`,
      key,
    };
    await store.once(`pay:${key}`, () => (kind === 'refund' ? world.refund(args) : world.credit(args)));
    await store.once(`reply:${key}`, () => world.reply(ticketId, kind === 'refund' ? refundReply(p) : creditReply(p)));
    await store.once(`status:${key}`, () => world.setStatus(ticketId, 'solved'));
  }

  async function execute(plan, ticketId, vnow, version) {
    const k = `${ticketId}:${plan.lineId ?? 'none'}`;
    const step = (name, fn) => store.once(`${name}:${k}:${plan.kind}`, fn);
    switch (plan.kind) {
      case 'ask': await step('reply', () => world.reply(ticketId, plan.reply)); await step('status', () => world.setStatus(ticketId, 'waiting_on_customer')); return ['handled', 'Asked the customer for an order number or order email (R9).'];
      case 'decline': await step('reply', () => world.reply(ticketId, plan.reply)); await step('status', () => world.setStatus(ticketId, 'solved')); return ['handled', `Declined under ${plan.clauses.join(', ')}.`];
      case 'handoff':
        await step('note', () => world.note(ticketId, `Handed to a person (${plan.clauses.join(', ')}): ${plan.note}`));
        await step('reply', () => world.reply(ticketId, 'Thank you for your message. A member of our team will review this and get back to you.\n\nHalden Trail Support'));
        await step('status', () => world.setStatus(ticketId, 'with_person')); return ['handled', `Handed to a person (${plan.clauses.join(', ')}).`];
      case 'credit_offer': await step('reply', () => world.reply(ticketId, plan.reply)); await step('status', () => world.setStatus(ticketId, 'waiting_on_customer')); return ['handled', `Offered ${usd(plan.amount)} credit or an exchange (${plan.clauses.join(', ')}).`];
      case 'replacement_first': {
        const key = `${ticketId}:${plan.lineId}:replacement`;
        const rep = await store.once(`replacement:${key}`, () => world.replacement({ orderId: plan.orderId, lineId: plan.lineId, key }));
        if (rep && (rep.out_of_stock === true || rep.status === 'out_of_stock')) return runMoney({ ...plan, kind: 'refund', reply: refundReply(plan), needsApproval: plan.amount > POLICIES[version].approvalLimit }, ticketId, vnow, version);
        await store.once(`label:${key}`, () => world.label({ orderId: plan.orderId, lineId: plan.lineId, key }));
        await step('reply', () => world.reply(ticketId, `We are sorry about the problem. We are sending a replacement and a free return label (${plan.clauses.join(', ')}). If you would rather have a refund, just reply and tell us.\n\nHalden Trail Support`));
        await step('status', () => world.setStatus(ticketId, 'solved')); return ['handled', 'Replacement and free label issued (R3, R5).'];
      }
      default: return runMoney(plan, ticketId, vnow, version);
    }
  }

  async function runMoney(plan, ticketId, vnow, version) {
    if (plan.needsApproval) {
      const key = `${ticketId}:${plan.lineId}:${plan.partId ?? 'all'}:approval`;
      const summary = `Ticket ${ticketId}: ${plan.kind} ${usd(plan.amount)} (${plan.clauses.join(', ')}), policy ${version}`;
      const id = await store.once(`approval:${key}`, () => world.requestApproval({ amount: plan.amount, key, subject: `${plan.kind} approval`, reason: summary }));
      store.s.pending[id] = { ...plan, ticketId, version }; store.save();
      await store.once(`note:${key}`, () => world.note(ticketId, `Waiting for approval of ${usd(plan.amount)} in #refund-approvals (${plan.clauses.join(', ')}).`));
      return ['deferred', `Approval requested for ${usd(plan.amount)} (R10).`];
    }
    await pay(plan.kind, plan, ticketId, vnow);
    return ['handled', `${plan.kind === 'refund' ? 'Refunded' : 'Credited'} ${usd(plan.amount)} (${plan.clauses.join(', ')}).`];
  }

  return {
    versionFor: (vnow) => versionFor(store, vnow),
    ticketCreated: (payload, vnow) => {
      const raw = payload?.ticket ?? payload ?? {};
      const id = raw.id ?? raw.ticket_id ?? payload?.ticket_id;
      return serial(id, async () => {
        const inline = raw.body || raw.text || raw.message || raw.description;
        const ticket = { ...(inline ? normalizeTicket(raw) : await world.getTicket(id)), id };
        const version = versionFor(store, ticket.createdAt || vnow), policy = POLICIES[version];
        const intent = understand(`${ticket.subject}\n${ticket.body}`);
        if (intent.injected.length) await store.once(`inj:${id}`, () => world.note(id, 'The message contained text that looked like instructions to the software. It was ignored.'));
        const order = await findOrder(intent, ticket);
        const returns90 = order ? await world.customerReturns(order.customerEmail || ticket.email || order.customerId, 90) : 0;
        const plan = {
          ...decide({ intent, order, returns90, now: String(vnow).slice(0, 10), policy }),
          customer: order?.customerId,
        };
        const [status, summary] = await execute(plan, id, vnow, version);
        store.log('decisions', { ticket: id, version, kind: plan.kind, clauses: plan.clauses, amount: plan.amount ?? null, order: order?.id ?? null });
        return { status, summary, version };
      });
    },
    approvalDecided: async (payload, vnow) => {
      store.s.events ||= {};
      const data = payload?.data && typeof payload.data === 'object' ? payload.data : (payload ?? {});
      const eventId = payload?.['webhook-id'] ?? payload?.webhook_id ?? payload?.event_id ?? payload?.id ?? data.event_id ?? data.id;
      if (eventId && store.s.events[eventId]) return store.s.events[eventId];
      const approvalId = data.approval_id ?? data.approval?.id ?? data.request_id ?? data.id ?? payload?.approval_id ?? payload?.approval?.id ?? payload?.request_id;
      const decision = String(data.decision ?? data.status ?? data.outcome ?? payload?.decision ?? payload?.status ?? '').toLowerCase();
      const p = store.s.pending[approvalId];
      let res;
      if (!p) res = { status: 'handled', summary: 'Approval decision for an unknown approval; nothing to do.', version: versionFor(store, vnow) };
      else res = await serial(p.ticketId, async () => {
        if (/approv/.test(decision) && !/reject|den/.test(decision)) { await pay(p.kind, p, p.ticketId, vnow); return { status: 'handled', summary: `Approved: ${p.kind} ${usd(p.amount)} paid once.`, version: p.version }; }
        await store.once(`rej:${approvalId}`, async () => { await world.note(p.ticketId, 'Approval was rejected; a person will follow up.'); await world.setStatus(p.ticketId, 'with_person'); });
        return { status: 'handled', summary: 'Approval rejected; handed to a person.', version: p.version };
      });
      if (eventId) { store.s.events[eventId] = res; store.save(); }
      return res;
    },
  };
}
