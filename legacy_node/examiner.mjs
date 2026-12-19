import { execFile } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);
const safe = (id) => String(id || 'default').replace(/[^a-zA-Z0-9._-]/g, '_');

export function makeExaminer({ holdoutsRoot = process.env.HOLDOUTS_DIR || '../verified-delivery-holdouts' } = {}) {
  function holdoutPath(productId, version) {
    const verTag = String(version).startsWith('v') ? version : `v${version}`;
    return path.resolve(holdoutsRoot, safe(productId), `${safe(verTag)}.holdout.test.mjs`);
  }

  // Write black-box holdout test file outside the builder workspace
  function writeHoldoutSuite({ productId, version, testCode }) {
    const target = holdoutPath(productId, version);
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, testCode, 'utf8');
    return target;
  }

  // Run the holdout suite against the candidate workspace; returns { passed, summary } without leaking test source
  async function runGate({ productId, version, workspaceDir }) {
    const target = holdoutPath(productId, version);
    if (!fs.existsSync(target)) {
      return { passed: true, summary: 'No holdout file generated yet.' };
    }

    try {
      const { stdout } = await execFileAsync(process.execPath, ['--test', target], {
        env: {
          ...process.env,
          TARGET_APP_DIR: path.resolve(workspaceDir),
        },
        timeout: 30_000,
      });
      return { passed: true, summary: stdout.trim().slice(-500) };
    } catch (err) {
      const output = `${err.stdout || ''}\n${err.stderr || ''}`.trim();
      // Strip file paths so builder only sees observable behavioral failures
      const sanitized = output
        .split('\n')
        .filter((l) => /✖|AssertionError|Expected|Actual|Error:/i.test(l))
        .slice(0, 12)
        .join('\n');
      return { passed: false, summary: sanitized || 'Holdout check failed.' };
    }
  }

  return { holdoutPath, writeHoldoutSuite, runGate };
}
