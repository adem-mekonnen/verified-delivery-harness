import { loadWeights } from "../config-loader.js";
import type { DecisionEngine, EngineAdvice, Effort, SessionFeatures, Tier } from "../types.js";

export class RulesEngine implements DecisionEngine {
  public readonly name = "rules-feature-v1";
  private readonly cfg = loadWeights();

  public async advise(_promptOrSpec: string, f: SessionFeatures): Promise<EngineAdvice> {
    if (f.isSubtask) {
      return {
        suggestedTier: "economy",
        suggestedEffort: "low",
        confidence: 0.95,
        reason: "Cold-context subtask routed to economy tier",
        rawInputs: { isSubtask: true },
      };
    }

    const w = this.cfg.weights;
    const score =
      this.cfg.bias +
      w.consecutiveFailures * f.consecutiveFailures +
      w.sameRegionEditCount * f.sameRegionEditCount +
      w.turnsWithoutProgress * f.turnsWithoutProgress +
      w.prefixTokensPer10k * (f.estimatedPrefixTokens / 10000) +
      w.isSubtask * (f.isSubtask ? 1 : 0) +
      w.lastTestPassed * (f.lastTestPassed ? 1 : 0);

    let suggestedTier: Tier = "economy";
    let suggestedEffort: Effort = "low";
    let reason = `Linear score ${score.toFixed(2)} favors economy`;

    if (f.turnIndex < 2 && score < this.cfg.thresholds.standardScore) {
      suggestedTier = "economy";
      suggestedEffort = "low";
      reason = `Exploratory turn ${f.turnIndex}: cheap context discovery`;
    } else if (score >= this.cfg.thresholds.frontierScore) {
      suggestedTier = "frontier";
      suggestedEffort = f.consecutiveFailures >= 3 ? "high" : "medium";
      reason = `Score ${score.toFixed(2)} >= ${this.cfg.thresholds.frontierScore}`;
    } else if (score >= this.cfg.thresholds.standardScore) {
      suggestedTier = "standard";
      suggestedEffort = "medium";
      reason = `Score ${score.toFixed(2)} >= ${this.cfg.thresholds.standardScore}`;
    }

    const confidence = Math.min(0.99, Math.max(0.55, 0.6 + Math.abs(score) * 0.12));
    return {
      suggestedTier,
      suggestedEffort,
      confidence,
      reason,
      rawInputs: { score, turnIndex: f.turnIndex, consecutiveFailures: f.consecutiveFailures },
    };
  }
}