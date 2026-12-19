import httpx
from plugins.pi_router import router

def test_rate_limit_waits_then_uses_fallback_model(monkeypatch):
    seen = []
    def post(url, json, **kw):
        seen.append(json["model"])
        if len(seen) == 1:
            return httpx.Response(429, headers={"retry-after": "2"}, request=httpx.Request("POST", url))
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": '{"ok": 1}'}}], "usage": {"total_tokens": 5}})
    sleeps = []
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(router.time, "sleep", sleeps.append)
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_MODEL", "big")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "backup")
    data, use = router.ask("BUILDER", "s", "u")
    assert data == {"ok": 1} and seen == ["big", "backup"] and use["model"] == "backup" and 2 in sleeps

def test_tolerant_json():
    assert router._json('Sure!\n```json\n{"a": [1, 2,], "b": "x",}\n```') == {"a": [1, 2], "b": "x"}

def test_safety_checks_are_never_waived(tmp_path):
    from src.examiner import verifier
    f = tmp_path / "rules.py"
    f.write_text('def handle(r, w):\n    w.call("payments_refund", {})\n    return {"status": "handled"}\n')
    cases = [{"rule": "R1", "request": {"kind": "t", "payload": {}}, "expect": {"status": "handled", "forbid": ["payments_refund"]}},
             {"rule": "R2", "request": {"kind": "t", "payload": {}}, "expect": {"status": "handled"}}]
    d = verifier.detail(f, cases)
    assert d["failed"] == ["R1"] and d["safety_failed"] == ["R1"]

def test_examiner_accepts_other_shapes():
    from src.examiner.generator import normalise
    a = normalise({"test_cases": [{"rule_id": "R1", "input": {"text": "hi"}, "expected": {"status": "handled"}}]})
    assert a[0]["rule"] == "R1" and a[0]["request"]["payload"] == {"text": "hi"} and a[0]["expect"]["status"] == "handled"
    b = router._json_any('Here you go:\n[{"rule": "R2", "request": {"payload": {"text": ""}}, "expect": {"status": "rejected"}}]')
    assert normalise(b)[0]["rule"] == "R2"
    assert normalise({"cases": [{"nonsense": 1}]}) == []

def test_ask_accepts_json_fields(monkeypatch):
    from src.front_door.adapters import cli_adapter, chat
    seen = {}
    monkeypatch.setattr(chat, "send_request", lambda p, m, r, d: seen.update(p=p, m=m, d=d) or {"ok": 1})
    cli_adapter.handle('/ask desk cancel please {"booking_id": "B1", "amount": 150}')
    assert seen == {"p": "desk", "m": "cancel please", "d": '{"booking_id": "B1", "amount": 150}'}
    cli_adapter.handle("/ask desk plain words {not json")
    assert seen["d"] == "" and seen["m"] == "plain words {not json"
