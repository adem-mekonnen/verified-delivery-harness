import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { registerRouteCommand } from "./commands.js";
import { loadPolicy, loadPricing } from "./config-loader.js";
import { SwitchCostEstimator } from "./cost-estimator.js";
import { LlmDecisionEngine } from "./engines/llm-engine.js";
import { RulesEngine } from "./engines/rules-engine.js";
import { PolicyEngine } from "./policy.js";
import { registerSubtaskTool } from "./subtask-tool.js";
import { TraceLogger } from "./trace-logger.js";
import { EFFORT_RANK, TIER_RANK, type DecisionEngine, type Effort, type SessionFeatures, type Tier } from "./types.js";

type UsageShape = { input?: number; output?: number; cacheRead?: number; cacheWrite?: number };
type PendingRequest = { startedAt: number; modelId: string };

const TEST_CMD_REGEX =
  /\b(pytest|py\.test|python\s+-m\s+(unittest|pytest)|npm\s+test|pnpm\s+test|yarn\s+test|vitest|jest|mocha|cargo\s+test|go\s+test|rspec|mvn\s+test|gradle\s+test|tox|nox|make\s+test)\b/i;

function computeRegionKey(filePath: string, args: Record<string, unknown>): string {
  const startLine =
    typeof args.startLine === "number"
      ? args.startLine
      : typeof args.line === "number"
        ? args.line
        : null;
  if (startLine !== null) return `${filePath}#L${Math.floor(startLine / 30) * 30}`;
  const snippet = String(args.oldText ?? args.old_string ?? args.target ?? "").trim().slice(0, 60);
  if (snippet) return `${filePath}#${snippet.replace(/\s+/g, " ")}`;
  return `${filePath}#whole`;
}

