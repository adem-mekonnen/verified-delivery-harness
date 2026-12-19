// Halden Trail returns policy as pure code. No I/O, no model: same facts -> same decision.
// All money is integer cents. Dates are 'YYYY-MM-DD' (first 10 chars of an ISO string).

export const POLICIES = {
  '1.0.0': { version: '1.0.0', approvalLimit: 25000, lateBonusBp: 0, holidayWindow: false },
  '1.1.0': { version: '1.1.0', approvalLimit: 15000, lateBonusBp: 1000, holidayWindow: true },
};
const BASE = { labelFee: 800, incompleteBp: 1500, defectDays: 365, lateEndDay: 60, maxReturns90: 3 };

export const day = (iso) => { const [y, m, d] = String(iso).slice(0, 10).split('-').map(Number); return Date.UTC(y, m - 1, d) / 86400000; };
export const daysBetween = (from, to) => day(to) - day(from); // delivery day = day 0
export const usd = (c) => `$${(c / 100).toFixed(2)}`;
const isHoliday = (iso) => { const s = String(iso).slice(5, 10); return s >= '11-15' && s <= '12-31'; };
const windowDays = (P, deliveredAt) => (P.holidayWindow && isHoliday(deliveredAt) ? 45 : 30);

const SIGN = 'Halden Trail Support';
const reply = (body) => `${body}\n\n${SIGN}`;

export function pickLine(order, intent) {
  if (order.lines.length === 1) return order.lines[0];
  const words = new Set((intent.words || []));
  let best = null, score = 0;
  for (const l of order.lines) {
    const names = [l.name, ...(l.kitParts || []).map((p) => p.name)].join(' ').toLowerCase().split(/\W+/).filter((w) => w.length > 2);
    const s = names.filter((w) => words.has(w) || words.has(w.replace(/s$/, ''))).length;
    if (s > score) { best = l; score = s; }
  }
  return best;
}
function pickPart(line, intent) {
  if (!line.kitParts?.length) return null;
  const words = new Set(intent.words || []);
  const hit = line.kitParts.filter((p) => p.name.toLowerCase().split(/\W+/).some((w) => w.length > 2 && (words.has(w) || words.has(w.replace(/s$/, '')))));
  return hit.length === 1 ? hit[0] : null; // whole kit (or unclear) -> kit price
}

export function decide({ intent, order, returns90 = 0, now, policy }) {
  const P = { ...BASE, ...policy };
  const out = (o) => ({ clauses: [], ...o });
  if (intent.safety || intent.legal)
    return out({ kind: 'handoff', clauses: ['R11'], note: intent.safety ? 'Injury or safety incident reported.' : 'Legal threat in the message.' });
  if (!order)
    return out({ kind: 'ask', clauses: ['R9'], reply: reply('Thanks for getting in touch. To look into your return, please send us your order number, or the email address the order was placed with.') });
  if (order.openDispute) return out({ kind: 'handoff', clauses: ['R11'], note: 'Open payment dispute on this order.' });
  if (returns90 > P.maxReturns90) return out({ kind: 'handoff', clauses: ['R11'], note: `${returns90} returns by this customer in the last 90 days.` });

  const line = pickLine(order, intent);
  if (!line) return out({ kind: 'ask', clauses: [], reply: reply('Thanks for your message. Which item from the order would you like to return?') });
  const days = daysBetween(order.deliveredAt, now);
  const remaining = Math.max(0, line.paid - (line.refunded || 0));
  const part = pickPart(line, intent);
  const sum = (line.kitParts || []).reduce((a, p) => a + p.list, 0);
  let base = part ? Math.round((line.paid * part.list) / sum) : line.paid;
  const clauses = part ? ['R12'] : [];
  const meta = { orderId: order.id, lineId: line.id, partId: part?.id ?? null, days };

  // R3 defect / Halden Trail's error (damaged, wrong item): replacement first, free label, shipping refunded.
  if (['defective', 'damaged', 'wrong_item'].includes(intent.reason)) {
    if (days > P.defectDays) return out({ kind: 'decline', clauses: ['R3'], ...meta, reply: reply('Thanks for letting us know. Defect cover (R3) lasts one year from delivery, so we cannot cover this item now.') });
    const amount = Math.min(base, remaining) + (order.shippingFee || 0);
    const plan = { ...meta, clauses: ['R3', 'R5', ...clauses], amount };
    if (intent.declinesReplacement) return withApproval({ ...plan, kind: 'refund', reply: refundReply(plan) }, P);
    return out({ ...plan, kind: 'replacement_first' });
  }
  if (line.finalSale) return out({ kind: 'decline', clauses: ['R4'], ...meta, reply: reply('Thank you for your message. This item was sold as final sale, so under R4 we cannot take it back unless it is defective.') });
  if (intent.used) return out({ kind: 'decline', clauses: ['R1'], ...meta, reply: reply('Thank you for your message. Under R1 we can only take back unused items in original condition.') });

  if (intent.missingParts) { base = Math.round((base * (10000 - P.incompleteBp)) / 10000); clauses.push('R7'); }
  let net = Math.min(Math.max(0, base - P.labelFee), remaining); // R5 label fee once, R6 cap
  clauses.push('R5');
  const window = windowDays(P, order.deliveredAt);
  if (days <= window) {
    clauses.unshift('R1');
    const gift = !!order.gift; if (gift) clauses.push('R8');
    const plan = { ...meta, clauses, amount: net, kind: gift ? 'credit' : 'refund' };
    return withApproval({ ...plan, reply: plan.kind === 'refund' ? refundReply(plan) : creditReply(plan) }, P);
  }
  if (days <= P.lateEndDay) {
    clauses.unshift('R2'); if (order.gift) clauses.push('R8');
    net = Math.round((net * (10000 + P.lateBonusBp)) / 10000);
    return out({ kind: 'credit_offer', ...meta, clauses, amount: net,
      reply: reply(`Thank you for your message. Your return is past the refund window, so under ${clauses.join(', ')} we can offer store credit of ${usd(net)}${P.lateBonusBp ? ' (including a 10% bonus)' : ''} or an exchange. Which would you prefer?`) });
  }
  return out({ kind: 'decline', clauses: ['R2'], ...meta, reply: reply('Thank you for your message. This order is more than 60 days past delivery, so under R2 we cannot take the return.') });
}

function withApproval(plan, P) { return { ...plan, needsApproval: plan.amount > P.approvalLimit, ...(plan.amount > P.approvalLimit ? { clauses: [...new Set([...plan.clauses, 'R10'])] } : {}) }; }
export const refundReply = (p) => reply(`We have refunded ${usd(p.amount)} to your original payment method. This follows ${p.clauses.join(', ')} of our returns policy.`);
export const creditReply = (p) => reply(`We have issued ${usd(p.amount)} in store credit. This follows ${p.clauses.join(', ')} of our returns policy.`);
