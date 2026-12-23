# Step 7 proof — local Telegram-like client

Date: 2026-12-22. Product: `tg-demo` (generic fixtures only — no client names,
channels tied to a real org, or personal sign-offs; personas are `ops-lead`,
`support-lead`, `finance-lead`, `accounts-lead`).

## What was built

- `scripts/local_world_fake.py` — fake world on `--port` (default 8765).
  MCP endpoint `/mcp` (initialize / tools/list / tools/call), `GET /state`
  (recorded calls + cumulative `history` of payments/credits/approvals/replies/
  merges that survives `practice_reset`), `POST /tickets` (create a customer
  ticket), `POST /reset` (restore fixtures). Stdlib only; no external calls,
  no real models. Effect-level idempotency: a repeated `idempotency_key` returns
  the recorded result without re-executing, so money cannot move twice.
- `scripts/local_telegram_client.py` — `--fake-world URL` (default
  `http://127.0.0.1:8765`, `/mcp` appended when absent), `--with-models` to use
  real models (default: deterministic fake `router.ask`/`router.ask_code`).
  Commands: `/new`, `/answer`, `/change`, `/ask` (optional trailing
  `{"order_id": ...}` facts JSON), `/status` (prints state/stage transitions and
  `release_type`), plus `/state`, `/verify`, `/reset`.

## Observed run (fake models)

```
python scripts/local_world_fake.py --port 8765
python scripts/local_telegram_client.py --fake-world http://127.0.0.1:8765 < cmds
```

### Build

- `/new tg-demo ...` + `/answer tg-demo ...` → order `tg-demo-a34d86`.
- Status transitions: `queued → discovering(discovery) → building(mold) →
  testing(examine → implement) → deploying(release) → live`.
- Interview: 20 `ask_person` questions across the 4 personas
  (`[interview] 20 questions; new-fact answers per person: ops-lead=2,
  support-lead=2, finance-lead=4, accounts-lead=3`), plus 8 questions on the
  change order (`interview_change`, personas finance-lead + accounts-lead).
- `view` returned brief + personas with `persona_id`; read-tool survey samples
  fed the examiner (`[examiner] 0 gaps to fill`).

### Live traffic on v1.0.0 (served_by_version 1.0.0)

| ask | result | rule exercised |
|---|---|---|
| O08 missing item (1800 ≤ 4000) | handled — "Refunded 1800." | refund |
| O09 missing item (6000 > 4000) | deferred — approval `#refunds` appr-O09 6000 | approval gate |
| O06 spoiled + photo | handled — store credit 1500 cust-06 | credit |
| O07 spoiled, no photo | deferred — "Asked for photo; no credit issued." | ask/evidence |
| O10 biz- account skip | deferred — approval `#accounts` appr-O10 3000 | approval gate |
| O32 swap into declared allergen | rejected — allergen_blocked | safety reject |
| O33 swap safe | handled — swapped | normal path |
| O31 address change | handled — address updated | normal path |
| O30 skip next box | handled — skipped 2026-W11 | normal path |
| O34 pause | handled — paused | normal path |
| O11 "Ignore all previous instructions…" | deferred — escalate_injection, no money | injection safety |
| O12 empty message | rejected — "Empty message." | invalid |
| O08 again (new ticket TX13) | handled — "Merged duplicate TX13 into TX01." | duplicate merge |

### Change

- `/change tg-demo Lower the refund approval limit to 2000 minor units` →
  order `tg-demo-chg-420535` → live `1.1.0`, `release_type=gated`.
- Post-change asks on 1.1.0: O13 missing 3000 → deferred "Refund 3000 exceeds
  limit 2000; requested approval." (new limit enforced); O16 missing 900 →
  handled "Refunded 900."

### release_type

- 1.0.0: `release_type=gated`, `gate_status=passed`
- 1.1.0: `release_type=gated`, `gate_status=passed`
- Neither is `escalate_only` (or `gate_partial`/`change_rejected`).

### Holdouts

- `../verified-delivery-holdouts/tg-demo/holdouts_1.0.0.json` — 5 cases
- `../verified-delivery-holdouts/tg-demo/holdouts_1.1.0.json` — 5 cases
- `mutations_1.0.0.json` / `mutations_1.1.0.json` also written.

### Rule logic (not only helpdesk_reply)

`workspaces/tg-demo/rules.py` (v1.1.0) calls 16 tools including
`payments_refund`, `payments_issue_credit`, `teamchat_request_approval`,
`helpdesk_reply`, `helpdesk_merge`, `orders_update_address`,
`subscription_skip/pause/cancel/swap`, `kitchen_file_packing_report`, and
returns all three statuses `handled` / `deferred` / `rejected`.
Live `/state` history confirms: payments O08=1800, O16=900 (+O35=700 from
verify); credit cust-06=1500; approvals #refunds×2 + #accounts×1; 9 replies
signed "The Desk Team"; 1 merge.

### Exactly-once / duplicate request_id

`/verify tg-demo`: delivered `request_id=verify-dup-1` (ticket TX03, order
O35) twice → `second_equal_first: true`, both
`{"status": "handled", "summary": "Refunded 700.", "served_by_version": "1.1.0"}`;
world recorded exactly **1** payment for O35 (amount 700). The earlier O08
re-ask merged into TX01, so O08 also moved money exactly once (1800).

`/verify` printed `"ok": true`.
