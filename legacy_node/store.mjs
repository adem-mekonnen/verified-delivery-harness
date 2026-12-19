import fs from 'node:fs';
import path from 'node:path';

const safe = (id) => String(id || 'default').replace(/[^a-zA-Z0-9._-]/g, '_');

export function openStore(dir = process.env.DATA_DIR || './data', rootDir = process.env.ARTIFACTS_DIR || '.') {
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, 'state.json');
  let s = {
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
  if (fs.existsSync(file)) {
    s = { ...s, ...JSON.parse(fs.readFileSync(file, 'utf8')) };
  }

  const writeAtomic = (target, payload) => {
    fs.mkdirSync(path.dirname(target), { recursive: true });
    const content = typeof payload === 'string' ? payload : JSON.stringify(payload, null, 2);
    fs.writeFileSync(target + '.tmp', content);
    fs.renameSync(target + '.tmp', target);
  };

  const appendJsonl = (target, row) => {
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.appendFileSync(target, JSON.stringify({ ts: new Date().toISOString(), ...row }) + '\n');
  };

  const save = () => writeAtomic(file, JSON.stringify(s));
  const emitArtifacts = rootDir !== null && dir === './data';

  return {
    s,
    save,

    // Stage run telemetry -> data/ledger.jsonl + ledger/<product_id>/runs.jsonl
    ledger(row) {
      appendJsonl(path.join(dir, 'ledger.jsonl'), row);
      if (emitArtifacts && row.product) {
        appendJsonl(path.join(rootDir, 'ledger', safe(row.product), 'runs.jsonl'), row);
      }
    },

    // General logs -> data/<name>.jsonl + deliveries/<product_id>/deliveries.jsonl
    log(name, row) {
      appendJsonl(path.join(dir, `${name}.jsonl`), row);
      if (emitArtifacts && name === 'deliveries' && row.product_id) {
        appendJsonl(path.join(rootDir, 'deliveries', safe(row.product_id), 'deliveries.jsonl'), row);
      }
    },

    // Discovery Q&A transcript -> conversations/<product_id>/<order_id>.json
    writeConversation(productId, orderId, data) {
      if (!emitArtifacts) return;
      writeAtomic(path.join(rootDir, 'conversations', safe(productId), `${safe(orderId)}.json`), {
        ts: new Date().toISOString(),
        product_id: productId,
        order_id: orderId,
        ...data,
      });
    },

    // Versioned specification -> mold/<product_id>/v<version>.json
    writeMold(productId, version, moldObj) {
      if (!emitArtifacts) return;
      const verTag = String(version).startsWith('v') ? version : `v${version}`;
      writeAtomic(path.join(rootDir, 'mold', safe(productId), `${safe(verTag)}.json`), moldObj);
    },

    // Change order record -> changes/<product_id>/<order_id>.json
    writeChange(productId, orderId, changeObj) {
      if (!emitArtifacts) return;
      writeAtomic(path.join(rootDir, 'changes', safe(productId), `${safe(orderId)}.json`), {
        ts: new Date().toISOString(),
        product_id: productId,
        order_id: orderId,
        ...changeObj,
      });
    },

    // Blue-green live state -> deploy/<product_id>/live.json + history.jsonl
    recordDeploy(productId, liveState, event = 'cutover') {
      if (!emitArtifacts) return;
      const base = path.join(rootDir, 'deploy', safe(productId));
      writeAtomic(path.join(base, 'live.json'), { updated_at: new Date().toISOString(), ...liveState });
      appendJsonl(path.join(base, 'history.jsonl'), { event, ...liveState });
    },

    // Reset run-scoped state when a new run starts so policy/dedupe/pending state does not leak across runs.
    resetRun(runId = null) {
      s.run_id = runId ?? null;
      s.products = {};
      s.deliveries = {};
      s.actions = {};
      s.pending = {};
      s.events = {};
      s.relay_results = {};
      s.policy = { active: '1.0.0', effectiveAt: null, history: [] };
      save();
    },

    // Run a side effect at most once per key, ever (survives retries, duplicates and restarts).
    async once(key, fn) {
      if (key in s.actions) return s.actions[key];
      const v = (await fn()) ?? null;
      s.actions[key] = v;
      save();
      return v;
    },
  };
}
