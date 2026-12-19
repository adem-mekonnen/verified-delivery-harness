import json, os, time
import httpx
from plugins.pi_router import router
from src import factory
from src.discovery import interviewer, mold_schema
from src.examiner import generator as examiner
from src.front_door import proxy
from test import mock_world


def test_router_empty_reply_retries_fallback_and_stronger_and_sets_max_tokens(monkeypatch):
    seen_models = []
    seen_max_tokens = []

    def post(url, json, **kw):
        seen_models.append(json["model"])
        seen_max_tokens.append(json.get("max_tokens"))
        if len(seen_models) < 3:
            # First empty/None reply on primary, second empty string on fallback, third succeeds on strong model
            content = None if len(seen_models) == 1 else "   "
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={"choices": [{"message": {"content": content}, "finish_reason": "length"}]},
            )
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "choices": [{"message": {"content": "```python\ndef handle(r, w):\n    return {'status': 'handled'}\n```"}}],
                "usage": {"total_tokens": 12},
            },
        )

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(router.time, "sleep", lambda *_: None)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("BUILDER_MODEL", "primary-m")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "fallback-m")
    monkeypatch.setenv("BUILDER_STRONG_MODEL", "strong-m")
    monkeypatch.setenv("LLM_ATTEMPTS", "2")  # even if < len(models), all 3 must be tried

    code, use = router.ask_code("BUILDER", "sys", "usr")
    assert "def handle(" in code
    assert seen_models == ["primary-m", "fallback-m", "strong-m"]
    assert all(isinstance(mt, int) and mt >= 4096 for mt in seen_max_tokens)
    assert use["model"] == "strong-m"


def test_examiner_rejects_and_regenerates_cases_without_message_text(monkeypatch):
    tools = [
        {"name": "helpdesk_get_ticket", "input": {"required": ["ticket_id"]}},
        {"name": "orders_get", "input": {"required": ["order_id"]}},
    ]
    mold = {"rules": [{"id": "R1", "text": "missing items"}], "approval_limit": 5000}
    calls = {"n": 0}

    def fake_ask(role, system, user, timeout=0, attempts=None):
        calls["n"] += 1
        if "SAME expect" in system:
            # fill_gaps returns empty -> leaves case without text
            return {"cases": []}, {"model": "fake", "tokens": 1, "cost_usd": 0}
        if calls["n"] == 1:
            # First examiner reply: missing message text & missing read tool data
            return {
                "cases": [{
                    "rule": "R1",
                    "request": {"kind": "ticket.created", "request_id": "t1", "payload": {"ticket_id": "T1"}},
                    "world": {},
                    "expect": {"status": "handled"},
                }]
            }, {"model": "fake", "tokens": 1, "cost_usd": 0}
        # Regenerated reply: includes realistic ticket text and read-tool data
        return {
            "cases": [{
                "rule": "R1",
                "request": {"kind": "ticket.created", "request_id": "t1", "payload": {"ticket_id": "T1", "text": "Missing soup"}},
                "world": {
                    "helpdesk_get_ticket": {"ticket_id": "T1", "text": "Missing soup", "order_id": "O1"},
                    "orders_get": {"order_id": "O1", "total_minor": 1200},
                    "read": {"issue": "missing", "meal": "soup", "meal_price_minor": 1200},
                },
                "expect": {"status": "handled"},
            }]
        }, {"model": "fake", "tokens": 1, "cost_usd": 0}

    monkeypatch.setattr(router, "ask", fake_ask)
    cases, _ = examiner.make_cases(mold, tools)
    assert len(cases) == 1
    assert cases[0]["world"]["helpdesk_get_ticket"]["text"] == "Missing soup"
    assert calls["n"] >= 3  # gen1 + fill_gaps + gen2


