import {
  TIER_RANK,
  type ActualUsage,
  type ModelPricing,
  type PolicyConfig,
  type PolicyDecision,
  type SessionFeatures,
  type SwitchEstimate,
} from "./types.js";

export class SwitchCostEstimator {
  constructor(
    private readonly pricing: Record<string, ModelPricing>,
    private readonly policy: PolicyConfig
  ) {}

  public evaluate(features: SessionFeatures, candidate: PolicyDecision): SwitchEstimate {
    const curr = this.pricing?.[features.currentModelId];
    const next = this.pricing?.[candidate.modelId];

    const sameModel = features.currentModelId === candidate.modelId;
    const effortChanged = features.currentEffort !== candidate.effort;
    const effortInvalidatesCache = sameModel && effortChanged && curr && !curr.preservesCacheOnEffortChange;

    if (!curr || !next) {
      return {
        stayCostUsd: 0,
        switchCostUsd: 0,
        breakEvenCalls: null,
        shouldSwitch: false,
        cacheGateReason: "UNKNOWN_PRICING_NO_SWITCH",
        isCacheWarm: features.isCacheWarm,
        prefixTokens: features.estimatedPrefixTokens,
      };
    }

    if (sameModel && !effortInvalidatesCache) {
      const readRate = features.isCacheWarm ? curr.cacheReadPer1M : curr.inputPer1M;
      const stayCost = (features.estimatedPrefixTokens / 1_000_000) * readRate;
      return {
        stayCostUsd: stayCost,
        switchCostUsd: stayCost,
        breakEvenCalls: 0,
        shouldSwitch: false,
        cacheGateReason: effortChanged ? "SAME_MODEL_EFFORT_PRESERVES_CACHE" : "SAME_MODEL_NO_SWITCH",
        isCacheWarm: features.isCacheWarm,
        prefixTokens: features.estimatedPrefixTokens,
      };
    }

    const isCacheWarm =
      !features.wasCompactedSinceLastCall &&
      features.turnIndex > 0 &&
      features.timeSinceLastCallMs < (curr?.cacheTtlMs ?? 300_000);

    const prefixM = features.estimatedPrefixTokens / 1_000_000;
    const stayCostUsd = prefixM * (isCacheWarm ? curr.cacheReadPer1M : curr.inputPer1M);
    const switchCostUsd = prefixM * next.cacheWritePer1M;

    const isUpgrade = TIER_RANK[candidate.tier] > TIER_RANK[features.currentTier];
    const isDowngrade = TIER_RANK[candidate.tier] < TIER_RANK[features.currentTier];

    let breakEvenCalls: number | null = null;
    if (isDowngrade && isCacheWarm) {
      const denom = curr.cacheReadPer1M - next.cacheReadPer1M;
      breakEvenCalls = denom > 0 ? Math.max(0, (next.cacheWritePer1M - curr.cacheReadPer1M) / denom) : Infinity;
    }

    if (candidate.floorApplied || candidate.forcedBySignal) {
      return {
        stayCostUsd,
        switchCostUsd,
        breakEvenCalls,
        shouldSwitch: true,
        cacheGateReason: `FORCED_SWITCH:${candidate.ruleFired}`,
        isCacheWarm,
        prefixTokens: features.estimatedPrefixTokens,
      };
    }

    if (!isCacheWarm) {
      return {
        stayCostUsd,
        switchCostUsd,
        breakEvenCalls,
        shouldSwitch: true,
        cacheGateReason: features.wasCompactedSinceLastCall ? "COLD_CACHE_COMPACTION" : "COLD_CACHE_SWITCH",
        isCacheWarm,
        prefixTokens: features.estimatedPrefixTokens,
      };
    }

    if (effortInvalidatesCache) {
      return {
        stayCostUsd,
        switchCostUsd,
        breakEvenCalls: Infinity,
        shouldSwitch: false,
        cacheGateReason: "NO_EFFORT_CHANGE_WARM_CACHE_INVALIDATION",
        isCacheWarm,
        prefixTokens: features.estimatedPrefixTokens,
      };
    }

    const cachingCfg = this.policy?.caching || {
      expected_remaining_turns_default: 3,
      block_unamortized_downgrade: true,
      block_warm_upgrade_unless_forced: true,
    };

    if (isUpgrade && cachingCfg.block_warm_upgrade_unless_forced) {
      return {
        stayCostUsd,
        switchCostUsd,
        breakEvenCalls: null,
        shouldSwitch: false,
        cacheGateReason: "NO_SWITCH_WARM_UPGRADE_BLOCKED",
        isCacheWarm,
        prefixTokens: features.estimatedPrefixTokens,
      };
    }

    if (
      isDowngrade &&
      cachingCfg.block_unamortized_downgrade &&
      breakEvenCalls !== null &&
      cachingCfg.expected_remaining_turns_default <= breakEvenCalls
    ) {
      return {
        stayCostUsd,
        switchCostUsd,
        breakEvenCalls,
        shouldSwitch: false,
        cacheGateReason: `NO_SWITCH_UNAMORTIZED (k*=${breakEvenCalls.toFixed(2)} >= rem=${cachingCfg.expected_remaining_turns_default})`,
        isCacheWarm,
        prefixTokens: features.estimatedPrefixTokens,
      };
    }

    return {
      stayCostUsd,
      switchCostUsd,
      breakEvenCalls,
      shouldSwitch: true,
      cacheGateReason: "AMORTIZED_SWITCH_APPROVED",
      isCacheWarm,
      prefixTokens: features.estimatedPrefixTokens,
    };
  }

  public computeActualUsage(
    modelId: string,
    raw: { inputTokens: number; cacheReadTokens: number; cacheWriteTokens: number; outputTokens: number; latencyMs: number }
  ): ActualUsage {
    const p = this.pricing?.[modelId];
    if (!p) {
      console.error(`[WARN] Missing pricing entry in config/pricing.json for model '${modelId}' -> flagged UNPRICED`);
      return {
        ...raw,
        cachedInputCostUsd: 0,
        uncachedInputCostUsd: 0,
        cacheWriteCostUsd: 0,
        outputCostUsd: 0,
        costUsd: 0,
        pricingStatus: "UNPRICED",
        callLatenciesMs: [raw.latencyMs],
      };
    }
    const baseInputCost = (raw.inputTokens / 1_000_000) * p.inputPer1M;
    const cacheWriteCostUsd = (raw.cacheWriteTokens / 1_000_000) * p.cacheWritePer1M;
    const cachedInputCostUsd = (raw.cacheReadTokens / 1_000_000) * p.cacheReadPer1M;
    const uncachedInputCostUsd = baseInputCost + cacheWriteCostUsd;
    const outputCostUsd = (raw.outputTokens / 1_000_000) * p.outputPer1M;
    const costUsd = cachedInputCostUsd + uncachedInputCostUsd + outputCostUsd;

    return {
      ...raw,
      cachedInputCostUsd,
      uncachedInputCostUsd,
      cacheWriteCostUsd,
      outputCostUsd,
      costUsd,
      pricingStatus: "priced",
      callLatenciesMs: [raw.latencyMs],
    };
  }
}
