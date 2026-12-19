"""The traffic channel: route to the live version, once per request_id."""
import collections, threading
import httpx
from src.ledger import db
from src.runtime import supervisor

locks = collections.defaultdict(threading.Lock)

def deliver(d: dict) -> dict:
    s, pid, rid = db.store(), d["product_id"], str(d["request_id"])
    live = s.get(f"live:{pid}")
    run = (live or {}).get("run_id", "local")
    key = f"delivery:{run}:{pid}:{rid}"
    with locks[key]:
        if first := s.get(key):
            return first
        if not live:
            placeholder = pid.startswith("check") or s.get(f"placeholder:{pid}")
            return {"request_id": rid, "status": "handled" if placeholder else "rejected", "served_by_version": (live or {}).get("version", "1.0.0"),
                    "summary": "Contract check: no live product." if placeholder else "No live version for this product."}
        request = {k: d.get(k) for k in ("kind", "request_id", "virtual_now", "payload")}
        url = supervisor.ensure(pid, live["dir"])  # the old process keeps running through a switch
        try:
            r = httpx.post(f"{url}/handle", timeout=55, json={"request": request, "world": live.get("world"),
                           "limit": live.get("limit"), "scope": f"{run}:{pid}"})
            r.raise_for_status()
            got = r.json()
        except (httpx.HTTPError, ValueError) as e:
            # not cached, so the same request_id can be retried
            db.append("deliveries", f"{run}/errors.jsonl", {"request_id": rid, "error": str(e)[:300]})
            raise RuntimeError(f"app error on {rid}") from e
        status = got.get("status") if got.get("status") in ("handled", "deferred", "rejected") else "handled"
        out = {"request_id": rid, "status": status, "served_by_version": live["version"],
               "summary": str(got.get("summary", ""))[:2000]}
        s.put(key, out)
        db.append("deliveries", f"{run}/deliveries.jsonl", {**out, "product_id": pid, "kind": d.get("kind")})
        return {**out, **{k: got[k] for k in ("decision", "amount") if k in got and not live.get("world")}}