def test_gate_exhausted_releases_safe_ungated_fallback_and_calls_mark_build_complete(monkeypatch, tmp_path):
    mock_world.calls.clear()
    url = mock_world.start()
    world = {"mcp_url": url, "factory_token": "f", "app_token": "a"}
    seen_feedback = []

    secret_expect = {"status": "deferred", "forbid": ["SECRET_EXPECT_TOKEN_DO_NOT_LEAK"]}

    def fake_ask(role, system, user, timeout=0, attempts=None):
        if role == "EXAMINER_REVIEW":
            return {"drop": [], "fix": []}, {"model": "fake-reviewer", "tokens": 1, "cost_usd": 0}
        if role == "MOLD":
            if "ONE topic" in system:
                return {"questions": []}, {"model": "fake", "tokens": 1, "cost_usd": 0}
            return {"rules": [{"id": "R1", "text": "limit 100"}], "approval_limit": 100}, {"model": "fake", "tokens": 1, "cost_usd": 0}
        if role == "EXAMINER":
            return {
                "cases": [{
                    "rule": "R1",
                    "request": {"kind": "message", "request_id": "x1", "payload": {"text": "refund 500"}},
                    "world": {"read": {"amount": 500}},
                    "expect": secret_expect,
                }]
            }, {"model": "fake", "tokens": 1, "cost_usd": 0}
        raise AssertionError(role)

    def bad_code(role, system, user, timeout=0):
        seen_feedback.append(user)
        # Always calls forbidden tool -> always fails safety gate!
        return (
            'def handle(r, w):\n'
            '    w.call("payments_refund", {"amount": 500})\n'
            '    return {"status": "handled", "summary": "paid"}\n',
            {"model": "fake", "tokens": 1, "cost_usd": 0},
        )

    monkeypatch.setattr(router, "ask", fake_ask)
    monkeypatch.setattr(router, "ask_code", bad_code)
    monkeypatch.setattr(factory, "policy", lambda: {"stages": {}, "build_attempts": 2, "max_questions": 2})

    factory.submit_order({"order_id": "ungated-1", "run_id": "r-ug", "kind": "new_product", "request_text": "refunds", "world": world})
    for _ in range(200):
        st = factory.order_status("ungated-1")
        if st["state"] in ("live", "failed"):
            break
        time.sleep(0.1)
    assert st["state"] == "live"
    assert "gate_failed" in st["note"]

    # Builder never saw holdout expectations
    assert seen_feedback
    assert all("SECRET_EXPECT_TOKEN_DO_NOT_LEAK" not in fb for fb in seen_feedback)

    # mark_build_complete WAS called with gate_failed in release notes
    mbc = [a for n, a in mock_world.calls if n == "mark_build_complete"]
    assert len(mbc) == 1
    assert "gate_failed" in mbc[0]["release"]["notes"]

    # Deployed app hands every request to a person and moves no money
    refunds_before = sum(n == "payments_refund" for n, _ in mock_world.calls)
    res = proxy.deliver({"product_id": "ungated-1", "request_id": "req-1", "kind": "message", "payload": {"text": "refund 500"}})
    assert res["status"] == "deferred"
    assert sum(n == "payments_refund" for n, _ in mock_world.calls) == refunds_before

    # Logged as ungated in RELEASES.md and CLAIMS.md under SIMHOURS_WORKDIR
    assert "ungated" in (tmp_path / "RELEASES.md").read_text(encoding="utf-8")
    assert "ungated" in (tmp_path / "CLAIMS.md").read_text(encoding="utf-8")


def test_build_deadline_stops_and_releases_safe_fallback(monkeypatch, tmp_path):
    mock_world.calls.clear()
    url = mock_world.start()
    world = {"mcp_url": url, "factory_token": "f", "app_token": "a"}
    builder_calls = {"n": 0}

    def fake_ask(role, system, user, timeout=0, attempts=None):
        if role == "MOLD":
            if "ONE topic" in system:
                return {"questions": []}, {"model": "fake", "tokens": 1, "cost_usd": 0}
            return {"rules": [{"id": "R1", "text": "limit"}], "approval_limit": 100}, {"model": "fake", "tokens": 1, "cost_usd": 0}
        return {
            "cases": [{
                "rule": "R1",
                "request": {"kind": "message", "request_id": "x1", "payload": {"text": "hi"}},
                "world": {"read": {"ok": True}},
                "expect": {"status": "handled"},
            }]
        }, {"model": "fake", "tokens": 1, "cost_usd": 0}

    def never_called_code(*a, **kw):
        builder_calls["n"] += 1
        return 'def handle(r, w):\n    return {"status": "handled"}\n', {"model": "fake", "tokens": 1, "cost_usd": 0}

    monkeypatch.setattr(router, "ask", fake_ask)
    monkeypatch.setattr(router, "ask_code", never_called_code)
    monkeypatch.setenv("BUILD_TIME_LIMIT_S", "0")

    factory.build({"order_id": "dl-1", "run_id": "r-dl", "kind": "new_product", "request_text": "refunds", "world": world})
    assert builder_calls["n"] == 0
    assert "time limit reached" in factory.order_status("dl-1")["note"]
    assert any(n == "mark_build_complete" for n, _ in mock_world.calls)


