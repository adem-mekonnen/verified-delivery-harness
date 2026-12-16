export type Tier = "economy" | "standard" | "frontier";
export type Effort = "off" | "minimal" | "low" | "medium" | "high" | "xhigh";

export const TIER_RANK: Record<Tier, number> = {
  economy: 0,
  standard: 1,
  frontier: 2,
};

export const EFFORT_RANK: Record<Effort, number> = {
  off: 0,
  minimal: 1,
  low: 2,
  medium: 3,
  high: 4,
  xhigh: 5,
};

export interface ModelPricing {
  provider: string;
  tier: Tier;
  inputPer1M: number;
  cacheWritePer1M: number;
  cacheReadPer1M: number;
  outputPer1M: number;
  cacheTtlMs: number;
  preservesCacheOnEffortChange: boolean;
}

export interface PolicyConfig {
  version: string;
  name: string;
  tiers: Record<Tier, { model: string; default_effort: Effort }>;
  limits: {
    cost_ceiling_per_task_usd: number;
    latency_target_ms: number;
  };
  path_floors: Array<{
    pattern: string;
    minimum_tier: Tier;
    minimum_effort: Effort;
    reason: string;
  }>;
  progression: {
    exploratory_turns_max: number;
    step_up_consecutive_failures: number;
    step_up_same_file_edits: number;
    step_up_turns_without_progress: number;
    step_down_on_clean_test: boolean;
    step_down_on_compaction: boolean;
  };
  caching: {
    expected_remaining_turns_default: number;
    block_unamortized_downgrade: boolean;
    block_warm_upgrade_unless_forced: boolean;
  };
}

export interface SessionFeatures {
  sessionId: string;
  turnIndex: number;
  estimatedPrefixTokens: number;
  timeSinceLastCallMs: number;
  isCacheWarm: boolean;
  wasCompactedSinceLastCall: boolean;
  consecutiveFailures: number;
  sameRegionEditCount: number;
  turnsWithoutProgress: number;
  lastTestPassed: boolean;
  touchedPaths: string[];
  promptMentionsSensitivePaths: string[];
  currentModelId: string;
  currentTier: Tier;
  currentEffort: Effort;
  spentUsd: number;
  lastCallLatencyMs: number;
  isSubtask: boolean;
}

export interface EngineAdvice {
  suggestedTier: Tier;
  suggestedEffort: Effort;
  confidence: number;
  reason: string;
  rawInputs?: Record<string, unknown>;
}

export interface DecisionEngine {
  readonly name: string;
  advise(promptOrSpec: string, features: SessionFeatures): Promise<EngineAdvice>;
}

export interface PolicyDecision {
  tier: Tier;
  modelId: string;
  effort: Effort;
  ruleFired: string;
  floorMatched: boolean;
  floorApplied: boolean;
  floorMinTier?: Tier;
  floorMinEffort?: Effort;
  forcedBySignal: boolean;
  reason: string;
}

export interface SwitchEstimate {
  stayCostUsd: number;
  switchCostUsd: number;
  breakEvenCalls: number | null;
  shouldSwitch: boolean;
  cacheGateReason: string;
  isCacheWarm: boolean;
  prefixTokens: number;
}

export interface ActualUsage {
  inputTokens: number;
  cacheReadTokens: number;
  cacheWriteTokens: number;
  outputTokens: number;
  cachedInputCostUsd: number;
  uncachedInputCostUsd: number; // baseInputCostUsd + cacheWriteCostUsd
  cacheWriteCostUsd: number;
  outputCostUsd: number;
  costUsd: number;
  pricingStatus: "priced" | "UNPRICED";
  latencyMs: number;
  callLatenciesMs: number[];
}

export interface DecisionTraceRecord {
  decisionId: string;
  timestamp: string;
  sessionId: string;
  taskId: string;
  turnIndex: number;
  level: "turn" | "subtask";
  routingMode: "adaptive" | "pinned_override" | "baseline_pinned";
  pluginLoadedMarker: string;
  engineName: string;
  engineInputs: SessionFeatures;
  engineOutput: EngineAdvice;
  policyVersion: string;
  policyRuleFired: string;
  chosenModelId: string;
  chosenTier: Tier;
  chosenEffort: Effort;
  switchedModel: boolean;
  previousModelId: string;
  cacheCompactionReset: boolean;
  thinkingBlocksDroppedRisk: boolean;
  estimates: SwitchEstimate;
  actualUsage?: ActualUsage;
  taskOutcome?: "passed" | "failed" | "unknown";
  harborResultPath?: string;
}