export default function (pi: ExtensionAPI): void {
  const policyConfig = loadPolicy();
  const pricing = loadPricing();
  const policyEngine = new PolicyEngine(policyConfig);
  const estimator = new SwitchCostEstimator(pricing, policyConfig);

  const rulesEngine = new RulesEngine();
  const llmEngine = new LlmDecisionEngine();
  const getEngine = (): DecisionEngine =>
    process.env.PI_ROUTER_ENGINE === "llm" ? llmEngine : rulesEngine;

  let routingMode: "adaptive" | "pinned_override" | "baseline_pinned" =
    process.env.PI_ROUTER_BASELINE === "pinned" || process.env.PI_ROUTER_ENABLED === "false"
      ? "baseline_pinned"
      : "adaptive";

  const sessionId = process.env.SWE_TASK_ID || `pi-${Date.now()}`;
  const logger = new TraceLogger(sessionId);

  let state: SessionFeatures = {
    sessionId,
    turnIndex: 0,
    estimatedPrefixTokens: 0,
    timeSinceLastCallMs: 0,
    isCacheWarm: false,
    wasCompactedSinceLastCall: false,
    consecutiveFailures: 0,
    sameRegionEditCount: 0,
    turnsWithoutProgress: 0,
    lastTestPassed: false,
    touchedPaths: [],
    promptMentionsSensitivePaths: [],
    currentModelId: policyConfig.tiers.frontier.model,
    currentTier: "frontier",
    currentEffort: policyConfig.tiers.frontier.default_effort,
    spentUsd: 0,
    lastCallLatencyMs: 0,
    isSubtask: false,
  };

  let regionEditCounts: Record<string, number> = {};
  const pendingToolArgs = new Map<string, { toolName: string; args: Record<string, unknown> }>();
  const requestStartQueue: PendingRequest[] = [];
  let lastCallTimestamp = 0;
  let lastRequestStart = 0;
  let prevPrefixTokens = 0;
  let initialPrompt = "";
  let turnSeq = 0;
  let activeTurnDecisionId: string | null = null;
  let callsRecordedThisTurn = 0;
  let progressObservedThisTurn = false;
  let hasFailedTestRecently = false;
  let receiptPrinted = false;

  const getTierForModel = (modelId: string): Tier => pricing[modelId]?.tier ?? "frontier";
  const getModelForTier = (tier: Tier): string => policyConfig.tiers[tier].model;

  const syncStateFromContext = (ctx: ExtensionContext): void => {
    if (ctx.model) {
      const actualId = `${ctx.model.provider}/${ctx.model.id}`;
      state.currentModelId = actualId;
      state.currentTier = getTierForModel(actualId);
    }
    const thinking = pi.getThinkingLevel?.() as Effort | undefined;
    if (thinking) {
      state.currentEffort = thinking;
    }
  };

  const recordUsage = (rawUsage?: UsageShape): void => {
    if (!rawUsage || !activeTurnDecisionId) return;
    callsRecordedThisTurn += 1;
    const pending = requestStartQueue.shift();
    const reqStart = pending?.startedAt ?? lastRequestStart;
    const modelForThisCall = pending?.modelId ?? state.currentModelId;
    const latencyMs = reqStart > 0 ? Date.now() - reqStart : 0;
    lastCallTimestamp = Date.now();
    state.lastCallLatencyMs = latencyMs;

    const usage = estimator.computeActualUsage(modelForThisCall, {
      inputTokens: rawUsage.input ?? 0,
      cacheReadTokens: rawUsage.cacheRead ?? 0,
      cacheWriteTokens: rawUsage.cacheWrite ?? 0,
      outputTokens: rawUsage.output ?? 0,
      latencyMs,
    });
    state.spentUsd += usage.costUsd;
    logger.attachUsage(activeTurnDecisionId, usage);
  };

  const emitReceipt = (ctx?: ExtensionContext): void => {
    if (receiptPrinted || logger.getAll().length === 0) return;
    receiptPrinted = true;
    logger.finalizeTaskOutcome("unknown");
    const frontierId = policyConfig.tiers.frontier.model;
    const receipt = logger.buildReceipt(frontierId, pricing[frontierId]);
    console.log("\n" + receipt);
    ctx?.ui?.notify?.(receipt, "info");
  };

  pi.on("before_agent_start", async (event, ctx) => {
    initialPrompt =
      "prompt" in event && typeof event.prompt === "string"
        ? event.prompt
        : "content" in event && typeof (event as { content?: unknown }).content === "string"
          ? String((event as { content?: unknown }).content)
          : "";

    const sensitiveMatches: string[] = [];
    for (const floor of policyConfig.path_floors) {
      if (new RegExp(floor.pattern, "i").test(initialPrompt)) {
        sensitiveMatches.push(initialPrompt);
      }
    }
    state.promptMentionsSensitivePaths = sensitiveMatches;
    syncStateFromContext(ctx);
  });

  pi.on("turn_start", async (event, ctx: ExtensionContext) => {
    syncStateFromContext(ctx);
    requestStartQueue.length = 0;
    callsRecordedThisTurn = 0;
    progressObservedThisTurn = false;
    receiptPrinted = false;
    state.turnIndex = event.turnIndex ?? state.turnIndex;

    const now = Date.now();
    state.timeSinceLastCallMs = lastCallTimestamp > 0 ? now - lastCallTimestamp : 0;
    const currentPricing = pricing[state.currentModelId];
    state.isCacheWarm =
      !state.wasCompactedSinceLastCall &&
      lastCallTimestamp > 0 &&
      state.timeSinceLastCallMs < (currentPricing?.cacheTtlMs ?? 300_000);

    const engine = getEngine();
    const advice = await engine.advise(initialPrompt, { ...state });

    let candidate = policyEngine.evaluate(advice, state);
    if (routingMode === "baseline_pinned") {
      candidate = {
        tier: state.currentTier,
        modelId: state.currentModelId,
        effort: state.currentEffort,
        ruleFired: "BASELINE_PINNED",
        floorMatched: false,
        floorApplied: false,
        forcedBySignal: false,
        reason: "Benchmark baseline pinned (no routing)",
      };
    } else if (routingMode === "pinned_override") {
      const pinnedTierBelowFloor =
        Boolean(candidate.floorMinTier) &&
        TIER_RANK[state.currentTier] < TIER_RANK[candidate.floorMinTier!];
      const pinnedEffortBelowFloor =
        Boolean(candidate.floorMinEffort) &&
        EFFORT_RANK[state.currentEffort] < EFFORT_RANK[candidate.floorMinEffort!];

      if (candidate.floorMatched && (pinnedTierBelowFloor || pinnedEffortBelowFloor)) {
        const upgradedTier = pinnedTierBelowFloor ? candidate.floorMinTier! : state.currentTier;
        const upgradedEffort = pinnedEffortBelowFloor ? candidate.floorMinEffort! : state.currentEffort;
        candidate = {
          tier: upgradedTier,
          modelId: pinnedTierBelowFloor ? getModelForTier(upgradedTier) : state.currentModelId,
          effort: upgradedEffort,
          ruleFired: "ROUTING_OFF_FLOOR_UPGRADE",
          floorMatched: true,
          floorApplied: true,
          floorMinTier: candidate.floorMinTier,
          floorMinEffort: candidate.floorMinEffort,
          forcedBySignal: false,
          reason: `Pinned model upgraded to meet floor (${upgradedTier}/${upgradedEffort})`,
        };
      } else {
        candidate = {
          tier: state.currentTier,
          modelId: state.currentModelId,
          effort: state.currentEffort,
          ruleFired: candidate.floorMatched ? "ROUTING_OFF_PINNED_MEETS_FLOOR" : "ROUTING_OFF_PINNED",
          floorMatched: candidate.floorMatched,
          floorApplied: false,
          forcedBySignal: false,
          reason: "Routing toggled off; pinned model already meets policy",
        };
      }
    }

    const estimate = estimator.evaluate(state, candidate);
    const previousModelId = state.currentModelId;
    let finalModelId = state.currentModelId;
    let finalTier: Tier = state.currentTier;
    let finalEffort: Effort = candidate.effort;
    let finalRule = candidate.ruleFired;
    let switchedModel = false;

    const allowSwitch = routingMode !== "baseline_pinned";
    if (allowSwitch && candidate.modelId !== state.currentModelId) {
      if (estimate.shouldSwitch) {
        const [provider, ...rest] = candidate.modelId.split("/");
        const modelObj = ctx.modelRegistry.find(provider, rest.join("/"));
        if (modelObj) {
          await pi.setModel(modelObj);
          finalModelId = `${modelObj.provider}/${modelObj.id}`;
          finalTier = candidate.tier;
          switchedModel = true;
        } else {
          finalRule = `MODEL_UNAVAILABLE_FALLBACK:${candidate.ruleFired}`;
        }
      } else {
        finalRule = estimate.cacheGateReason;
        if (currentPricing?.preservesCacheOnEffortChange) {
          pi.setThinkingLevel(candidate.effort);
        } else {
          finalEffort = state.currentEffort;
        }
      }
    } else if (allowSwitch && candidate.effort !== state.currentEffort) {
      if (estimate.shouldSwitch || currentPricing?.preservesCacheOnEffortChange) {
        pi.setThinkingLevel(candidate.effort);
      } else {
        finalRule = estimate.cacheGateReason;
        finalEffort = state.currentEffort;
      }
    }

    if (allowSwitch && finalEffort !== state.currentEffort) {
      pi.setThinkingLevel(finalEffort);
    }

    activeTurnDecisionId = logger.recordPending({
      decisionId: `turn-${state.turnIndex}-${++turnSeq}`,
      timestamp: new Date().toISOString(),
      sessionId,
      taskId: process.env.SWE_TASK_ID || "local",
      turnIndex: state.turnIndex,
      level: "turn",
      routingMode,
      pluginLoadedMarker: "copperline-routed-harness@1.0.0",
      engineName: engine.name,
      engineInputs: { ...state },
      engineOutput: advice,
      policyVersion: policyConfig.version,
      policyRuleFired: finalRule,
      chosenModelId: finalModelId,
      chosenTier: finalTier,
      chosenEffort: finalEffort,
      switchedModel,
      previousModelId,
      cacheCompactionReset: state.wasCompactedSinceLastCall,
      thinkingBlocksDroppedRisk: switchedModel,
      estimates: estimate,
    });

    state.currentModelId = finalModelId;
    state.currentTier = finalTier;
    state.currentEffort = finalEffort;
    state.wasCompactedSinceLastCall = false;
  });

  pi.on("before_provider_request", (event) => {
    const now = Date.now();
    lastRequestStart = now;
    requestStartQueue.push({ startedAt: now, modelId: state.currentModelId });
    const serializedBytes = JSON.stringify(event.payload ?? {}).length;
    const estTokens = Math.ceil(serializedBytes / 4);
    if (prevPrefixTokens > 8000 && estTokens < prevPrefixTokens * 0.65) {
      state.wasCompactedSinceLastCall = true;
      state.isCacheWarm = false;
    }
    prevPrefixTokens = estTokens;
    state.estimatedPrefixTokens = estTokens;
    return undefined;
  });

  pi.on("tool_execution_start", (event) => {
    const ev = event as { toolCallId?: string; toolName?: string; args?: Record<string, unknown> };
    if (ev.toolCallId) {
      pendingToolArgs.set(ev.toolCallId, {
        toolName: ev.toolName || "",
        args: ev.args || {},
      });
    }
  });

  pi.on("tool_execution_end", (event) => {
    const ev = event as { toolCallId?: string; toolName?: string; isError?: boolean; args?: Record<string, unknown> };
    const cached = ev.toolCallId ? pendingToolArgs.get(ev.toolCallId) : undefined;
    if (ev.toolCallId) pendingToolArgs.delete(ev.toolCallId);
    const args = cached?.args || ev.args || {};

    if (ev.toolName === "bash") {
      const cmd = String(args.command ?? args.cmd ?? "");
      const isTestCmd = TEST_CMD_REGEX.test(cmd);
      if (ev.isError) {
        state.consecutiveFailures += 1;
        state.lastTestPassed = false;
        if (isTestCmd) hasFailedTestRecently = true;
      } else if (isTestCmd) {
        state.consecutiveFailures = 0;
        state.lastTestPassed = true;
        hasFailedTestRecently = false;
        progressObservedThisTurn = true;
        regionEditCounts = {};
        state.sameRegionEditCount = 0;
      }
    } else if (ev.toolName === "edit" || ev.toolName === "write") {
      const filePath = String(args.path ?? args.file_path ?? "");
      if (filePath) {
        if (!state.touchedPaths.includes(filePath)) state.touchedPaths.push(filePath);
        const regionKey = computeRegionKey(filePath, args);
        regionEditCounts[regionKey] = (regionEditCounts[regionKey] || 0) + 1;
        state.sameRegionEditCount = Math.max(state.sameRegionEditCount, regionEditCounts[regionKey]);
        if (!ev.isError && hasFailedTestRecently && regionEditCounts[regionKey] === 1) {
          progressObservedThisTurn = true;
        }
      }
    }
  });

  pi.on("session_compact", () => {
    state.wasCompactedSinceLastCall = true;
    state.isCacheWarm = false;
  });

  pi.on("message_end", (event) => {
    const msg = event.message as { role?: string; usage?: UsageShape } | undefined;
    if (msg?.role === "assistant" && msg.usage) recordUsage(msg.usage);
  });

  pi.on("turn_end", (event) => {
    const msg = (event as { message?: { usage?: UsageShape } }).message;
    if (callsRecordedThisTurn === 0 && msg?.usage) recordUsage(msg.usage);
    state.turnsWithoutProgress = progressObservedThisTurn ? 0 : state.turnsWithoutProgress + 1;
  });

  (pi as unknown as { on: (ev: string, fn: (_e: unknown, ctx: ExtensionContext) => void) => void }).on(
    "agent_settled",
    (_event, ctx) => emitReceipt(ctx)
  );

  pi.on("session_shutdown", (_event, ctx) => emitReceipt(ctx));

  registerSubtaskTool(pi, {
    getEngine,
    policy: policyEngine,
    estimator,
    logger,
    getFeatures: () => ({ ...state }),
    getRoutingMode: () => routingMode,
    getTierForModel,
    getModelForTier,
  });

  registerRouteCommand(pi, {
    logger,
    policy: policyConfig,
    pricing,
    getRoutingMode: () => routingMode,
    setRoutingMode: (m) => {
      routingMode = m;
    },
    onModelPinned: (modelId) => {
      state.currentModelId = modelId;
      state.currentTier = getTierForModel(modelId);
    },
    getCurrentModelId: () => state.currentModelId,
  });
}