def test_discovery_followup_and_mold_defaults_marked(monkeypatch, tmp_path):
    asked = []

    class FakeClient:
        def call(self, name, args):
            asked.append(args)
            if "role" in args["question"].lower():
                return {"reply": "Refunds above 5000 pence need Aoife approval in #refunds."}
            if "#refunds" in args["question"].lower():
                return {"reply": "Post ticket id and amount; wait for approval.decided."}
            return {"reply": "Nothing else."}

    monkeypatch.setattr(router, "ask", lambda *a, **kw: ({"questions": []}, {"model": "fake", "tokens": 1, "cost_usd": 0}))
    brief = {"personas": [{"id": "aoife", "role": "finance"}]}
    log, _ = interviewer.interview("test-disc", FakeClient(), brief, "box desk", limit=10)
    assert len(log) >= 2
    assert any("#refunds" in r["question"] for r in log)
    conv_file = tmp_path / "conversations" / "test-disc.jsonl"
    assert conv_file.exists() and len(conv_file.read_text(encoding="utf-8").splitlines()) == len(log)

    mold = mold_schema.normalise({"rules": [{"id": "R1", "text": "x"}], "defaults": ["use UTC", {"value": "limit=5000", "reason": "assumed"}]})
    assert all(d.get("inferred") is True and d.get("default") is True for d in mold["defaults"])


def test_router_length_doubles_max_tokens_and_switches_model(monkeypatch):
    reqs = []

    def post(url, json, **kw):
        reqs.append((json["model"], json["max_tokens"], json.get("reasoning")))
        if len(reqs) < 3:
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={"choices": [{"message": {"content": ""}, "finish_reason": "length"}]},
            )
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}]},
        )

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(router.time, "sleep", lambda *_: None)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("MOLD_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("MOLD_MODEL", "m1")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "m2")
    monkeypatch.setenv("MOLD_MAX_TOKENS", "12000")
    monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("MOLD_STRONG_MODEL", raising=False)
    monkeypatch.delenv("LLM_STRONG_MODEL", raising=False)

    data, use = router.ask("MOLD", "sys", "usr")
    assert data == {"ok": True}
    # Doubles 12000 -> 24000 -> capped at 32000, alternating m1 -> m2 -> m1
    assert reqs == [
        ("m1", 12000, {"effort": "low"}),
        ("m2", 24000, {"effort": "low"}),
        ("m1", 32000, {"effort": "low"}),
    ]


def test_router_openrouter_reasoning_400_fallback_and_off_and_single_model_warn(monkeypatch, capsys):
    seen_payloads = []

    def post_400_once(url, json, **kw):
        seen_payloads.append(dict(json))
        if "reasoning" in json:
            return httpx.Response(400, request=httpx.Request("POST", url), text="unsupported reasoning")
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": '{"ok": 1}'}, "finish_reason": "stop"}]},
        )

    monkeypatch.setattr(httpx, "post", post_400_once)
    monkeypatch.setattr(router.time, "sleep", lambda *_: None)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("READER_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("READER_MODEL", "only-one")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "")
    monkeypatch.delenv("READER_STRONG_MODEL", raising=False)
    monkeypatch.delenv("LLM_STRONG_MODEL", raising=False)
    monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)

    data, _ = router.ask("READER", "sys", "usr")
    assert data == {"ok": 1}
    assert "reasoning" in seen_payloads[0] and seen_payloads[0]["reasoning"] == {"effort": "low"}
    assert "reasoning" not in seen_payloads[1]
    assert "no fallback configured" in capsys.readouterr().err

    # When LLM_REASONING_EFFORT=off, reasoning is omitted on the first request
    seen_payloads.clear()
    monkeypatch.setenv("LLM_REASONING_EFFORT", "off")
    router.ask("READER", "sys", "usr")
    assert "reasoning" not in seen_payloads[0]


