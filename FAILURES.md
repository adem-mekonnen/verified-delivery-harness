# Failures seen
- 2026-12-15, Node: `world_brief` is not a world tool (ledger/refund-desk/runs.jsonl).
- 2026-12-16, Node: asked persona `rosa` in a world without her (same file).
- Node harness hardcodes one client's product, people and policy, so it cannot serve a new client.
- Node `src/server.mjs` checks an `X-SimHours-Signature` header, not the Standard Webhooks headers the brief specifies.

## Python harness, first live tests (Telegram client, 2026-12-18)
Reported by the operator; the terminal output is the evidence.
- Builder reply was invalid JSON (code inside a JSON string). Retries repeated it because temperature was 0. Fixed: the builder now returns a fenced code block (`router.ask_code`) and retries use a higher temperature.
- Order `ping-app-f30a43` failed on that error.
- With the local model `qwen2.5-coder:3b`: the examiner call timed out once (ReadTimeout) and the builder's 4 attempts passed none of the checks. Order `ping-app-986224` failed with "gate blocked the release; failed rules: ['1','2','3','4','5','6']". The gate worked as designed; the model was too weak to write matching checks and code.
- Hosted free-tier models rate-limited the builds (operator report; no exact error text kept). Added: wait for Retry-After, fallback models (`LLM_FALLBACK_MODELS`), pacing (`LLM_MIN_INTERVAL`), 6 attempts, and a log line per model call.
- Orders lost on restart: a build runs inside the bot process, so restarting the bot leaves the order stuck at its last state.
- No ping-app build has passed the gate yet, so no release or served delivery exists for the Python harness.
