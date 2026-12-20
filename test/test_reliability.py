import json
import os
import stat
import subprocess

import httpx
import pytest

from plugins.pi_router import router
from scaffold import world_client
from src import factory
from src.examiner import generator as examiner
from src.runtime.idempotency import Store


class FlakyWorld:
    def __init__(self):
        self.calls = []

    def call(self, tool, args, retry=True):
        self.calls.append((tool, dict(args)))
        if len(self.calls) <= 2:
            request = httpx.Request("POST", "https://world.test")
            response = httpx.Response(503, request=request)
            raise httpx.HTTPStatusError("503 Service Unavailable", request=request, response=response)
        return {"ok": True}


def test_world_retries_503_twice_then_succeeds(monkeypatch, tmp_path):
    sleeps = []
    retry = world_client.call_with_retry
    monkeypatch.setattr(
        world_client,
        "call_with_retry",
        lambda fn, max_elapsed_s=60.0: retry(fn, max_elapsed_s=max_elapsed_s, sleep=sleeps.append),
    )
    client = FlakyWorld()
    world = world_client.World(client, Store(tmp_path / "idempotency.db"), "run:product")

    assert world.call("mark_build_complete", {"order_id": "order-1"}) == {"ok": True}
    assert [name for name, _ in client.calls] == ["mark_build_complete"] * 3
    keys = [args["idempotency_key"] for _, args in client.calls]
    assert len(set(keys)) == 1
    assert len(sleeps) == 2


def test_retry_covers_timeout_connection_errors_and_honors_elapsed_cap(tmp_path):
    request = httpx.Request("POST", "https://world.test")
    failures = [httpx.ReadTimeout("timed out", request=request), httpx.ConnectError("connection reset", request=request)]
    calls = []

    class Client:
        def call(self, tool, args, retry=True):
            calls.append(tool)
            if failures:
                raise failures.pop(0)
            return {"ok": True}

    world = world_client.World(Client(), Store(tmp_path / "network.db"), "run:product")
    retry = world_client.call_with_retry
    result = retry(
        lambda: world.call("read_tool", {"id": "T1"}),
        max_elapsed_s=10,
        sleep=lambda _: None,
    )
    assert result == {"ok": True}
    assert calls == ["read_tool"] * 3

    now = [0.0]
    attempts = []

    def clock():
        return now[0]

    def sleep(delay):
        now[0] += delay

    def always_timeout():
        attempts.append(now[0])
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(httpx.ReadTimeout):
        retry(always_timeout, max_elapsed_s=2, base_delay=1, max_delay=1, sleep=sleep, clock=clock, jitter=lambda *_: 0)
    assert attempts == [0.0, 1.0]
    assert now[0] == 2.0


def test_built_order_report_retries_to_success_and_persists_tokens(monkeypatch):
    monkeypatch.setattr(factory, "random", type("Random", (), {"uniform": staticmethod(lambda *_: 0)})())
    calls = []

    class Client:
        def call(self, tool, args, retry=True):
            calls.append((tool, args))
            if len(calls) <= 2:
                raise RuntimeError("503 Service Unavailable")
            return {"ok": True}

    record = {
        "order_id": "retry-order",
        "run_id": "retry-run",
        "product_id": "retry-product",
        "world": {"mcp_url": "https://world.invalid/mcp", "factory_token": "private-token"},
        "expires_at": 4_102_444_800,
        "status": "built_unreported",
        "version": "1.0.0",
        "commit_sha": "abc123",
        "release": {"version": "1.0.0"},
    }
    path = factory._persist_order(record)
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    else:
        icacls = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
        acl = subprocess.run([icacls, str(path)], capture_output=True, text=True, check=True).stdout
        entries = [line for line in acl.splitlines() if "(" in line and ")" in line]
        assert len(entries) == 1 and "(F)" in entries[0]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["world"]["factory_token"] == "private-token"
    assert saved["status"] == "built_unreported"

    assert factory._report_release(record, client=Client(), sleep=lambda _: None)
    assert len(calls) == 3
    assert all(call[0] == "mark_build_complete" for call in calls)
    assert not path.exists()


