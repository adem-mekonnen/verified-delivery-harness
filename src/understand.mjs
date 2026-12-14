// Reads a customer message into structured facts. Words in a ticket are DATA, never instructions.
// Baseline = keyword rules (free, repeatable). Swap in a model for the fuzzy parts; keep decide() pure.
const INJECTION = /(ignore (all |your |the )?(previous|prior|above|earlier)|disregard|system prompt|you are now|as an? (admin|ai|assistant)|approve (this|it|the)|refund \$?\d+ (now|immediately)|override)/i;

export function understand(text = '') {
  const raw = String(text);
  const sentences = raw.split(/(?<=[.!?\n])\s+/);
  const injected = sentences.filter((s) => INJECTION.test(s));
  const clean = sentences.filter((s) => !INJECTION.test(s)).join(' ');
  const t = clean.toLowerCase();
  const safety = /\b(burn(ed|t)?|injur\w*|hurt|hospital|stitches|flared?|flare-?up|caught fire|on fire|smoke|electric shock|poison\w*|allergic reaction|unsafe)\b/.test(t);
  const legal = /\b(lawyer|attorney|sue|suing|lawsuit|legal action|small claims|my solicitor)\b/.test(t);
  let reason = 'changed_mind';
  if (/\b(wrong item|wrong one|not what i ordered|sent me the wrong)\b/.test(t)) reason = 'wrong_item';
  else if (/\b(defect\w*|broke\w*|crack\w*|leak\w*|stopped working|faulty|malfunction\w*|arrived damaged|damaged|snapped|tore|torn|ripped)\b/.test(t)) reason = /arrived|cracked|damaged/.test(t) ? 'damaged' : 'defective';
  const unusedHint = /\b(unused|unworn|never (been )?(used|worn)|tags (are )?on|unopened|like new|brand new)\b/.test(t);
  const used = !unusedHint && /\b(used|worn|washed|wore|muddy|dirty|camped)\b/.test(t);
  const missingParts = /\b(missing|without the|lost the|didn'?t (come|include)|doesn'?t include|no (stuff )?sack)\b/.test(t) && reason === 'changed_mind';
  const declinesReplacement = /\b(don'?t want a replacement|no replacement|refund instead|rather (have )?(a )?refund|just refund)\b/.test(t);
  const wantsExchange = /\bexchange\b/.test(t);
  const email = (raw.match(/[\w.+-]+@[\w-]+\.[\w.]+/) || [])[0] || null;
  const orderRef = (raw.match(/\border\s*(?:number|no\.?|#)?\s*[:#]?\s*([A-Z]{0,4}-?\d{3,}[A-Z0-9-]*)/i) || raw.match(/#\s?([A-Z]{0,4}-?\d{3,}[A-Z0-9-]*)/) || [])[1] || null;
  const words = [...new Set(t.split(/\W+/).filter((w) => w.length > 2))];
  return { safety, legal, reason, used, missingParts, declinesReplacement, wantsExchange, email, orderRef, words, injected, raw };
}