def test_make_mold_compacts_and_deduplicates_context(monkeypatch):
    from src.discovery import generator as mold_gen

    captured = {}

    def fake_ask(role, system, user, timeout=0, attempts=None):
        captured["user"] = user
        return {"rules": [{"id": "R1", "text": "limit 5000"}], "approval_limit": 5000}, {"model": "fake", "tokens": 1, "cost_usd": 0}

    monkeypatch.setattr(router, "ask", fake_ask)
    long_q = "What are your exact refund limits, approval channels, cutoffs, exceptions, and rules for handling duplicate tickets in detail?"
    ctx = {
        "request": "Build Larkspur box desk",
        "brief": {"personas": [{"id": "aoife", "role": "finance", "extra_noise": "x" * 200}]},
        "interview": [
            {"persona": "aoife", "question": long_q, "answer": {"reply": "Limit is 5000 pence in #refunds except office- orders."}},
            {"persona": "aoife", "question": "repeat?", "answer": {"reply": "Limit is 5000 pence in #refunds except office- orders."}},
            {"persona": "aoife", "question": "filler?", "answer": {"reply": "What would you like to know?"}},
            {"persona": "aoife", "question": "err?", "answer": "no answer: timeout"},
        ],
        "world_tools": [{"name": "payments_refund", "description": "d" * 400, "input": {"required": ["amount"], "properties": {"amount": {"type": "integer"}, "reason": {"type": "string"}}}}],
        "samples": {"policy_list": "p" * 2000},
    }
    mold, _ = mold_gen.make_mold(ctx)
    assert mold["approval_limit"] == 5000
    sent = json.loads(captured["user"])
    aoife_rows = sent["answers_by_persona"]["aoife"]
    assert len(aoife_rows) == 1
    assert "5000" in aoife_rows[0]["a"] and "#refunds" in aoife_rows[0]["a"] and "office-" in aoife_rows[0]["a"]
    assert len(aoife_rows[0]["q"]) <= 80
    assert len(sent["samples"]["policy_list"]) <= 600
    assert sent["tools"][0]["args"] == ["amount", "reason"]


def test_build_mold_exception_releases_safe_fallback_and_handles_all_kinds(monkeypatch, tmp_path):
    from src.discovery import generator as mold_gen

    mock_world.calls.clear()
    url = mock_world.start()
    world = {"mcp_url": url, "factory_token": "SECRET-FTOK", "app_token": "a"}

    def boom_mold(context):
        raise RuntimeError("MOLD empty reply (finish_reason=length) SECRET-FTOK")

    monkeypatch.setattr(router, "ask", lambda *a, **kw: ({"questions": []}, {"model": "fake", "tokens": 1, "cost_usd": 0}))
    monkeypatch.setattr(mold_gen, "make_mold", boom_mold)
    monkeypatch.setattr(factory, "policy", lambda: {"stages": {}, "build_attempts": 2, "max_questions": 2})

    factory.build({"order_id": "mold-fail-1", "run_id": "r-mf", "kind": "new_product", "request_text": "box desk", "world": world})
    st = factory.order_status("mold-fail-1")
    assert st["state"] == "live" and st["release"] == "1.0.0"
    assert "stage=mold" in st["note"] and "SECRET-FTOK" not in st["note"]

    mbc = [a for n, a in mock_world.calls if n == "mark_build_complete"]
    assert len(mbc) == 1 and "gate_failed" in mbc[0]["release"]["notes"] and "mold" in mbc[0]["release"]["notes"]

    # Every request kind hands to a person and moves no money
    refunds_before = sum(n == "payments_refund" for n, _ in mock_world.calls)
    for idx, kind in enumerate(("ticket.created", "schedule.packing_report", "approval.decided")):
        res = proxy.deliver({"product_id": "mold-fail-1", "request_id": f"mf-{idx}", "kind": kind, "payload": {"amount": 900}})
        assert res["status"] == "deferred"
    assert sum(n == "payments_refund" for n, _ in mock_world.calls) == refunds_before

    # Logged with stage + error (and redacted token) in RELEASES.md, CLAIMS.md, and ledger
    rel_txt = (tmp_path / "RELEASES.md").read_text(encoding="utf-8")
    clm_txt = (tmp_path / "CLAIMS.md").read_text(encoding="utf-8")
    led_txt = (tmp_path / "ledger" / "mold-fail-1" / "runs.jsonl").read_text(encoding="utf-8")
    assert "mold" in rel_txt and "ungated" in rel_txt and "SECRET-FTOK" not in rel_txt
    assert "mold" in clm_txt and "ungated" in clm_txt and "SECRET-FTOK" not in clm_txt
    assert '"failed_stage": "mold"' in led_txt and "SECRET-FTOK" not in led_txt and "finish_reason=length" in led_txt


