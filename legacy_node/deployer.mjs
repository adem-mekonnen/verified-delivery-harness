import { spawn } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

export function makeDeployer({ store, basePort = 4100 } = {}) {
  const running = new Map(); // `${productId}:${version}` -> { child, port, version, commitSha, inflight }
  let nextPort = basePort;

  async function waitForHealth(port, timeoutMs = 15_000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      try {
        const res = await fetch(`http://127.0.0.1:${port}/health`);
        if (res.ok) return true;
      } catch {
        // Process still starting
      }
      await sleep(250);
    }
    throw new Error(`App on port ${port} failed /health probe within ${timeoutMs}ms`);
  }

  async function deployVersion({ productId, version, commitSha, workspaceDir, world }) {
    const port = nextPort++;
    const entry = path.resolve(workspaceDir, 'src', 'app.mjs');
    if (!fs.existsSync(entry)) {
      throw new Error(`Missing product entrypoint: ${entry}`);
    }

    const child = spawn(process.execPath, [entry], {
      cwd: path.resolve(workspaceDir),
      env: {
        ...process.env,
        PORT: String(port),
        PRODUCT_ID: productId,
        APP_VERSION: version,
        WORLD_MCP_URL: world?.mcp_url || '',
        WORLD_APP_TOKEN: world?.app_token || '',
      },
      stdio: ['ignore', 'pipe', 'pipe'],
    });

    child.stderr.on('data', (d) => store.log('app-stderr', { productId, version, msg: d.toString().slice(0, 500) }));

    await waitForHealth(port);

    const key = `${productId}:${version}`;
    const previousKey = [...running.keys()].find((k) => k.startsWith(`${productId}:`) && k !== key);
    running.set(key, { child, port, version, commitSha, inflight: 0 });

    store.recordDeploy(productId, { version, commit_sha: commitSha, port, healthy: true, started_at: new Date().toISOString() }, 'cutover');

    // Drain and stop previous version after atomic cutover
    if (previousKey) {
      const old = running.get(previousKey);
      running.delete(previousKey);
      const drainDeadline = Date.now() + 10_000;
      while (old.inflight > 0 && Date.now() < drainDeadline) {
        await sleep(100);
      }
      old.child.kill('SIGTERM');
      store.recordDeploy(productId, { version: old.version, port: old.port, healthy: false }, 'drained_and_stopped');
    }

    return { version, port, commitSha };
  }

  async function forwardDelivery(productId, delivery) {
    const active = [...running.values()].find((r) => r.child.exitCode === null);
    if (!active) return null; // Caller falls back to in-process desk if no external workspace app is running

    active.inflight++;
    try {
      const res = await fetch(`http://127.0.0.1:${active.port}/deliver`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(delivery),
      });
      if (!res.ok) throw new Error(`App HTTP ${res.status}: ${await res.text()}`);
      const body = await res.json();
      return { ...body, version: body.version || active.version };
    } finally {
      active.inflight--;
    }
  }

  function stopAll() {
    for (const proc of running.values()) proc.child.kill('SIGTERM');
    running.clear();
  }

  return { deployVersion, forwardDelivery, stopAll };
}