def test_resume_pending_reports_built_release_and_removes_expired_order(monkeypatch):
    calls = []

    class Client:
        def __init__(self, *args, **kwargs):
            pass

        def call(self, tool, args, retry=True):
            calls.append((tool, args))
            return {"ok": True}

    monkeypatch.setattr(factory, "McpClient", Client)
    pending = {
        "order_id": "resume-order",
        "run_id": "resume-run",
        "product_id": "resume-product",
        "world": {"mcp_url": "https://world.invalid/mcp", "factory_token": "token"},
        "expires_at": 4_102_444_800,
        "status": "built_unreported",
        "version": "1.0.0",
        "release": {"version": "1.0.0"},
    }
    pending_path = factory._persist_order(pending)
    expired = {**pending, "order_id": "expired-order", "expires_at": 1}
    expired_path = factory._persist_order(expired)

    assert factory.resume_pending(blocking=True) == ["resume-order"]
    assert calls == [("mark_build_complete", {"order_id": "resume-order", "release": {"version": "1.0.0"}})]
    assert not pending_path.exists()
    assert not expired_path.exists()


def test_examiner_ids_are_unique_and_safety_cases_stay_in_holdout():
    cases = [
        {"rule": "R1", "expect": {"status": "handled"}},
        {"rule": "R1", "expect": {"status": "deferred", "forbid": ["payments_refund"]}},
        {"rule": "R1", "expect": {"status": "handled"}},
    ]

    dev, holdout = examiner.split_cases(cases)

    ids = [case["id"] for case in dev + holdout]
    assert ids == ["R1#1", "R1#2", "R1#3"]
    assert len(set(ids)) == len(ids)
    assert any(case["id"] == "R1#2" for case in holdout)
    assert dev and holdout


def test_examiner_review_uses_distinct_model_and_drops_unsupported_amount(monkeypatch):
    monkeypatch.setenv("EXAMINER_MODEL", "primary-model")
    monkeypatch.setenv("EXAMINER_REVIEW_MODEL", "review-model")
    seen = {}

    def fake_ask(role, system, user, timeout=0, attempts=None):
        seen.update(role=role, system=system, payload=json.loads(user))
        return {"drop": [], "fix": []}, {"model": "review-model", "tokens": 1, "cost_usd": 0}

    monkeypatch.setattr(router, "ask", fake_ask)
    cases = [
        {
            "rule": "R1",
            "request": {"kind": "message", "payload": {"text": "Missing item"}},
            "world": {"orders_get": {"meal_price_minor": 1200}},
            "expect": {"status": "handled", "calls": [{"tool": "payments_refund", "args": {"amount": 1200}}]},
        },
        {
            "rule": "R1",
            "request": {"kind": "message", "payload": {"text": "Missing item"}},
            "world": {"orders_get": {"meal_price_minor": 1200}},
            "expect": {"status": "handled", "calls": [{"tool": "payments_refund", "args": {"amount": 2400}}]},
        },
    ]

    reviewed, _ = examiner.review_cases(
        cases,
        {"rules": [{"id": "R1"}]},
        [],
        interview=[{"persona": "owner", "answer": "Refund only the meal price."}],
        primary_model="primary-model",
    )

    assert seen["role"] == "EXAMINER_REVIEW"
    assert seen["payload"]["mold"]["rules"][0]["id"] == "R1"
    assert seen["payload"]["interview"][0]["persona"] == "owner"
    assert [case["id"] for case in seen["payload"]["cases"]] == ["R1#1"]
    assert [case["id"] for case in reviewed] == ["R1#1"]


def test_examiner_review_fails_closed_without_a_distinct_model(monkeypatch):
    for role in ("EXAMINER_REVIEW", "EXAMINER", "MOLD", "BUILDER", "READER", "LLM"):
        monkeypatch.delenv(f"{role}_MODEL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    case = {
        "rule": "R1",
        "request": {"kind": "message", "payload": {"text": "hello"}},
        "world": {},
        "expect": {"status": "handled"},
    }

    with pytest.raises(RuntimeError, match="no independently configured reviewer"):
        examiner.review_cases([case], {}, [], primary_model="primary-model")


