# Verified Delivery Harness

Request -> questions -> mold -> generated `rules.py` -> holdout checks -> release -> live traffic -> change while live.
The Python harness is the main one. The earlier Node harness (Halden Trail only) is kept unchanged; see NODE_README.md.

## Setup (Windows PowerShell)
    python -m venv .venv
    .venv\Scripts\activate
    pip install -r requirements.txt
    copy .env.example .env      # fill LLM_API_KEY, LLM_MODEL
    pytest -q

## Run
| Client | Command |
|---|---|
| Terminal | `python -m src.main --transport local` |
| Telegram | `python -m src.main --transport telegram` |
| Claude | started by Claude itself, see below |
| Sim Hours relay | `python -m src.main --transport relay` (keep it running; it long-polls the relay inbox) |
| Sim Hours HTTPS | `python -m src.main --transport https` (set REGISTRATION_SECRET, PUBLIC_URL; endpoint is `/mcp`) |

Claude Desktop (Settings > Developer > Edit Config), with your own paths, then restart Claude:

    {"mcpServers": {"harness": {
      "command": "C:\\path\\verified-delivery-harness\\.venv\\Scripts\\python.exe",
      "args": ["-m", "src.main", "--transport", "claude"],
      "env": {"PYTHONPATH": "C:\\path\\verified-delivery-harness"}}}}

Kill switch: create `data/KILL`. Reports: `python -m src.ledger.report` (rebuilds RELEASES.md and RESULTS.md from ledger/, deploy/ and deliveries/ only). Local end-to-end rehearsal without model calls: `python scripts/local_e2e.py`.

## Coding harnesses and models registered
- Coding harness: one internal router, `plugins/pi_router/router.py` ("pi_router" in the ledger).
- Stages and roles (config/policy.yaml): discovery -> MOLD, mold -> MOLD, examine -> EXAMINER (+ an independent EXAMINER_REVIEW pass on a different model), implement -> BUILDER, free-text reading -> READER.
- Model selection per role: `<ROLE>_MODEL`, `<ROLE>_STRONG_MODEL`, `LLM_FALLBACK_MODELS`, `LLM_ATTEMPTS`, `LLM_MIN_INTERVAL`; rate limits are waited out and length-truncated replies move to the next model with doubled `max_tokens`. A `model_gateway` in submit_order and `SIMHOURS_MODEL_*` variables are honoured when present (role env still wins).
- Rehearsal with the real configured models: `python -m src.main --selftest`.

## Reuse and own parts
- Reused libraries: FastAPI/uvicorn (front door), httpx (HTTP), PyYAML, the `mcp` 1.x SDK (relay transport). Standard Webhooks signing scheme as specified by Sim Hours.
- Reused technique: holdout checks kept outside the builders (McCarthy 2026), mutation testing (DeMillo et al. 1978), blue-green release (Fowler 2010), idempotency keys (IETF draft).
- Written for this harness (our own parts): the stage loop in src/factory.py, the examiner/verifier/mutator, the discovery interviewer and mold schema, the relay client with separate reply sessions, the traffic proxy with per-request locking and version attribution, the ledger/report generator, and all tests. `scaffold/` is the fixed app host in which only `rules.py` is generated.
- Code was written with AI assistance (Claude); the operator reviewed and tested it. Product repositories live in `workspaces/<product_id>/`; set SIMHOURS_GIT_REMOTE to push each to a branch of that remote.
