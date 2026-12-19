import time
from src.ledger import db

def stage(product, order, name, fn, sanitize=None):
    """Run one stage and write it to the ledger. fn returns (value, usage)."""
    t, use, outcome = time.time(), {}, "ok"
    try:
        value, use = fn()
        return value
    except Exception as e:
        msg = f"failed: {e}"
        outcome = (sanitize(msg) if sanitize else msg)[:300]
        raise
    finally:
        db.append("ledger", f"{product}/runs.jsonl", {
            "product": product, "order": order, "stage": name, "harness": "pi_router",
            "model": use.get("model", "none"), "tokens": use.get("tokens", 0),
            "cost_usd": use.get("cost_usd", 0), "ms": int((time.time() - t) * 1000),
            "outcome": outcome, "commit": use.get("commit", "")})

def note(product, **row):
    db.append("ledger", f"{product}/runs.jsonl", {"product": product, **row})