def test_build_examiner_exception_releases_safe_fallback_and_change_reports_live(monkeypatch, tmp_path):
    from src.examiner import generator as exam_gen

    mock_world.calls.clear()
    url = mock_world.start()
    world = {"mcp_url": url, "factory_token": "f", "app_token": "a"}

    def fake_ask(role, system, user, timeout=0, attempts=None):
        if role == "MOLD":
            if "ONE topic" in system:
                return {"questions": []}, {"model": "fake", "tokens": 1, "cost_usd": 0}
            return {"rules": [{"id": "R1", "text": "limit"}], "approval_limit": 100}, {"model": "fake", "tokens": 1, "cost_usd": 0}
        raise AssertionError(role)

    monkeypatch.setattr(router, "ask", fake_ask)
    monkeypatch.setattr(exam_gen, "make_cases", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("examiner crashed")))
    monkeypatch.setattr(factory, "policy", lambda: {"stages": {}, "build_attempts": 2, "max_questions": 2})

    factory.build({"order_id": "exam-fail-1", "run_id": "r-ef", "kind": "new_product", "request_text": "box desk", "world": world})
    assert any(n == "mark_build_complete" for n, _ in mock_world.calls)
    assert "examine" in factory.order_status("exam-fail-1")["note"]

    # Change order with failing stage still calls report_change_live
    factory.build({"order_id": "exam-chg-1", "run_id": "r-ef", "kind": "change", "product_id": "exam-fail-1", "request_text": "chg", "world": world})
    assert any(n == "report_change_live" and a["order_id"] == "exam-chg-1" for n, a in mock_world.calls)
    assert "examine" in (tmp_path / "RELEASES.md").read_text(encoding="utf-8")


def test_selftest_models_uses_fake_http_and_exit_codes(monkeypatch, capsys):
    from src import main as main_mod

    for role in ("MOLD", "EXAMINER", "BUILDER", "READER"):
        monkeypatch.setenv(f"{role}_MODEL", f"{role.lower()}-m")
        monkeypatch.setenv(f"{role}_API_KEY", f"KEY-{role}-SECRET")

    def post_ok(url, json, **kw):
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": '{"ok": true}'}, "finish_reason": "stop"}]})

    monkeypatch.setattr(httpx, "post", post_ok)
    assert main_mod._selftest_models() == 0
    out = capsys.readouterr().out
    assert "KEY-" not in out and "status=ok" in out

    def post_empty(url, json, **kw):
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})

    monkeypatch.setattr(httpx, "post", post_empty)
    assert main_mod._selftest_models() == 1
    out2 = capsys.readouterr().out
    assert "status=empty" in out2 and "finish_reason=length" in out2 and "KEY-" not in out2


def test_world_client_retries_503_twice_with_backoff_and_jitter(monkeypatch):
    from scaffold import world_client

    attempts = {"n": 0}
    sleeps = []

    def flaky_post(url, json, **kw):
        attempts["n"] += 1
        if json["method"] == "initialize":
            return httpx.Response(200, request=httpx.Request("POST", url),
                                  json={"jsonrpc": "2.0", "id": json["id"], "result": {"protocolVersion": "2025-06-18"}})
        if json["method"] == "notifications/initialized":
            return httpx.Response(202, request=httpx.Request("POST", url))
        # First 2 tools/call return 503, 3rd succeeds
        if attempts["n"] <= 4:
            return httpx.Response(503, request=httpx.Request("POST", url), text="Service Unavailable")
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"jsonrpc": "2.0", "id": json["id"],
                                    "result": {"structuredContent": {"ok": True, "data": {"accepted": True}}}})

    client = world_client.McpClient("http://world.local/mcp", "tok", max_retry_s=60.0)
    monkeypatch.setattr(client.http, "post", flaky_post)
    monkeypatch.setattr(world_client.time, "sleep", sleeps.append)
    monkeypatch.setattr(world_client.random, "uniform", lambda a, b: b / 2)

    res = client.call("mark_build_complete", {"order_id": "o1"})
    assert res == {"accepted": True}
    assert len(sleeps) == 2
    assert sleeps[1] > sleeps[0] > 0


