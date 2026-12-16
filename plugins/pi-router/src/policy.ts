import {
  EFFORT_RANK,
  TIER_RANK,
  type Effort,
  type EngineAdvice,
  type PolicyConfig,
  type PolicyDecision,
  type SessionFeatures,
  type Tier,
} from "./types.js";

function maxTier(a: Tier, b: Tier): Tier {
  return TIER_RANK[a] >= TIER_RANK[b] ? a : b;
}

function maxEffort(a: Effort, b: Effort): Effort {
  return EFFORT_RANK[a] >= EFFORT_RANK[b] ? a : b;
}

export class PolicyEngine {
  constructor(private readonly policy: PolicyConfig) {}

  public evaluate(advice: EngineAdvice, f: SessionFeatures): PolicyDecision {
    let tier: Tier = advice.suggestedTier;
    let effort: Effort = advice.suggestedEffort;
    let ruleFired = "ENGINE_ADVICE_ACCEPTED";
    let floorMatched = false;
    let floorApplied = false;
    let floorMinTier: Tier | undefined;
    let floorMinEffort: Effort | undefined;
    let forcedBySignal = false;
    let reason = advice.reason;

    // Safe fallbacks in case sections are omitted or undefined in YAML
    const floors = this.policy?.path_floors || [];
    const limits = this.policy?.limits || { cost_ceiling_per_task_usd: 2.0, latency_target_ms: 8000 };
    const tiers = this.policy?.tiers || {
      economy: { model: "deepseek/deepseek-chat", default_effort: "low" as Effort },
      standard: { model: "openai/gpt-4o-mini", default_effort: "medium" as Effort },
      frontier: { model: "openai/gpt-4o", default_effort: "medium" as Effort },
    };
    const prog = this.policy?.progression || {
      exploratory_turns_max: 2,
      step_up_consecutive_failures: 2,
      step_up_same_file_edits: 3,
      step_up_turns_without_progress: 3,
      step_down_on_clean_test: true,
      step_down_on_compaction: true,
    };

    // Helper to get modelId safely
    const getModel = (t: Tier): string => tiers[t]?.model || tiers.frontier?.model || "openai/gpt-4o";

    // 1. Evaluate sensitive path floors FIRST
    const allPathsToCheck = [...f.touchedPaths, ...f.promptMentionsSensitivePaths];
    for (const floor of floors) {
      const regex = new RegExp(floor.pattern, "i");
      if (allPathsToCheck.some((p) => regex.test(p))) {
        floorMatched = true;
        floorMinTier = floorMinTier ? maxTier(floorMinTier, floor.minimum_tier) : floor.minimum_tier;
        floorMinEffort = floorMinEffort ? maxEffort(floorMinEffort, floor.minimum_effort) : floor.minimum_effort;

        const clampedTier = maxTier(tier, floor.minimum_tier);
        const clampedEffort = maxEffort(effort, floor.minimum_effort);
        if (clampedTier !== tier || clampedEffort !== effort) {
          floorApplied = true;
          ruleFired = `PATH_FLOOR_ENFORCED:${floor.minimum_tier.toUpperCase()}`;
          reason = floor.reason;
        }
        tier = clampedTier;
        effort = clampedEffort;
      }
    }

    // 2. Cost ceiling per task (clamps to economy, EXCEPT active floors still hold)
    if (f.spentUsd >= limits.cost_ceiling_per_task_usd) {
      if (floorMatched && floorMinTier && floorMinEffort) {
        return {
          tier: floorMinTier,
          modelId: getModel(floorMinTier),
          effort: floorMinEffort,
          ruleFired: "COST_CEILING_FLOOR_OVERRIDE",
          floorMatched: true,
          floorApplied: true,
          floorMinTier,
          floorMinEffort,
          forcedBySignal: true,
          reason: `Spend $${f.spentUsd.toFixed(3)} >= ceiling, but sensitive floor (${floorMinTier}) holds`,
        };
      }
      return {
        tier: "economy",
        modelId: getModel("economy"),
        effort: "low",
        ruleFired: "COST_CEILING_EXCEEDED",
        floorMatched: false,
        floorApplied: false,
        forcedBySignal: true,
        reason: `Task spend $${f.spentUsd.toFixed(3)} >= ceiling $${limits.cost_ceiling_per_task_usd}`,
      };
    }

    // 3. Latency target effort cap (never lowers below matched floor)
    if (f.lastCallLatencyMs > limits.latency_target_ms && effort === "high") {
      const cappedEffort = floorMinEffort ? maxEffort("medium", floorMinEffort) : "medium";
      if (cappedEffort !== effort) {
        effort = cappedEffort;
        ruleFired = "LATENCY_TARGET_EFFORT_CAP";
        reason = `Previous call latency ${f.lastCallLatencyMs}ms > ${limits.latency_target_ms}ms`;
      }
    }

    // 4. Execution-signal step-up
    if (
      f.consecutiveFailures >= prog.step_up_consecutive_failures ||
      f.sameRegionEditCount >= prog.step_up_same_file_edits ||
      f.turnsWithoutProgress >= prog.step_up_turns_without_progress
    ) {
      tier = maxTier(tier, "frontier");
      effort = maxEffort(effort, f.consecutiveFailures >= 3 ? "high" : "medium");
      forcedBySignal = true;
      ruleFired = "EXECUTION_SIGNAL_STEP_UP";
      reason = `failures=${f.consecutiveFailures}, regionEdits=${f.sameRegionEditCount}, stagnant=${f.turnsWithoutProgress}`;
    }

    // 5. Explicit step-down (only on clean test or compaction, never below matched floor)
    if (!forcedBySignal && !floorMatched) {
      if (prog.step_down_on_clean_test && f.lastTestPassed && TIER_RANK[tier] > TIER_RANK.standard) {
        tier = "standard";
        effort = "low";
        ruleFired = "CLEAN_TEST_STEP_DOWN";
        reason = "Tests passed (exit 0); stepping down tier";
      } else if (prog.step_down_on_compaction && f.wasCompactedSinceLastCall) {
        tier = "standard";
        effort = "low";
        ruleFired = "COMPACTION_RESET_STEP_DOWN";
        reason = "Compaction reset cache; cheap restart on standard tier";
      }
    }

    return {
      tier,
      modelId: getModel(tier),
      effort,
      ruleFired,
      floorMatched,
      floorApplied,
      floorMinTier,
      floorMinEffort,
      forcedBySignal,
      reason,
    };
  }
}