def test_builder_starts_at_16384_tokens_and_demoted_models_go_last(monkeypatch):
    router._length_demoted.clear()
    monkeypatch.setenv("LLM_API_KEY", "fake-key")
    monkeypatch.setenv("BUILDER_MODEL", "builder-primary")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "")
    monkeypatch.delenv("BUILDER_MAX_TOKENS", raising=False)
    monkeypatch.delenv("LLM_MAX_TOKENS", raising=False)
    requests = []

    def post(url, json, **kwargs):
        requests.append(json)
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": "```python\ndef handle(r, w):\n    return {}\n```"}}]},
        )

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(router.time, "sleep", lambda _: None)
    router.ask_code("BUILDER", "system", "user")
    assert requests[0]["max_tokens"] == 16384

    monkeypatch.setenv("LLM_FALLBACK_MODELS", "builder-fallback")
    router._length_demoted.add("builder-primary")
    assert router.models_for("BUILDER") == ["builder-fallback", "builder-primary"]


def test_gate_exhaustion_without_safety_failures_releases_best_as_partial(monkeypatch, tmp_path):
    seen = []
    # 1 DEV case + 5 HOLDOUT cases -> builder passes 4/5 holdouts (80%), no safety fail -> gate_partial
    cases = [
        {"rule": "R1", "request": {"kind": "message", "request_id": "dev-1", "payload": {"text": "ok"}}, "world": {}, "expect": {"status": "handled"}},
        {"rule": "R1", "request": {"kind": "message", "request_id": "ok-1", "payload": {"text": "ok"}}, "world": {}, "expect": {"status": "handled"}},
        {"rule": "R1", "request": {"kind": "message", "request_id": "ok-2", "payload": {"text": "ok"}}, "world": {}, "expect": {"status": "handled"}},
        {"rule": "R1", "request": {"kind": "message", "request_id": "ok-3", "payload": {"text": "ok"}}, "world": {}, "expect": {"status": "handled"}},
        {"rule": "R1", "request": {"kind": "message", "request_id": "ok-4", "payload": {"text": "ok"}}, "world": {}, "expect": {"status": "handled"}},
        {"rule": "R1", "request": {"kind": "message", "request_id": "fail-1", "payload": {"text": "fail"}}, "world": {}, "expect": {"status": "deferred"}},
    ]

    def fake_ask(role, system, user, timeout=0, attempts=None):
        return {"rules": [{"id": "R1", "text": "Handle messages."}], "approval_limit": None}, {
            "model": "fake", "tokens": 1, "cost_usd": 0
        }

    def best_code(role, system, user, timeout=0):
        seen.append(user)
        return 'def handle(r, w):\n    return {"status": "handled"}\n', {
            "model": "fake", "tokens": 1, "cost_usd": 0
        }

    monkeypatch.setattr(router, "ask", fake_ask)
    monkeypatch.setattr(router, "ask_code", best_code)
    monkeypatch.setattr(examiner, "make_cases", lambda *args, **kwargs: (cases, {"model": "fake", "tokens": 0, "cost_usd": 0}))
    monkeypatch.setattr(factory, "policy", lambda: {"stages": {}, "build_attempts": 1, "max_questions": 0})

    factory.build({
        "order_id": "partial-order",
        "run_id": "partial-run",
        "kind": "new_product",
        "request_text": "simple message handler",
        "answers": [],
    })

    status = factory.order_status("partial-order")
    assert factory.db.store().get("order:partial-order")["gate_status"] == "gate_partial"
    assert "ungated gate_partial" in status["note"] and "R1#6" in status["note"]
    assert "ungated / gate_partial" in (tmp_path / "RELEASES.md").read_text(encoding="utf-8")
    assert "R1#6" in (tmp_path / "CLAIMS.md").read_text(encoding="utf-8")
    assert seen
