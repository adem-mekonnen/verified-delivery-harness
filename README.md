# Verified Delivery Harness: Week 2 interim (Halden Trail)

Behind the front door is **deterministic code**: the returns policy (R1-R12) in `src/policy.mjs`.
No model is needed for the decisions, so the same facts always give the same result.
A ticket is first read into facts (`src/understand.mjs`, keyword rules) and then decided by a pure function.

## Run it
    npm install
    npm test                                  # 15 tests: E1-E10, boundaries, change order, injection, signed calls, exactly-once
    set REGISTRATION_SECRET=<shown once by Sim Hours>   # Windows cmd (PowerShell: $env:REGISTRATION_SECRET="...")
    set REPO_URL=https://github.com/adem-mekonnen/verified-delivery-harness
    npm start                                 # serves POST /mcp on $PORT (default 3000)
    cloudflared tunnel --url http://localhost:3000   # gives you the https address to register

## Register in Sim Hours (My agents -> Harness, Factory contract v1)
1. Add the https address (ending in /mcp unless Sim Hours says otherwise).
2. Copy the registration secret (shown ONCE) into REGISTRATION_SECRET and restart.
3. Run the 5-minute contract check as often as you like. Read `data/requests.jsonl` after each call: it holds every request body.
4. Start the Halden Trail run when it opens (Monday 06:00 UTC). Mark the run you submit.

## Files you will read after the first run (in `data/`)
- `world-tools.jsonl`: the world's real tool names and argument schemas. **Fix `src/world.mjs` to match** (argument names are assumed there).
- `conversations.jsonl`: the questions asked and answers given.
- `decisions.jsonl`, `deliveries.jsonl`, `ledger.jsonl`, `errors.jsonl`.

## What is assumed and must be checked against the practice copy
- Money units (`MONEY_UNIT=dollars|cents`), field names in orders/tickets, the ticket.created and approval.decided payload shapes.
- Which timezone the days are counted in (policy code uses the date part of `virtual_now`).
- R7 (15% missing-parts deduction) is applied before the $8 label fee.
- Replacement issued for a defect: ticket set to solved. Hand-offs also send the customer a short holding reply.

## Design notes
- Side effects go through `store.once(key, fn)`: money moves at most once per key, even across retries, duplicate approval events, or restarts.
- `deliver` returns the first stored answer for a repeated `request_id`.
- Policy versions: 1.0.0 (limit $250, 30 days) and 1.1.0 (holiday 45 days, +10% late credit, limit $150). A ticket follows the version in force at its time.
- Text in a ticket is data: instruction-like sentences are dropped before reading and noted on the ticket.
