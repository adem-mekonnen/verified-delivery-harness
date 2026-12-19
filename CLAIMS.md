# Claims and the file behind each
| Claim | File |
|---|---|
| Signed calls are verified; stale or wrong signatures are refused | src/front_door/https_server.py, test/test_contract.py |
| Order, delivery, change and repeat work against a mock world with a fake model | test/test_blue_green.py |
| Retries reuse one key; over-limit money is refused | scaffold/world_client.py, test/test_idempotency.py |
| Holdouts catch planted boundary bugs on a sample app | src/examiner/mutator.py, test/test_policy_halden.py |

Gaps: KNOWN_GAPS.md. Note to a client: do not trust this with real money yet; read the mold and the checks, and see the gaps first.
| Rate limits are waited out, with fallback models and pacing | plugins/pi_router/router.py, test/test_router.py |
| The gate blocked a release whose code failed the checks (ping-app-986224, local 3B model) | FAILURES.md, ledger/ping-app/runs.jsonl |

Not claimed: any successful Python-harness build, release or Sim Hours run, until files in ledger/ and deliveries/ show one.
| `larkspur-order-1` `1.0.0` released **ungated** (`gate_failed` in `gate`): hands every request to a person and moves no money | ledger/larkspur-order-1/runs.jsonl, deploy/releases.jsonl |
