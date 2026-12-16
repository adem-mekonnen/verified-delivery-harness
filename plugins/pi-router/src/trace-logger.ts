import fs from "node:fs";
import path from "node:path";
import type { ActualUsage, DecisionTraceRecord, ModelPricing } from "./types.js";

export class TraceLogger {
  private readonly records: DecisionTraceRecord[] = [];
  private readonly recordById = new Map<string, DecisionTraceRecord>();
  private readonly tracePath: string;

  constructor(sessionId: string, traceDir?: string) {
    const dir = traceDir || process.env.PI_ROUTER_TRACE_DIR || path.resolve(process.cwd(), "traces");
    fs.mkdirSync(dir, { recursive: true });
    this.tracePath = path.join(dir, `${sessionId}.jsonl`);
  }

  public recordPending(record: DecisionTraceRecord): string {
    if (this.recordById.has(record.decisionId)) {
      throw new Error(`Duplicate decisionId: ${record.decisionId}`);
    }
    this.records.push(record);
    this.recordById.set(record.decisionId, record);
    this.flush();
    return record.decisionId;
  }

  public attachUsage(decisionId: string, usage: ActualUsage): void {
    if (!decisionId) throw new Error("attachUsage requires a non-empty decisionId");
    const target = this.recordById.get(decisionId);
    if (!target) throw new Error(`Unknown decisionId: ${decisionId}`);

    if (target.actualUsage) {
      target.actualUsage = {
        inputTokens: target.actualUsage.inputTokens + usage.inputTokens,
        cacheReadTokens: target.actualUsage.cacheReadTokens + usage.cacheReadTokens,
        cacheWriteTokens: target.actualUsage.cacheWriteTokens + usage.cacheWriteTokens,
        outputTokens: target.actualUsage.outputTokens + usage.outputTokens,
        cachedInputCostUsd: target.actualUsage.cachedInputCostUsd + usage.cachedInputCostUsd,
        uncachedInputCostUsd: target.actualUsage.uncachedInputCostUsd + usage.uncachedInputCostUsd,
        cacheWriteCostUsd: target.actualUsage.cacheWriteCostUsd + usage.cacheWriteCostUsd,
        outputCostUsd: target.actualUsage.outputCostUsd + usage.outputCostUsd,
        costUsd: target.actualUsage.costUsd + usage.costUsd,
        pricingStatus:
          target.actualUsage.pricingStatus === "UNPRICED" || usage.pricingStatus === "UNPRICED"
            ? "UNPRICED"
            : "priced",
        latencyMs: target.actualUsage.latencyMs + usage.latencyMs,
        callLatenciesMs: [...target.actualUsage.callLatenciesMs, ...usage.callLatenciesMs],
      };
    } else {
      target.actualUsage = { ...usage, callLatenciesMs: [...usage.callLatenciesMs] };
    }
    this.flush();
  }

  public finalizeTaskOutcome(outcome: "passed" | "failed" | "unknown"): void {
    if (this.records.length === 0) return;
    for (const r of this.records) r.taskOutcome = outcome;
    this.flush();
  }

  private flush(): void {
    const lines = this.records.map((r) => JSON.stringify(r));
    fs.writeFileSync(this.tracePath, lines.join("\n") + (lines.length ? "\n" : ""), "utf8");
  }

  public getRecent(n = 5): DecisionTraceRecord[] {
    return this.records.slice(-n);
  }

  public getAll(): DecisionTraceRecord[] {
    return this.records;
  }

  public getTracePath(): string {
    return this.tracePath;
  }

  public buildReceipt(frontierModelId: string, frontierPricing?: ModelPricing): string {
    const countsByModel: Record<string, number> = {};
    const unpricedModels = new Set<string>();
    let totalCost = 0;
    let cachedCost = 0;
    let uncachedCost = 0;
    let outputCost = 0;
    let totalInput = 0;
    let totalCacheRead = 0;
    let totalCacheWrite = 0;
    let totalOutput = 0;
    let switches = 0;

    for (const r of this.records) {
      countsByModel[r.chosenModelId] = (countsByModel[r.chosenModelId] || 0) + 1;
      if (r.switchedModel) switches++;
      if (r.actualUsage) {
        if (r.actualUsage.pricingStatus === "UNPRICED") unpricedModels.add(r.chosenModelId);
        totalCost += r.actualUsage.costUsd;
        cachedCost += r.actualUsage.cachedInputCostUsd;
        uncachedCost += r.actualUsage.uncachedInputCostUsd;
        outputCost += r.actualUsage.outputCostUsd;
        totalInput += r.actualUsage.inputTokens;
        totalCacheRead += r.actualUsage.cacheReadTokens;
        totalCacheWrite += r.actualUsage.cacheWriteTokens;
        totalOutput += r.actualUsage.outputTokens;
      }
    }

    const hitDenom = totalCacheRead + totalInput;
    const cacheHitRate = hitDenom > 0 ? (totalCacheRead / hitDenom) * 100 : 0;

    const estFrontierCost = frontierPricing
      ? (totalInput / 1_000_000) * frontierPricing.inputPer1M +
        (totalCacheRead / 1_000_000) * frontierPricing.cacheReadPer1M +
        (totalCacheWrite / 1_000_000) * frontierPricing.cacheWritePer1M +
        (totalOutput / 1_000_000) * frontierPricing.outputPer1M
      : 0;

    const mix = Object.entries(countsByModel)
      .map(([m, c]) => `${m}: ${c}`)
      .join(", ");

    const costLine =
      unpricedModels.size > 0
        ? `Actual routed cost: INCOMPLETE — unpriced calls for [${[...unpricedModels].join(", ")}]. Known priced-call subtotal: $${totalCost.toFixed(4)} (cached=$${cachedCost.toFixed(4)}, uncached_incl_write=$${uncachedCost.toFixed(4)}, output=$${outputCost.toFixed(4)})`
        : `Actual routed cost: $${totalCost.toFixed(4)} (cached=$${cachedCost.toFixed(4)}, uncached_incl_write=$${uncachedCost.toFixed(4)}, output=$${outputCost.toFixed(4)})`;

    return [
      "=== Copperline Router Task Receipt ===",
      `Decisions: ${this.records.length} | Switches: ${switches}`,
      `Model mix: ${mix || "none"}`,
      `Cache hit rate [read/(read+input)]: ${cacheHitRate.toFixed(1)}% (read=${totalCacheRead}, input=${totalInput}, write=${totalCacheWrite})`,
      costLine,
      `[ESTIMATE] Pinned Config-A (${frontierModelId}) cost at observed token volume: $${estFrontierCost.toFixed(4)}`,
      `Trace file: ${this.tracePath}`,
      "======================================",
    ].join("\n");
  }
}