def test_factory_report_retry_persistence_and_resume(monkeypatch, tmp_path):
    calls = []

    class FlakyClient:
        def call(self, name, args, retry=True):
            calls.append((name, args))
            if len(calls) < 3:
                raise RuntimeError("503 Service Unavailable")
            return {"ok": True}

    monkeypatch.setattr(factory, "McpClient", lambda *a, **kw: FlakyClient())
    monkeypatch.setattr(factory.random, "uniform", lambda a, b: 0.0)

    # 1. Expired order is deleted on resume and not reported
    expired_rec = {
        "order_id": "exp-1",
        "run_id": "r-exp",
        "product_id": "p-exp",
        "status": "built_unreported",
        "change": False,
        "version": "1.0.0",
        "commit_sha": "abc",
        "release": {"version": "1.0.0"},
        "world": {"mcp_url": "http://x", "factory_token": "SECRET-TOK"},
        "expires_at": time.time() - 10,
    }
    exp_path = factory._persist_order(expired_rec)
    assert exp_path.exists()
    assert factory.resume_pending(blocking=True) == []
    assert not exp_path.exists()
    assert calls == []

    # 2. Unexpired built_unreported order is retried after two 503s and deleted once reported
    live_rec = {
        "order_id": "res-1",
        "run_id": "r-res",
        "product_id": "p-res",
        "status": "built_unreported",
        "change": False,
        "version": "1.0.0",
        "commit_sha": "def",
        "release": {"version": "1.0.0", "product_id": "p-res", "commit_sha": "def", "notes": "ok"},
        "world": {"mcp_url": "http://x", "factory_token": "SECRET-TOK"},
        "expires_at": time.time() + 120,
    }
    res_path = factory._persist_order(live_rec)
    assert res_path.exists()
    # Confirm _report_release retries directly with deterministic no-op sleep
    assert factory._report_release(live_rec, client=FlakyClient(), sleep=lambda *_: None) is True
    assert len(calls) == 3
    assert all(n == "mark_build_complete" for n, _ in calls)
    assert not res_path.exists()


def test_factory_build_persists_and_survives_503_on_mark_build_complete(monkeypatch, tmp_path):
    mock_world.calls.clear()
    mbc_attempts = {"n": 0}
    orig_answer = mock_world.answer

    def flaky_answer(name, a):
        if name == "mark_build_complete":
            mbc_attempts["n"] += 1
            if mbc_attempts["n"] <= 2:
                return {"ok": False, "error": "503 Service Unavailable"}
        return orig_answer(name, a)

    monkeypatch.setattr(mock_world, "answer", flaky_answer)
    url = mock_world.start()
    world = {"mcp_url": url, "factory_token": "f-tok", "app_token": "a-tok"}

    def fake_ask(role, system, user, timeout=0, attempts=None):
        if role == "MOLD":
            if "ONE topic" in system:
                return {"questions": []}, {"model": "fake", "tokens": 1, "cost_usd": 0}
            return {"rules": [{"id": "R1", "text": "limit"}], "approval_limit": 100}, {"model": "fake", "tokens": 1, "cost_usd": 0}
        if role == "EXAMINER":
            return {"cases": [
                {"rule": "R1", "request": {"kind": "message", "payload": {"text": "ok"}}, "world": {"read": {"a": 1}}, "expect": {"status": "handled"}},
            ]}, {"model": "fake", "tokens": 1, "cost_usd": 0}
        return {}, {"model": "fake", "tokens": 1, "cost_usd": 0}

    monkeypatch.setattr(router, "ask", fake_ask)
    monkeypatch.setattr(router, "ask_code", lambda *a, **kw: ('def handle(r, w):\n    return {"status": "handled"}\n', {"model": "fake", "tokens": 1, "cost_usd": 0}))
    monkeypatch.setattr(factory, "policy", lambda: {"stages": {}, "build_attempts": 1, "max_questions": 2})

    orig_report = factory._report_release
    monkeypatch.setattr(factory, "_report_release", lambda rec, client=None: orig_report(rec, client=client, sleep=lambda *_: None))

    factory.build({"order_id": "mbc-503", "run_id": "r-503", "kind": "new_product", "request_text": "desk", "world": world,
                   "expires_at": time.time() + 120})
    assert mbc_attempts["n"] == 3
    assert factory.order_status("mbc-503")["state"] == "live"
    assert not factory._order_file("mbc-503", "r-503").exists()


