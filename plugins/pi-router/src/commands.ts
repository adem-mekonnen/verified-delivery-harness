import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import type { TraceLogger } from "./trace-logger.js";
import type { ModelPricing, PolicyConfig } from "./types.js";

export function registerRouteCommand(
  pi: ExtensionAPI,
  deps: {
    logger: TraceLogger;
    policy: PolicyConfig;
    pricing: Record<string, ModelPricing>;
    getRoutingMode: () => "adaptive" | "pinned_override" | "baseline_pinned";
    setRoutingMode: (mode: "adaptive" | "pinned_override" | "baseline_pinned") => void;
    onModelPinned: (modelId: string) => void;
    getCurrentModelId: () => string;
  }
): void {
  pi.registerCommand("route", {
    description: "Explain latest routing decisions (/route), switch routing off (/route off [model]), or on (/route on).",
    handler: async (args: string, ctx: ExtensionContext) => {
      const trimmed = (args || "").trim();
      const offMatch = trimmed.match(/^off(?:\s+(.*))?$/i);

      if (offMatch) {
        const requested = offMatch[1]?.trim() || deps.policy.tiers.frontier.model;
        const [provider, ...rest] = requested.split("/");
        const found = ctx.modelRegistry.find(provider, rest.join("/"));
        if (!found) {
          ctx.ui.notify(
            `Model '${requested}' not found in registry. Routing mode unchanged (${deps.getRoutingMode()}).`,
            "error"
          );
          return;
        }
        await pi.setModel(found);
        deps.onModelPinned(`${found.provider}/${found.id}`);
        deps.setRoutingMode("pinned_override");
        ctx.ui.notify(
          `Adaptive routing OFF. Pinned to ${deps.getCurrentModelId()} (sensitive path floors remain active).`,
          "info"
        );
        return;
      }

      if (/^on$/i.test(trimmed)) {
        deps.setRoutingMode("adaptive");
        ctx.ui.notify("Adaptive routing ON.", "info");
        return;
      }

      const recent = deps.logger.getRecent(5);
      const frontierId = deps.policy.tiers.frontier.model;
      const lines = [
        `Mode: ${deps.getRoutingMode()} | Active model: ${deps.getCurrentModelId()}`,
        "Recent decisions:",
        ...recent.map(
          (r) =>
            `  [${r.decisionId} | ${r.level}] ${r.chosenModelId} (${r.chosenEffort}) ` +
            `rule=${r.policyRuleFired} | Stay=$${r.estimates.stayCostUsd.toFixed(4)} vs Switch=$${r.estimates.switchCostUsd.toFixed(4)}` +
            (r.actualUsage
              ? ` | Actual=${r.actualUsage.pricingStatus === "UNPRICED" ? "UNPRICED" : `$${r.actualUsage.costUsd.toFixed(4)}`}`
              : "")
        ),
        "",
        deps.logger.buildReceipt(frontierId, deps.pricing[frontierId]),
      ];
      ctx.ui.notify(lines.join("\n"), "info");
    },
  });
}