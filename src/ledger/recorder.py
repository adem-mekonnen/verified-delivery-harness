import json, time
from config import settings
from src.ledger import db

def _previous_model(product: str, stage: str) -> str:
    """Last model that ran this stage for this product, from the append-only ledger file."""
    path = settings.records("ledger") / f"{product}/runs.jsonl"
    if not path.exists():
        return ""
    prev = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("product") == product and row.get("stage") == stage and row.get("model"):
            prev = row["model"]
    return prev

def stage(product, order, name, fn, sanitize=None):
    """Run one stage and write it to the ledger. fn returns (value, usage)."""
    t, use, outcome = time.time(), {}, "ok"
    try:
        prev_model = _previous_model(product, name)
        value, use = fn()
        model = use.get("model", "none")
        if prev_model and model and model != prev_model and model != "none":
            db.append("deploy", "routing_reasons.jsonl",
                      {"key": f"{product}:{name}:{model}", "product": product, "stage": name,
                       "from": prev_model, "to": model, "reason": "model rotation/fallback or env override"})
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
