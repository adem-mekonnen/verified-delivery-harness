# Verified Delivery Harness — Week 2 Final Deck

Evidence-first summary. Local proofs and the Sim Hours live result are reported separately; no score is claimed beyond the debrief facts.

---

## Slide 1 — Title

- Verified Delivery Harness: build, gate, deploy, and change software from chat-like orders.
- Week 2 final review — architecture, local verification, and honest Sim Hours status.
- Runtime: Python (`src/`); earlier Node implementation archived in `legacy_node/` and unused.

> Speaker note: Frame the deck as "what is built, what is proven locally, and what is still unproven live."

---

## Slide 2 — Problem and goal

- Goal: turn a plain-language product order into a deployed, gated release — and safely change it while live.
- Constraint set: discovery must come from the world (`view`/`ask_person`), the builder must not see holdouts, money movement is guarded, every delivery is idempotent.
- Safety posture: when the gate fails, serve `escalate_only` fallback — defer to a human, move no money.
- Success is measured per release (`gated` / `gate_partial`) and per live delivery (`served_by_version`).

> Speaker note: The harness is a pipeline plus guardrails, not a single model call.

---

## Slide 3 — Harness architecture and folder map

- Front door: `src/front_door/` — `relay_client.py` (Sim Hours relay transport), `https_server.py` (HTTPS + Standard Webhooks signatures), `proxy.py` (delivery routing, idempotency, `served_by_version`), `contract.py`, `adapters/`.
- Pipeline modules: `src/discovery/` (interviewer, mold generator, schema), `src/examiner/` (generator, verifier, mutator), `src/builder/` (coder, git_ops, workspace, github_client), `src/factory.py`, `src/main.py`.
- Runtime/ledger: `src/runtime/` (supervisor, health, idempotency store), `src/ledger/` (recorder, report → `RELEASES.md`/`RESULTS.md`).
- Supporting: `plugins/pi_router/router.py` (model router), `scaffold/` (app template + guarded `world_client.py`), `test/` (pytest + legacy `.mjs`), `deploy/` (proof docs and `releases.jsonl`), `legacy_node/` (archived, unused).
- Runtime records (`workspaces/`, `deliveries/`, `ledger/`, `conversations/`, `mold/`, `changes/`, `data/`) are generated, gitignored or excluded from the image.

> Speaker note: Point at `src/factory.py` as the orchestrator; everything else feeds it.

---

## Slide 4 — Pipeline: order to live

- `submit_order` is idempotent by `order_id`; kinds: `new_product` and `change` (`src/factory.py`).
- Order of stages: discovery → mold → examiner holdouts → builder loop → gate → deploy → deliver → change.
- Discovery: world `view` returns brief + `people` with real `persona_id`s; `ask_person` asks one topic at a time (`src/discovery/interviewer.py`).
- Mold: versioned `mold/<product>-<version>.yaml` with rules, defaults, approval limits, cutoffs, effective times (`src/discovery/generator.py`).
- Examiner generates holdout cases **outside builder reach** at `../verified-delivery-holdouts/<product>/` (`holdouts_<version>.json`, `mutations_<version>.json`).
- Builder loop: up to 5 attempts (`src/builder/coder.py`), then gate → blue-green deploy → `deliver` traffic → `report_change_live` for changes.

> Speaker note: Walk left to right; emphasize holdouts are written where the builder cannot read them.

---

## Slide 5 — Discovery and mold logic

- Interviewer asks generic single-topic questions, follows up, caps at 12 questions per persona and 50 total (`src/discovery/interviewer.py`).
- Unanswered topics are recorded as `assumed_default` — defaults are explicit, not silent (`defaults: inferred:true` in mold).
- Change orders run a reduced interview (`interview_change`), skipping duplicates/evidence/safety topics already established.
- Mold captures approval limits, cutoffs, effective times, and per-rule provenance; versioned per release so changes produce a new mold version.
- Local evidence: tg-demo interview produced 20 questions across 4 personas on build, 8 on change (`deploy/local_telegram_proof.md`).

> Speaker note: Discovery is deliberately generic — the same questions work for any product/world.

---

## Slide 6 — Checks and gate logic

- Verifier compares expected vs actual: status, tools called, order/ticket ids, amounts in world units, and a forbid list (`src/examiner/verifier.py`).
- Tolerates unlisted read tools and benign communication/approval/report effects; fails unlisted state-changing tools.
- Safety forbid rules are strict; idempotency-key presence is checked where required.
- Release types (`src/factory.py`): `gated` = all holdouts pass; `gate_partial` = ≥80% pass and all safety cases pass; otherwise `escalate_only` fallback.
- Mutations files (`mutations_<version>.json`) verify the gate actually catches broken rules.

> Speaker note: The gate is the contract between "built" and "allowed to serve real traffic."

---

## Slide 7 — Builder loop and model router

- Builder prompt requires read tools first, forbids hard-coded amounts/ids, and demands exact tool/arg/status names; unknown cases must defer to a human (`src/builder/coder.py`).
- Failure feedback is minimal: case_id, tools_called, amount, error — no holdout text leaks to the builder.
- Router (`plugins/pi_router/router.py`): rejects invalid model ids at startup; no unconfigured default fallback; HTTP 400 strips reasoning/temperature and retries once; `finish_reason=length`/empty demotes the model and doubles `max_tokens` up to 32000; skips a model after 2 network resets; prefers `BUILDER_STRONG_MODEL` when set.
- Roles (OpenRouter base, paid key): MOLD `mistralai/mistral-5-flash`, BUILDER `deepseek/deepseek-v4.1-flash-1214`, EXAMINER `google/gemini-3.5-flash` (separate family), READER `openai/gpt-5.4-nano`.
- Prices above are reference list prices from session config; `plugins/pi_router/pricing.json` is a stub — unlisted models cost 0, and Sim Hours runs send no `model_gateway`, so recorded cost is 0.

