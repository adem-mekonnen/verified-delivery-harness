import time
from plugins.pi_router import router
from src import factory
from src.front_door import proxy
from test import mock_world

RULES = '''def handle(request, world):
    amount = request["payload"]["amount"]
    if amount > %d:
        return {"status": "deferred", "summary": "needs approval"}
    world.call("payments_refund", {"amount": amount})
    return {"status": "handled", "summary": "refunded"}
'''

def fake(limit):
    case = lambda amount, status, **e: {"rule": "R1", "request": {"kind": "t", "payload": {"amount": amount}},
                                        "world": {}, "expect": {"status": status, **e}}
    def ask(role, system, user, timeout=0):
        if role == "EXAMINER_REVIEW":
            return {"drop": [], "fix": []}, {"model": "fake-reviewer", "tokens": 1, "cost_usd": 0}
        out = {"MOLD": {"questions": [{"persona_id": "boss", "question": "Limit?"}]} if "Write 3-5" in system or "follow-ups" in system
                       else {"rules": [{"id": "R1", "text": "limit"}], "approval_limit": limit},
               "BUILDER": {"code": RULES % limit},
               "EXAMINER": {"cases": [case(limit, "handled"), case(limit + 1, "deferred", forbid=["payments_refund"])]}}[role]
        return out, {"model": "fake", "tokens": 1, "cost_usd": 0}
    monkey_code = lambda role, system, user, timeout=0: (RULES % limit, {"model": "fake", "tokens": 1, "cost_usd": 0})
    ask.code = monkey_code
    return ask

def wait(oid):
    for _ in range(200):
        s = factory.order_status(oid)
        if s["state"] in ("live", "failed"):
            return s
        time.sleep(0.1)
    raise AssertionError("timeout")

def test_order_to_change(monkeypatch):
    url = mock_world.start()
    world = {"mcp_url": url, "factory_token": "f", "app_token": "a"}
    a = fake(100)
    monkeypatch.setattr(router, "ask", a)
    monkeypatch.setattr(router, "ask_code", a.code)
    order = {"order_id": "desk", "run_id": "r1", "kind": "new_product", "request_text": "refunds", "world": world}
    factory.submit_order(order)
    assert wait("desk")["release"] == "1.0.0"
    deliver = lambda rid, amount: proxy.deliver({"product_id": "desk", "request_id": rid, "kind": "t",
                                                 "payload": {"amount": amount}})
    first = deliver("1", 90)
    assert first["served_by_version"] == "1.0.0"
    assert deliver("2", 500)["status"] == "deferred"
    a = fake(50)
    monkeypatch.setattr(router, "ask", a)
    monkeypatch.setattr(router, "ask_code", a.code)
    factory.submit_order({**order, "order_id": "c1", "kind": "change", "product_id": "desk"})
    assert wait("c1")["release"] == "1.1.0"
    assert deliver("1", 90) == first  # repeat returns the first result
    assert deliver("3", 90)["served_by_version"] == "1.1.0"
    assert sum(n == "payments_refund" for n, _ in mock_world.calls) == 1
    assert {"ask_person", "mark_build_complete", "report_change_live"} <= {n for n, _ in mock_world.calls}
