import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import yaml from "js-yaml";
import type { ModelPricing, PolicyConfig } from "./types.js";

export interface WeightsConfig {
  version: string;
  bias: number;
  weights: {
    consecutiveFailures: number;
    sameRegionEditCount: number;
    turnsWithoutProgress: number;
    prefixTokensPer10k: number;
    isSubtask: number;
    lastTestPassed: number;
    [key: string]: number;
  };
  thresholds: {
    frontierScore: number;
    standardScore: number;
  };
}

declare const __EMBEDDED_POLICY__: PolicyConfig | undefined;
declare const __EMBEDDED_PRICING__: Record<string, ModelPricing> | undefined;
declare const __EMBEDDED_WEIGHTS__: WeightsConfig | undefined;

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const CANDIDATE_ROOTS = [
  path.resolve(__dirname, ".."),
  process.cwd(),
  "/tmp/pi-agent/extensions",
  "/root/.pi/agent/extensions",
  "/root/.pi/agent/extensions/routed-harness",
];

function findConfigFile(relPath: string): string | null {
  for (const root of CANDIDATE_ROOTS) {
    const full = path.join(root, relPath);
    if (fs.existsSync(full)) return full;
  }
  return null;
}

const FALLBACK_POLICY: PolicyConfig = {
  version: "1.0.0",
  name: "Copperline Engineering Routing Policy",
  tiers: {
    economy: { model: "deepseek/deepseek-chat", default_effort: "low" },
    standard: { model: "openai/gpt-4o-mini", default_effort: "medium" },
    frontier: { model: "openai/gpt-4o", default_effort: "medium" },
  },
  limits: { cost_ceiling_per_task_usd: 2.0, latency_target_ms: 8000 },
  path_floors: [
    { pattern: "(^|/)payments/", minimum_tier: "frontier", minimum_effort: "medium", reason: "PCI / payment floor" },
    { pattern: "(^|/)auth/", minimum_tier: "frontier", minimum_effort: "high", reason: "Auth floor" },
    { pattern: "(^|/)migrations/", minimum_tier: "standard", minimum_effort: "medium", reason: "Migrations floor" },
  ],
  progression: {
    exploratory_turns_max: 2,
    step_up_consecutive_failures: 2,
    step_up_same_file_edits: 3,
    step_up_turns_without_progress: 3,
    step_down_on_clean_test: true,
    step_down_on_compaction: true,
  },
  caching: {
    expected_remaining_turns_default: 3,
    block_unamortized_downgrade: true,
    block_warm_upgrade_unless_forced: true,
  },
};

const FALLBACK_PRICING: Record<string, ModelPricing> = {
  "openai/gpt-4o": {
    provider: "openai",
    tier: "frontier",
    inputPer1M: 2.50,
    cacheWritePer1M: 2.50,
    cacheReadPer1M: 1.25,
    outputPer1M: 10.00,
    cacheTtlMs: 300000,
    preservesCacheOnEffortChange: true,
  },
  "openai/gpt-4o-mini": {
    provider: "openai",
    tier: "standard",
    inputPer1M: 0.15,
    cacheWritePer1M: 0.15,
    cacheReadPer1M: 0.075,
    outputPer1M: 0.60,
    cacheTtlMs: 300000,
    preservesCacheOnEffortChange: true,
  },
  "deepseek/deepseek-chat": {
    provider: "deepseek",
    tier: "economy",
    inputPer1M: 0.14,
    cacheWritePer1M: 0.14,
    cacheReadPer1M: 0.014,
    outputPer1M: 0.28,
    cacheTtlMs: 300000,
    preservesCacheOnEffortChange: true,
  },
};

const FALLBACK_WEIGHTS: WeightsConfig = {
  version: "1.0.0",
  bias: -0.5,
  weights: {
    consecutiveFailures: 1.2,
    sameRegionEditCount: 0.6,
    turnsWithoutProgress: 0.7,
    prefixTokensPer10k: 0.15,
    isSubtask: -2.0,
    lastTestPassed: -1.5,
  },
  thresholds: { frontierScore: 1.4, standardScore: 0.2 },
};

export function loadPolicy(): PolicyConfig {
  const filePath = process.env.PI_ROUTER_POLICY_PATH || findConfigFile("config/policy.yaml");
  if (filePath) {
    try {
      const loaded = yaml.load(fs.readFileSync(filePath, "utf8")) as Partial<PolicyConfig> | null;
      if (loaded && typeof loaded === "object") {
        return {
          ...FALLBACK_POLICY,
          ...loaded,
          tiers: { ...FALLBACK_POLICY.tiers, ...(loaded.tiers || {}) },
          limits: { ...FALLBACK_POLICY.limits, ...(loaded.limits || {}) },
          progression: { ...FALLBACK_POLICY.progression, ...(loaded.progression || {}) },
          caching: { ...FALLBACK_POLICY.caching, ...(loaded.caching || {}) },
          path_floors: loaded.path_floors || FALLBACK_POLICY.path_floors,
        };
      }
    } catch {
      // Fall through to embedded / fallback
    }
  }
  if (typeof __EMBEDDED_POLICY__ !== "undefined") return __EMBEDDED_POLICY__;
  return FALLBACK_POLICY;
}

export function loadPricing(): Record<string, ModelPricing> {
  const filePath = process.env.PI_ROUTER_PRICING_PATH || findConfigFile("config/pricing.json");
  if (filePath) {
    try {
      const raw = JSON.parse(fs.readFileSync(filePath, "utf8"));
      if (raw?.models) return { ...FALLBACK_PRICING, ...raw.models };
    } catch {
      // Fall through to embedded / fallback
    }
  }
  if (typeof __EMBEDDED_PRICING__ !== "undefined") return __EMBEDDED_PRICING__;
  return FALLBACK_PRICING;
}

export function loadWeights(): WeightsConfig {
  const filePath = findConfigFile("config/weights.json");
  if (filePath) {
    try {
      const raw = JSON.parse(fs.readFileSync(filePath, "utf8"));
      if (raw?.weights) {
        return {
          ...FALLBACK_WEIGHTS,
          ...raw,
          weights: { ...FALLBACK_WEIGHTS.weights, ...raw.weights },
          thresholds: { ...FALLBACK_WEIGHTS.thresholds, ...raw.thresholds },
        };
      }
    } catch {
      // Fall through to embedded / fallback
    }
  }
  if (typeof __EMBEDDED_WEIGHTS__ !== "undefined") return __EMBEDDED_WEIGHTS__;
  return FALLBACK_WEIGHTS;
}