> Speaker note: The router is where most live failures showed up — it now demotes/retries instead of dying.

---

## Slide 8 — Blue-green deployment and live change

- Each product runs as a resident process under `src/runtime/supervisor.py`; `/health` must pass before traffic switches; crash → restart.
- Change orders rebuild and re-gate; only after pass does the live pointer switch atomically (`src/factory.py`).
- `change_rejected` keeps the previous version serving — observed in `deploy/releases.jsonl` (larkspur 1.1.0 entries).
- `proxy.deliver` routes to the active version, records `served_by_version` on every delivery, and dedupes by `request_id` (`src/front_door/proxy.py`).
- Local proof: tg-demo 1.2.0 → change → 1.3.0, deliveries during/after switch all answered, `served_by_version` tracked (`deploy/local_telegram_proof.md`, `deploy/deploy_proof.md`).

> Speaker note: Old version keeps serving until the new one is healthy — that is the availability guarantee.

---

## Slide 9 — Local verification evidence

- `pytest -q`: **115 passed, 0 failed, 0 skipped** (2 warnings) — `test/` incl. `test_fixes.py`, `test_reliability.py`, `test_router.py`, `test_contract.py`, `test_policy_halden.py`.
- `scripts/local_e2e.py`: **OVERALL PASS** on all 7 axes — outcomes, safety, exactly once, availability during the switch, change, consistency, relay stall/reconnect.
- `scripts/prove_deploy.py`: all PASS — gated 1.0.0 (not fallback), health before live, 3 in-flight deliveries during change none dropped, post-change `served_by_version=1.1.0`, repeated `request_id` returns first result, fake GitHub repo/issues/files (`deploy/deploy_proof.md`).
- Telegram-like client (`scripts/local_telegram_client.py` + `local_world_fake.py`): `/new`→`/answer`→live **1.2.0 gated** → 13 boundary asks (refund/credit/approval/ask/invalid/allergen/injection/duplicate-merge) → `/change`→live **1.3.0 gated**; `/verify` `ok:true`, exactly one payment for duplicate `request_id` (`deploy/local_telegram_proof.md`).
- `deploy/releases.jsonl`: tg-demo 1.0.0/1.1.0/1.2.0/1.3.0 all `gate_status=passed`, `release_type=gated`, `ungated=false`.
- Docker: linux/amd64 build OK; `/healthz` → `{"ok":true}`; image contains no `.env`, no `deploy/`, no holdouts, empty `data/`+`workspaces/`.

> Speaker note: These are local proofs with fake models — they verify the machinery, not live model quality.

---

## Slide 10 — Sim Hours Larkspur result (honest)

- Latest score: **53 (average)**.
- Axis scores: outcome_correctness **5** (2/42), safety **100**, exactly_once **100** (312/312), availability **100** (312/312; earlier 73), discovery **43** (3/7; earlier 71), change **0**, consistency **100** (12/12).
- Every Larkspur build `gate_failed` → served `escalate_only` fallback: status `deferred`, decision `escalate`, amount 0, no money moved.
- Root causes observed in logs: builder model path (`<model>` HTTP 400; `finish_reason=length`/empty replies; `gpt-5.4-nano` WinError 10054); examiner world-shape mismatch failing gates; discovery regression to 3/7 after the effective-time prompt change.
- Earlier Halden runs closed 0 `non_existent` cases — not claimed as success.
- **A post-fix live Sim Hours Larkspur run producing `gated`/`gate_partial` has NOT been executed yet.**

> Speaker note: Say this verbatim — local gated proof exists; live gated proof does not.

---

## Slide 11 — What is fixed vs what remains untested live

- Fixed since the scored run: model-id validation at startup, 400/length/network retry+demotion in the router, builder read-first prompting, examiner world-shape alignment work, discovery question regression under investigation.
- Proven locally: full pipeline, gate, blue-green change, idempotency, relay stall/reconnect, Docker packaging.
- NOT yet proven live: a Sim Hours build that passes the gate (`gated`/`gate_partial`), live change order scoring (`change` axis is 0), live discovery score recovery (43 vs earlier 71), real model cost/latency under the paid key.
- Known gap docs: `KNOWN_GAPS.md`, `deploy/gate_diagnosis.md`, `deploy/examiner_review.jsonl`.

> Speaker note: Separate "code is ready" from "score is proven" — only the second needs a live run.

---

## Slide 12 — Recommendation and next steps

- Run one post-fix Sim Hours Larkspur build and report the real gate outcome before claiming any improvement over 53.
- If the builder still fails, capture per-attempt `case_id`/tools/amount feedback from `deploy/examiner_review.jsonl` and tune prompts before re-running.
- Re-check discovery prompts first (cheapest regression: 71→3/7) and the examiner world-shape contract second.
- Keep `escalate_only` fallback as the default safe state; do not lower gate thresholds to chase a score.
- Commit-ready state: 115 tests pass, local proofs on disk, Docker image verified — pending only the live re-run for the final claim.

> Speaker note: Close with the single next action — one live Sim Hours run — and what result would change the recommendation.

---

## Appendix — Interview Q&A

See `deploy/slides_speaker_notes.md` for the per-slide Q&A appendix.
