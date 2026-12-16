import type { DecisionEngine, EngineAdvice, Effort, SessionFeatures, Tier } from "../types.js";

export class LlmDecisionEngine implements DecisionEngine {
  public readonly name = "llm-jev-advisor-v1";

  public async advise(promptOrSpec: string, f: SessionFeatures): Promise<EngineAdvice> {
    const endpoint = process.env.PI_ROUTER_LLM_URL || "https://api.openai.com/v1/chat/completions";
    const apiKey = process.env.PI_ROUTER_LLM_KEY || process.env.OPENAI_API_KEY;
    const advisorModel = process.env.PI_ROUTER_LLM_MODEL || "gpt-4o-mini";

    if (!apiKey) {
      return {
        suggestedTier: f.consecutiveFailures >= 2 ? "frontier" : "standard",
        suggestedEffort: "medium",
        confidence: 0.5,
        reason: "No advisor API key configured; safe standard fallback",
      };
    }

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 3000);

    try {
      const systemPrompt =
        'You are a model router advisor. Return strictly JSON: {"suggestedTier":"economy"|"standard"|"frontier","suggestedEffort":"low"|"medium"|"high","confidence":0.0-1.0,"reason":"short"}.';
      const userSummary = JSON.stringify({
        excerpt: promptOrSpec.slice(0, 600),
        turnIndex: f.turnIndex,
        prefixTokens: f.estimatedPrefixTokens,
        consecutiveFailures: f.consecutiveFailures,
        sameRegionEditCount: f.sameRegionEditCount,
        isSubtask: f.isSubtask,
      });

      const res = await fetch(endpoint, {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${apiKey}`,
        },
        body: JSON.stringify({
          model: advisorModel,
          temperature: 0,
          max_tokens: 120,
          messages: [
            { role: "system", content: systemPrompt },
            { role: "user", content: userSummary },
          ],
        }),
      });

      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = (await res.json()) as {
        choices?: Array<{ message?: { content?: string } }>;
      };
      const text = data.choices?.[0]?.message?.content ?? "";
      const parsed = JSON.parse(text.replace(/```json|```/g, "").trim()) as Partial<EngineAdvice>;

      const validTiers: Tier[] = ["economy", "standard", "frontier"];
      const validEfforts: Effort[] = ["low", "medium", "high"];
      const suggestedTier = validTiers.includes(parsed.suggestedTier as Tier)
        ? (parsed.suggestedTier as Tier)
        : "standard";
      const suggestedEffort = validEfforts.includes(parsed.suggestedEffort as Effort)
        ? (parsed.suggestedEffort as Effort)
        : "medium";

      return {
        suggestedTier,
        suggestedEffort,
        confidence: typeof parsed.confidence === "number" ? parsed.confidence : 0.7,
        reason: parsed.reason || "Advisor classification",
      };
    } catch (err) {
      return {
        suggestedTier: "standard",
        suggestedEffort: "medium",
        confidence: 0.4,
        reason: `LLM advisor fallback (${(err as Error).message})`,
      };
    } finally {
      clearTimeout(timer);
    }
  }
}