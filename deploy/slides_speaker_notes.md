# Speaker notes — Week 2 final deck

Per-slide delivery notes and the interview Q&A appendix. All numbers match `deploy/slides_final.md` and the session reports; nothing here claims a live Sim Hours improvement.

## Slide-by-slide notes

1. **Title** — "What is built, what is proven locally, and what is still unproven live."
2. **Problem** — Pipeline plus guardrails; safety fallback is `escalate_only`, never silent money movement.
3. **Architecture** — `src/factory.py` orchestrates; `src/front_door/` receives, `src/runtime/` supervises, `src/ledger/` records.
4. **Pipeline** — Holdouts are written to `../verified-delivery-holdouts/` outside builder reach before the builder runs.
5. **Discovery/mold** — Generic questions, per-persona cap 12 / total 50, unanswered topics become `assumed_default`.
6. **Gate** — Compares status, tools, ids, amounts, forbid list; release types gated / gate_partial / escalate_only.
7. **Builder/router** — Read-first, no hard-coded values; router demotes on 400/length/network rather than falling back to an unconfigured model.
8. **Blue-green** — Health check before the atomic live-pointer switch; `served_by_version` on every delivery; `change_rejected` keeps the old version.
9. **Local evidence** — 115 tests, local_e2e OVERALL PASS, prove_deploy all PASS, Telegram client 1.2.0→1.3.0 gated, Docker `/healthz` ok. Cite `deploy/local_telegram_proof.md`, `deploy/deploy_proof.md`, `deploy/releases.jsonl`.
10. **Sim Hours** — Score 53; safety/exactly-once/availability/consistency 100; outcome 5, discovery 43, change 0; all builds gate_failed → escalate_only; post-fix live gated run NOT executed.
11. **Fixed vs untested** — Code paths hardened; live gated build, live change score, and discovery recovery remain unproven.
12. **Next steps** — One post-fix Sim Hours Larkspur run is the single gating action; do not lower thresholds to chase score.

## Interview Q&A appendix

**Q1 (Slide 2): Why not just call an LLM to build the product?**
A: The order flows through discovery, a versioned mold, hidden holdouts, a gated builder loop, and supervised deployment — the model is one stage, not the system.

**Q2 (Slide 3): Is the Node code still used?**
A: No — `legacy_node/` is archived; the active runtime is Python under `src/` with `src/main.py` as entrypoint.

**Q3 (Slide 4): How does the builder avoid overfitting to the tests?**
A: Holdout cases and mutations are generated into `../verified-delivery-holdouts/<product>/`, a sibling directory the builder workspace cannot read.

**Q4 (Slide 5): What happens when the client doesn't answer a discovery question?**
A: The topic is recorded as `assumed_default` in the mold with `inferred:true`, so every default is explicit and auditable.

**Q5 (Slide 6): What exactly does the gate compare?**
A: Status, tools called, order/ticket ids, amounts in world units, and a forbid list — tolerating benign reads/communication but failing unlisted state-changing tools.

**Q6 (Slide 6): When is a release allowed to serve?**
A: `gated` when all holdouts pass; `gate_partial` at ≥80% with all safety cases passing; otherwise `escalate_only` fallback that moves no money.

**Q7 (Slide 7): How does the router handle a flaky model?**
A: Invalid ids are rejected at startup; HTTP 400 retries once without reasoning params; `finish_reason=length`/empty demotes and doubles `max_tokens` to 32000; two network resets skip the model; there is no unconfigured default fallback.

**Q8 (Slide 8): What happens to traffic during a change?**
A: The old version keeps serving until the new version passes health and the gate; the live pointer switches atomically, and `change_rejected` leaves the old version live.

**Q9 (Slide 9): What does "exactly once" mean here concretely?**
A: `proxy.deliver` dedupes by `request_id` returning the first result, the world effect cache dedupes by `idempotency_key`, and the Telegram verify showed exactly one payment for a duplicated request.

**Q10 (Slide 10): Why is the Sim Hours score still 53?**
A: Every Larkspur build gate_failed — builder model errors (400/length/empty/WinError 10054), examiner world-shape mismatch, and a discovery regression — so all traffic got the escalate_only fallback; outcome 5, change 0.

**Q11 (Slide 10): Did you fix those root causes?**
A: The router/build path fixes are in and locally verified, but a post-fix live Sim Hours run has not been executed, so no live improvement is claimed.

**Q12 (Slide 11): What is the biggest remaining risk?**
A: Live model behavior under the paid key — local proofs use fake replies, so gate passage and discovery quality in Sim Hours are still unverified.

**Q13 (Slide 12): What single action would most change the outcome?**
A: One post-fix Sim Hours Larkspur run — it converts "locally proven" into a real gate result, whatever that result is.
