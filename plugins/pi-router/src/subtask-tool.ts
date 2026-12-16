import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import type { SwitchCostEstimator } from "./cost-estimator.js";
import type { PolicyEngine } from "./policy.js";
import type { TraceLogger } from "./trace-logger.js";
import { EFFORT_RANK, TIER_RANK, type DecisionEngine, type SessionFeatures, type Tier } from "./types.js";

type PiSdkModule = {
  createAgentSession: (opts: Record<string, unknown>) => Promise<{
    session: {
      prompt: (text: string) => Promise<void>;
      getLastAssistantText: () => string | undefined;
      getSessionStats: () => {
        tokens?: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number };
      };
      dispose: () => void;
    };
  }>;
  SessionManager: {
    inMemory: (cwd?: string) => unknown;
  };
};

async function loadPiSdk(): Promise<PiSdkModule> {
  try {
    return (await import("@earendil-works/pi-coding-agent")) as unknown as PiSdkModule;
  } catch {
    return (await import("@mariozechner/pi-coding-agent" as string)) as unknown as PiSdkModule;
  }
}

let subtaskSeq = 0;

export function registerSubtaskTool(
  pi: ExtensionAPI,
  deps: {
    getEngine: () => DecisionEngine;
    policy: PolicyEngine;
    estimator: SwitchCostEstimator;
    logger: TraceLogger;
    getFeatures: () => SessionFeatures;
    getRoutingMode: () => "adaptive" | "pinned_override" | "baseline_pinned";
    getTierForModel: (modelId: string) => Tier;
    getModelForTier: (tier: Tier) => string;
  }
): void {
  pi.registerTool({
    name: "delegate_subtask",
    label: "Delegate Sub-task",
    description:
      "Delegate a focused, self-contained sub-task (locate files, trace an error, summarize a module, run a targeted test) to a fresh cold-context session with a written spec.",
    parameters: Type.Object({
      objective: Type.String({ description: "Exact question or task for the sub-agent." }),
      targetPaths: Type.Array(Type.String(), {
        description: "Relevant file or directory paths to inspect.",
      }),
      expectedOutput: Type.String({ description: "Concise output format required back." }),
    }),
    async execute(_toolCallId, params, signal, _onUpdate, ctx: ExtensionContext) {
      const parentFeatures = deps.getFeatures();
      const mode = deps.getRoutingMode();
      const spec = [
        `Objective: ${params.objective}`,
        `Target Paths: ${params.targetPaths.join(", ") || "repo root"}`,
        `Expected Output: ${params.expectedOutput}`,
        "Constraints: Be concise. Only report verified file paths, line numbers, symbols, and command outputs.",
      ].join("\n");

      const subtaskFeatures: SessionFeatures = {
        ...parentFeatures,
        estimatedPrefixTokens: Math.ceil(spec.length / 4),
        isCacheWarm: false,
        wasCompactedSinceLastCall: false,
        touchedPaths: params.targetPaths,
        isSubtask: true,
      };

      const engine = deps.getEngine();
      const advice = await engine.advise(spec, subtaskFeatures);

      let decision = deps.policy.evaluate(advice, subtaskFeatures);
      if (mode === "baseline_pinned") {
        decision = {
          tier: parentFeatures.currentTier,
          modelId: parentFeatures.currentModelId,
          effort: parentFeatures.currentEffort,
          ruleFired: "BASELINE_PINNED",
          floorMatched: false,
          floorApplied: false,
          forcedBySignal: false,
          reason: "Benchmark A/B baseline pinned",
        };
      } else if (mode === "pinned_override") {
        const pinnedTierBelowFloor =
          Boolean(decision.floorMinTier) &&
          TIER_RANK[parentFeatures.currentTier] < TIER_RANK[decision.floorMinTier!];
        const pinnedEffortBelowFloor =
          Boolean(decision.floorMinEffort) &&
          EFFORT_RANK[parentFeatures.currentEffort] < EFFORT_RANK[decision.floorMinEffort!];

        if (decision.floorMatched && (pinnedTierBelowFloor || pinnedEffortBelowFloor)) {
          const upgradedTier = pinnedTierBelowFloor ? decision.floorMinTier! : parentFeatures.currentTier;
          const upgradedEffort = pinnedEffortBelowFloor ? decision.floorMinEffort! : parentFeatures.currentEffort;
          decision = {
            tier: upgradedTier,
            modelId: pinnedTierBelowFloor ? deps.getModelForTier(upgradedTier) : parentFeatures.currentModelId,
            effort: upgradedEffort,
            ruleFired: "ROUTING_OFF_FLOOR_UPGRADE",
            floorMatched: true,
            floorApplied: true,
            floorMinTier: decision.floorMinTier,
            floorMinEffort: decision.floorMinEffort,
            forcedBySignal: false,
            reason: `Pinned model upgraded only where below floor (${upgradedTier}/${upgradedEffort})`,
          };
        } else {
          decision = {
            tier: parentFeatures.currentTier,
            modelId: parentFeatures.currentModelId,
            effort: parentFeatures.currentEffort,
            ruleFired: decision.floorMatched ? "ROUTING_OFF_PINNED_MEETS_FLOOR" : "ROUTING_OFF_PINNED",
            floorMatched: decision.floorMatched,
            floorApplied: false,
            forcedBySignal: false,
            reason: "Routing toggled off; pinned model already meets policy",
          };
        }
      }

      const estimate = deps.estimator.evaluate(subtaskFeatures, decision);
      const [provider, ...rest] = decision.modelId.split("/");
      const foundModel = ctx.modelRegistry.find(provider, rest.join("/"));
      const actualModelObj = foundModel ?? ctx.model;

      if (!actualModelObj) {
        throw new Error(
          `Sub-task failed: target model '${decision.modelId}' not found in registry and ctx.model is unavailable.`
        );
      }

      const actualModelId = foundModel
        ? decision.modelId
        : `${actualModelObj.provider}/${actualModelObj.id}`;
      const actualTier = foundModel ? decision.tier : deps.getTierForModel(actualModelId);
      const actualRule = foundModel ? decision.ruleFired : `MODEL_UNAVAILABLE_FALLBACK:${decision.ruleFired}`;

      const t0 = Date.now();
      const decisionId = deps.logger.recordPending({
        decisionId: `subtask-${parentFeatures.turnIndex}-${++subtaskSeq}`,
        timestamp: new Date().toISOString(),
        sessionId: parentFeatures.sessionId,
        taskId: process.env.SWE_TASK_ID || "local",
        turnIndex: parentFeatures.turnIndex,
        level: "subtask",
        routingMode: mode,
        pluginLoadedMarker: "copperline-routed-harness@1.0.0",
        engineName: engine.name,
        engineInputs: subtaskFeatures,
        engineOutput: advice,
        policyVersion: "1.0.0",
        policyRuleFired: actualRule,
        chosenModelId: actualModelId,
        chosenTier: actualTier,
        chosenEffort: decision.effort,
        switchedModel: actualModelId !== parentFeatures.currentModelId,
        previousModelId: parentFeatures.currentModelId,
        cacheCompactionReset: false,
        thinkingBlocksDroppedRisk: false,
        estimates: estimate,
      });

      const { createAgentSession, SessionManager } = await loadPiSdk();
      const { session } = await createAgentSession({
        cwd: ctx.cwd,
        model: actualModelObj,
        thinkingLevel: decision.effort,
        sessionManager: SessionManager.inMemory(ctx.cwd),
      });

      let finalOutput = "";
      try {
        if (signal?.aborted) throw new Error("Sub-task aborted");
        await session.prompt(spec);
        finalOutput = session.getLastAssistantText() || "(no text output produced)";
      } finally {
        const stats = session.getSessionStats();
        const latencyMs = Date.now() - t0;
        deps.logger.attachUsage(
          decisionId,
          deps.estimator.computeActualUsage(actualModelId, {
            inputTokens: stats?.tokens?.input ?? 0,
            cacheReadTokens: stats?.tokens?.cacheRead ?? 0,
            cacheWriteTokens: stats?.tokens?.cacheWrite ?? 0,
            outputTokens: stats?.tokens?.output ?? 0,
            latencyMs,
          })
        );
        session.dispose();
      }

      return {
        content: [{ type: "text", text: `[Sub-task ran on ${actualModelId} (${decision.effort})]\n${finalOutput}` }],
        details: { model: actualModelId, rule: actualRule },
      };
    },
  });
}