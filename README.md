# Verified Delivery Harness

A delivery harness that takes a client's request from a conversation to a running, checked app, then serves that app's live traffic and ships changes while it runs. Built for TRP2 Week 2 and tested against Sim Hours through the Factory contract v1.

```
request -> questions -> mold -> generated rules.py -> holdout checks (gate)
        -> release -> live traffic -> change order while live
```

The Python harness is the main one. The earlier Node.js harness, which handles only the Halden Trail refund desk, is kept unchanged in `legacy_node/`; see `NODE_README.md`.

## Status

| Area | State |
|---|---|
| Front door (describe, submit_order, order_status, deliver) over the Sim Hours relay | Working. Contract check scored 100. |
| Live traffic: repeat protection, per-request locking, version attribution | Working. Exactly-once and consistency scored 100 in graded runs. |
| Discovery interview and mold | Working. Found 3 to 5 of 7 hidden requirements in graded runs. |
| Generated app passing the gate on real client data | **Not yet shown.** See Known limits. |
| Change order while live (blue-green) | Tested offline only. Scored 0 on Sim Hours. |
| GitHub product repositories | Written and tested against a fake GitHub only. |

Best graded Sim Hours run (Larkspur Pantry): **55**. Figures and sources are in `RESULTS.md` and `CLAIMS.md`.

## How it works

1. **Front door** (`src/front_door/`): serves `describe`, `submit_order`, `order_status` and `deliver`. Transports: Sim Hours relay (separate session for replies, retries, reconnect), HTTPS with Standard Webhooks signing, local terminal, Telegram and Claude Desktop (MCP).
2. **Discovery** (`src/discovery/`): interviews the client's people through `ask_person` (up to 50 questions, single-topic, with follow-ups) and writes a mold. Defaults the harness invented are marked as defaults.
3. **Stage loop** (`src/factory.py`): mold, examine, implement, gate, release. Each stage is routed to a model and recorded in `ledger/`.
4. **Checks and gate** (`src/examiner/`): an examiner on a different model writes cases from the mold and from real data shapes sampled from the practice world. A second reviewer model screens them. Holdout cases are stored in `HOLDOUTS_DIR`, outside the product workspace. The builder sees only failed case ids, the tools called and the amounts, never the expected values.
5. **Release labels**: `gated` (all holdouts pass), `gate_partial` (at least 80% pass and no safety case failed), otherwise `escalate_only`, which hands every request to a person and moves no money. A fallback is never labelled gated.
6. **Deployment and traffic** (`src/front_door/proxy.py`, `scaffold/`): each version runs as its own process beside the live one, must pass a health check, then takes traffic. The same `request_id` returns the first result, and every delivery records the version that served it.
7. **Change orders**: built from the live version plus the change text, gated, started beside the old version and switched when healthy. A change that fails the gate keeps the old version serving and is recorded as `change_rejected`.
8. **Guiderails**: test mode only, a model-call budget, a kill switch, approval requests above the client's limit, and customer text treated as data, never as instructions.

## Repository layout

```
src/front_door/     contract, relay client, HTTPS server, proxy, chat adapters
src/discovery/      interviewer, mold schema, generator
src/builder/        coder, git operations, GitHub client
src/examiner/       case generator, verifier, mutator
src/runtime/        supervisor and health checks
src/ledger/         recorder and report generator
plugins/pi_router/  model routing, retries, fallbacks, demotion
scaffold/           fixed app host; only rules.py is generated
scripts/            local_e2e.py, prove_deploy.py, repro_build.py
conversations/      question and answer logs behind each mold
mold/ ledger/ deliveries/ deploy/   records written by the harness
legacy_node/        the earlier Halden Trail harness
```

## Setup (Windows PowerShell)

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env      # fill in your own keys; never commit .env
pytest -q
```

## Run

| Client | Command |
|---|---|
| Terminal | `python -m src.main --transport local` |
| Telegram | `python -m src.main --transport telegram` |
| Claude Desktop | started by Claude itself, see below |
| Sim Hours relay | `python -m src.main --transport relay` (keep it running; it long-polls the relay inbox) |
| Sim Hours HTTPS | `python -m src.main --transport https` (set `REGISTRATION_SECRET` and `PUBLIC_URL`; endpoint is `/mcp`) |

Claude Desktop (Settings > Developer > Edit Config), with your own paths, then restart Claude:

```json
{"mcpServers": {"harness": {
  "command": "C:\\path\\verified-delivery-harness\\.venv\\Scripts\\python.exe",
  "args": ["-m", "src.main", "--transport", "claude"],
  "env": {"PYTHONPATH": "C:\\path\\verified-delivery-harness"}}}}