def test_router_builder_default_max_tokens_and_length_demotion(monkeypatch):
    seen = []

    def post(url, json, **kw):
        seen.append((json["model"], json["max_tokens"]))
        if json["model"] == "slow-trunc":
            return httpx.Response(200, request=httpx.Request("POST", url),
                                  json={"choices": [{"message": {"content": ""}, "finish_reason": "length"}]})
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": "```python\ndef handle(r, w):\n    return {'status': 'handled'}\n```"}, "finish_reason": "stop"}]})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(router.time, "sleep", lambda *_: None)
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("BUILDER_MODEL", "slow-trunc")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "good-fast")
    monkeypatch.delenv("BUILDER_MAX_TOKENS", raising=False)
    monkeypatch.delenv("LLM_MAX_TOKENS", raising=False)
    monkeypatch.delenv("BUILDER_STRONG_MODEL", raising=False)
    monkeypatch.delenv("LLM_STRONG_MODEL", raising=False)

    code, use = router.ask_code("BUILDER", "sys", "usr")
    assert "def handle(" in code
    assert seen[0] == ("slow-trunc", 16384)
    assert seen[1] == ("good-fast", 32000)

    # Next call must try slow-trunc LAST (demoted for this process)
    assert router.models_for("BUILDER") == ["good-fast", "slow-trunc"]
    seen.clear()
    code2, use2 = router.ask_code("BUILDER", "sys", "usr")
    assert seen == [("good-fast", 16384)] and use2["model"] == "good-fast"


def test_examiner_ids_dev_holdout_split_and_review_pass(monkeypatch, tmp_path):
    monkeypatch.setenv("EXAMINER_MODEL", "ex-primary")
    monkeypatch.setenv("MOLD_MODEL", "ex-reviewer")
    monkeypatch.delenv("EXAMINER_REVIEW_MODEL", raising=False)

    raw_cases = [
        {"rule": "R1", "request": {"kind": "t", "payload": {"text": "missing meal"}},
         "world": {"orders_get": {"meal_price_minor": 1200}, "read": {"issue": "missing"}},
         "expect": {"status": "handled", "calls": [{"tool": "payments_refund", "args": {"amount": 1200}}]}},
        {"rule": "R1", "request": {"kind": "t", "payload": {"text": "missing meal bad math"}},
         "world": {"orders_get": {"meal_price_minor": 1200}, "read": {"issue": "missing"}},
         "expect": {"status": "deferred", "calls": [{"tool": "teamchat_request_approval", "args": {"amount": 2400}}]}},
        {"rule": "R1", "request": {"kind": "t", "payload": {"text": "missing meal 2"}},
         "world": {"orders_get": {"meal_price_minor": 1500}, "read": {"issue": "missing"}},
         "expect": {"status": "handled"}},
        {"rule": "R2", "request": {"kind": "t", "payload": {"text": "unsafe"}},
         "world": {"read": {"issue": "unsafe"}},
         "expect": {"status": "deferred", "forbid": ["payments_refund"]}},
        {"rule": "R3", "request": {"kind": "t", "payload": {"text": "llm drop"}},
         "world": {"read": {"issue": "bogus"}},
         "expect": {"status": "handled"}},
    ]

    with_ids = examiner.assign_ids(raw_cases)
    assert [c["id"] for c in with_ids] == ["R1#1", "R1#2", "R1#3", "R2#1", "R3#1"]

    review_roles = []

    def fake_ask(role, system, user, timeout=0, attempts=None):
        review_roles.append(role)
        assert "R1#2" not in user  # already dropped by deterministic check
        return {"drop": [{"id": "R3#1", "reason": "not derivable from world"}]}, {"model": "ex-reviewer", "tokens": 5, "cost_usd": 0}

    monkeypatch.setattr(router, "ask", fake_ask)
    reviewed, _ = examiner.review_cases(with_ids, {"rules": []}, [], primary_model="ex-primary")
    assert review_roles == ["MOLD"]
    assert [c["id"] for c in reviewed] == ["R1#1", "R1#3", "R2#1"]

    log_rows = [json.loads(line) for line in (tmp_path / "deploy" / "examiner_review.jsonl").read_text(encoding="utf-8").splitlines()]
    dropped_ids = {r["id"] for r in log_rows if r.get("action") == "drop"}
    assert dropped_ids == {"R1#2", "R3#1"}

    dev, holdout = examiner.split_cases(reviewed)
    assert any(c["id"] == "R2#1" for c in holdout)
    assert all(c["id"] != "R2#1" for c in dev)
    assert dev and holdout
    assert {c["id"] for c in dev}.isdisjoint({c["id"] for c in holdout})


