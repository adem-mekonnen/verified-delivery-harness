# Claims and the file behind each

Every claim below names the file that backs it. No Sim Hours score is claimed anywhere on this page.

| Claim | File |
|---|---|
| Signed calls are verified; stale or wrong signatures are refused; one action per webhook-id | src/front_door/https_server.py, test/test_contract.py |
| The relay answers inbox items with a separate reply session, retries RemoteProtocolError/ClosedResourceError/TimeoutError on a fresh connection, defers after 45 s and flushes unsent replies before polling after reconnect; keys are never logged | src/front_door/relay_client.py, test/test_fixes.py (relay tests), scripts/local_e2e.py (relay stall/reconnect axis) |
| Order, delivery, change and repeat work against a mock world with a fake model | test/test_blue_green.py |
| A change order that fails keeps the previous live version serving; a passing change is switched in only when healthy and is reported live; every delivery names the version that served it | src/factory.py, src/front_door/proxy.py, src/runtime/supervisor.py, test/test_blue_green.py, test/test_fixes.py |
| Retries reuse one idempotency key; over-limit money is refused | scaffold/world_client.py, test/test_idempotency.py |
| Holdout cases live outside every builder workspace, in the separate sibling repository verified-delivery-holdouts; builders see only failing ids, tools called and amounts | src/factory.py, DESIGN.md, test/test_fixes.py (holdout-leak assertions) |
| The examiner's cases are reviewed by a different model; non-derivable expectations are dropped and each drop is logged | src/examiner/generator.py, deploy/examiner_review.jsonl, test/test_reliability.py |
| Holdouts catch planted boundary bugs on a sample app (mutation record per release) | src/examiner/mutator.py, ../verified-delivery-holdouts/<product>/mutations_<version>.json, test/test_policy_halden.py |
| The gate compares status, tools, ids, amounts and the forbid list; reply wording is checked only for sent-and-signed-off; a release needs all safety cases passing and >=80% holdout pass, and is then marked ungated gate_partial with failing ids listed | src/examiner/verifier.py, src/factory.py, RELEASES.md, test/test_reliability.py, test/test_fixes.py |
| Builder code is statically checked against the world's real tool schemas before any case runs | src/builder/coder.py, test/test_fixes.py |
| Every generated-code build so far released ungated (gate_failed): each release hands every request to a person and moves no money; failed case ids are listed | RELEASES.md, deploy/releases.jsonl, ledger/*/runs.jsonl, deliveries/*/deliveries.jsonl |
| RELEASES.md and RESULTS.md are generated from ledger/, deploy/ and deliveries/ only, with cost/time per stage, per change, per delivery and routing changes with reason and effect | src/ledger/report.py, RESULTS.md |
| Discovery asks short single-topic questions with follow-ups on numbers, names, channels and dates; mold defaults are marked inferred with reasons and rules name their source | src/discovery/interviewer.py, src/discovery/generator.py, mold/*.yaml, conversations/*.jsonl, test/test_fixes.py |

Gaps and what a client should check before trusting it: KNOWN_GAPS.md. In short: no build has yet passed the gate with a strong model, generated code is guarded by a static check and a separate process rather than a sandbox, and check quality depends on the examiner models. Read the mold, the holdout drops in deploy/examiner_review.jsonl and the failed case ids in RELEASES.md before letting this touch real money.
| `larkspur-order-1` `1.0.0` released **ungated** (`gate_failed` in `gate`): hands every request to a person and moves no money | ledger/larkspur-order-1/runs.jsonl, deploy/releases.jsonl |
| `larkspur-order-1` `1.1.0` change rejected (`gate`): kept previous live version serving | ledger/larkspur-order-1/runs.jsonl, deploy/releases.jsonl |
| `larkspur-order-1` `1.0.0` released **ungated** (`gate_failed` in `gate`): hands every request to a person and moves no money | ledger/larkspur-order-1/runs.jsonl, deploy/releases.jsonl |
| `larkspur-order-1` `1.1.0` change rejected (`gate`): kept previous live version serving | ledger/larkspur-order-1/runs.jsonl, deploy/releases.jsonl |
| `larkspur-order-1` `1.0.0` released **ungated** as **`escalate_only`** (`gate`): hands every request to a person and moves no money | ledger/larkspur-order-1/runs.jsonl, deploy/releases.jsonl |
| `larkspur-order-1` `1.1.0` change rejected (`gate`): kept previous live version serving | ledger/larkspur-order-1/runs.jsonl, deploy/releases.jsonl |