```

**Kill switch:** create `data/KILL`.
**Reports:** `python -m src.ledger.report` rebuilds `RELEASES.md` and `RESULTS.md` from `ledger/`, `deploy/` and `deliveries/` only.

## Models and routing

One internal router, `plugins/pi_router/router.py` (`pi_router` in the ledger). Stages and roles are set in `config/policy.yaml`: discovery and mold use `MOLD`, examine uses `EXAMINER` (plus an independent `EXAMINER_REVIEW` pass on a different model), implement uses `BUILDER`, and free-text reading uses `READER`.

Configure per role with `<ROLE>_MODEL`, `<ROLE>_STRONG_MODEL`, `LLM_FALLBACK_MODELS`, `LLM_ATTEMPTS` and `LLM_MIN_INTERVAL`. Invalid model ids (placeholders, spaces) are rejected at start. A reply cut off by length moves to the next model with doubled `max_tokens`. An HTTP 400 retries once without reasoning and temperature. A `model_gateway` in `submit_order` and the `SIMHOURS_MODEL_*` variables are honoured when present.

Check your configured models before a run:

```powershell
python -m src.main --selftest-models
```

## Product repositories

Each product gets its own workspace in `workspaces/<product_id>/`. When `GITHUB_TOKEN` and `GITHUB_OWNER` are set, the harness creates a repository per product, one issue per stage, and names the issue and run in every commit. Use a **bot account or GitHub App**, not a personal account. Without a token it falls back to `SIMHOURS_GIT_REMOTE`, and the build continues either way.

## Tests and proof

```powershell
pytest -q                       # 103 tests, no model calls
python scripts/local_e2e.py     # local rehearsal, 7 axes, fake world and models
python scripts/prove_deploy.py  # writes deploy/deploy_proof.md
python scripts/repro_build.py   # replays mold, examine, implement and gate offline
```

`prove_deploy.py` uses a fake world, fake models and a fake GitHub. It shows the deployment path works: a non-fallback release, a health check before traffic, a change during in-flight deliveries with none dropped, version attribution and repeat protection. It does **not** show that the harness builds a correct app for a real client.

## Known limits

- In the graded Larkspur runs the generated apps did not pass the gate on real data, so the deployed app was the escalate-only fallback. `RELEASES.md` records each release type. Outcome correctness stayed at 2 of 42 and the change score at 0.
- The cause identified in `deploy/gate_diagnosis.md` is that the examiner's fake worlds did not match the real world's data shapes. The fix (sampling real shapes from the practice world) is tested offline only.
- Discovery found 3 to 5 of 7 hidden requirements, depending on the run.
- Availability fell in runs where the laptop lost its connection or the relay reconnected.
- Generated code runs in a separate process without API keys, which is **not a security sandbox**.
- The GitHub client has not been run against a real GitHub.
- The generality claim (a second, unseen client) has not been demonstrated.

Full list: `KNOWN_GAPS.md`. Each claim with its backing file: `CLAIMS.md`.

## Credits and own parts

**Reused:** FastAPI and uvicorn (front door), httpx, PyYAML, the `mcp` 1.x SDK (relay transport), the Standard Webhooks signing scheme as specified by Sim Hours, OpenRouter as the model gateway.
**Reused techniques:** holdout checks kept from the builders (McCarthy 2026), mutation testing (DeMillo et al. 1978), blue-green release (Fowler 2010), idempotency keys (IETF draft).
**Written for this harness:** the stage loop, examiner, verifier and mutator, the discovery interviewer and mold schema, the relay client with separate reply sessions, the traffic proxy with per-request locking and version attribution, the router, the ledger and report generator, the GitHub client, and all tests.

Code was written with AI assistance (Claude and Antigravity); the operator reviewed and tested it.

## Documents

`DESIGN.md` (design and where the checks live), `CLAIMS.md`, `RESULTS.md`, `RELEASES.md`, `KNOWN_GAPS.md`, and the records in `conversations/`, `ledger/`, `deliveries/` and `deploy/`.