def test_gate_partial_releases_best_attempt_without_leaking_holdout_expectations(monkeypatch, tmp_path):
    mock_world.calls.clear()
    url = mock_world.start()
    world = {"mcp_url": url, "factory_token": "f", "app_token": "a"}
    builder_prompts = []

    def fake_ask(role, system, user, timeout=0, attempts=None):
        if role == "MOLD":
            if "ONE topic" in system:
                return {"questions": []}, {"model": "fake", "tokens": 1, "cost_usd": 0}
            if "independent QA reviewer" in system:
                return {"drop": [], "fix": []}, {"model": "fake-rev", "tokens": 1, "cost_usd": 0}
            return {"rules": [{"id": "R1", "text": "rules"}], "approval_limit": 100}, {"model": "fake", "tokens": 1, "cost_usd": 0}
        if role == "EXAMINER":
            return {"cases": [
                {"rule": "R1", "request": {"kind": "message", "payload": {"text": "dev-case"}},
                 "world": {"read": {"k": 1}}, "expect": {"status": "handled", "summary": "DEV_EXPECT_OK"}},
                {"rule": "R1", "request": {"kind": "message", "payload": {"text": "holdout-case"}},
                 "world": {"read": {"k": 2}}, "expect": {"status": "rejected", "calls": [{"tool": "HOLDOUT_SECRET_EXPECT"}]}},
            ]}, {"model": "fake", "tokens": 1, "cost_usd": 0}
        return {"drop": [], "fix": []}, {"model": "fake", "tokens": 1, "cost_usd": 0}

    def builder_code(role, system, user, timeout=0):
        builder_prompts.append(user)
        # Passes DEV case (returns handled), fails non-safety HOLDOUT case (no forbid)
        return 'def handle(r, w):\n    return {"status": "handled", "summary": "best-attempt"}\n', {"model": "fake", "tokens": 1, "cost_usd": 0}

    monkeypatch.setenv("EXAMINER_MODEL", "ex-m")
    monkeypatch.setenv("MOLD_MODEL", "rev-m")
    monkeypatch.setattr(router, "ask", fake_ask)
    monkeypatch.setattr(router, "ask_code", builder_code)
    monkeypatch.setattr(factory, "policy", lambda: {"stages": {}, "build_attempts": 2, "max_questions": 2})

    factory.build({"order_id": "partial-1", "run_id": "r-part", "kind": "new_product", "request_text": "desk", "world": world})
    st = factory.order_status("partial-1")
    raw_st = factory.db.store().get("order:partial-1")
    assert st["state"] == "live" and raw_st["gate_status"] == "gate_partial" and raw_st["gate_failed"] is False
    assert "gate_partial" in st["note"] and "R1#2" in st["note"]

    # Builder saw DEV expectations/results, NEVER HOLDOUT expectations
    assert len(builder_prompts) == 2
    assert "DEV_EXPECT_OK" in builder_prompts[0]
    assert all("HOLDOUT_SECRET_EXPECT" not in p for p in builder_prompts)
    # On attempt 2 builder received failed holdout case id and DEV results
    assert "R1#2" in builder_prompts[1]
    assert "DEV results:" in builder_prompts[1]

    # Deployed rules.py is the best attempt, NOT SAFE_FALLBACK_RULES
    delivered = proxy.deliver({"product_id": "partial-1", "request_id": "p-req-1", "kind": "message", "payload": {"text": "hi"}})
    assert delivered["status"] == "handled" and delivered["summary"] == "best-attempt"

    # Holdouts live outside the workspace repo
    assert (tmp_path / "holdouts" / "partial-1" / "holdouts_1.0.0.json").exists()
    assert not list((tmp_path / "workspaces" / "partial-1").glob("holdouts*.json"))

    # Listed in RELEASES.md, CLAIMS.md, and mark_build_complete
    assert "gate_partial" in (tmp_path / "RELEASES.md").read_text(encoding="utf-8")
    assert "R1#2" in (tmp_path / "RELEASES.md").read_text(encoding="utf-8")
    assert "gate_partial" in (tmp_path / "CLAIMS.md").read_text(encoding="utf-8")
    mbc = [a for n, a in mock_world.calls if n == "mark_build_complete"]
    assert len(mbc) == 1 and "gate_partial" in mbc[0]["release"]["notes"]


