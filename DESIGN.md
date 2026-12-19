# Design
- **Front door** (`src/front_door/`): one JSON-RPC dispatcher exposes describe, submit_order, order_status, deliver over signed HTTPS or the relay. Claude (stdio), Telegram and the terminal use chat commands on the same factory.
- **Discovery** (`src/discovery/`): reads the brief and tool list, asks personas, then follow-ups. The mold marks filled gaps as `inferred`.
- **Stages** (`src/factory.py`): discovery, mold, examine, implement (up to 4 tries), gate, release. Each is routed by `config/policy.yaml` and written to `ledger/`.
- **Checks** (`src/examiner/`): the examiner writes cases from the mold, stored in HOLDOUTS_DIR outside every workspace. The builder is a model call that receives only the mold, tool schemas and failed rule ids. Cases run twice; mutants of the released code measure how much the cases catch.
- **App** (`scaffold/`): fixed host; only `rules.py` is generated. The `World` wrapper adds idempotency keys, retries, the approval limit and the kill switch.
- **Traffic** (`src/front_door/proxy.py`, `src/runtime/`): one process per version. The new one must be healthy before the pointer switches; the old one keeps running. A repeated request_id returns the first answer.
