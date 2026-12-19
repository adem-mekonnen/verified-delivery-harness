"""Holdout mechanics on a Halden-style boundary (the full E1-E10 tests stay in test/policy.test.mjs)."""
from src.examiner import mutator, verifier

CODE = '''def handle(request, world):
    if request["payload"]["amount"] > 25000:
        return {"status": "deferred"}
    return {"status": "handled"}
'''

def case(amount, status):
    return {"rule": "R10", "request": {"kind": "t", "payload": {"amount": amount}}, "expect": {"status": status}}

def test_boundary_checks_catch_mutants(tmp_path):
    f = tmp_path / "rules.py"
    f.write_text(CODE)
    cases = [case(25000, "handled"), case(25001, "deferred")]
    assert verifier.run(f, cases) == []
    report = mutator.score(CODE, cases)
    assert report["caught"] == report["total"] > 0
