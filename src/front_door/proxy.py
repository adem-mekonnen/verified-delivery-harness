"""The traffic channel: route to the live version, once per request_id, with a hard delivery time budget."""
import collections, concurrent.futures, datetime, os, threading, time
import httpx
from src.ledger import db
from src.runtime import supervisor

locks = collections.defaultdict(threading.Lock)
DELIVERY_BUDGET_S = float(os.getenv("DELIVERY_BUDGET_S", "45"))
_bg_pool = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="deliver-bg")

def _parse_ts(val) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        s = str(val).strip()
        if s.replace(".", "", 1).isdigit():
            return float(s)
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None

def _pick_version(live: dict, virtual_now) -> dict:
    """Route requests before a change's effective_from to the previous version; at or after it to the new one."""
    req_ts = _parse_ts(virtual_now)
    if req_ts is None:
        return live
    cur = live
    while cur and cur.get("prev") and cur.get("effective_from"):
        eff_ts = _parse_ts(cur.get("effective_from"))
        if eff_ts is None or req_ts >= eff_ts:
            break
        cur = cur["prev"]
    return cur

def _run_app_call(url: str, body: dict, timeout_s: float, run: str, pid: str, rid: str, kind, version: str,
                  key: str, s, has_world: bool, done_late_flag: list[bool]):
    t0 = time.time()
    try:
        r = httpx.post(f"{url}/handle", timeout=timeout_s, json=body)
        r.raise_for_status()
        got = r.json()
    except (httpx.HTTPError, ValueError) as e:
        db.append("deliveries", f"{run}/errors.jsonl", {"request_id": rid, "error": str(e)[:300]})
        if done_late_flag[0]:
            db.append("deliveries", f"{run}/background.jsonl", {"request_id": rid, "product_id": pid, "error": str(e)[:300]})
            return None
        raise RuntimeError(f"app error on {rid}") from e
    status = got.get("status") if got.get("status") in ("handled", "deferred", "rejected") else "handled"
    out = {"request_id": rid, "status": status, "served_by_version": version,
           "summary": str(got.get("summary", ""))[:2000], "ms": int((time.time() - t0) * 1000)}
    if done_late_flag[0]:
        s.put(f"{key}:final", out)
        db.append("deliveries", f"{run}/background.jsonl", {**out, "product_id": pid, "kind": kind, "late": True})
    else:
        s.put(key, out)
        db.append("deliveries", f"{run}/deliveries.jsonl", {**out, "product_id": pid, "kind": kind})
    return {**out, **{k: got[k] for k in ("decision", "amount") if k in got and not has_world}}

def deliver(d: dict) -> dict:
    t0 = time.time()
    s, pid, rid = db.store(), d["product_id"], str(d["request_id"])
    live = s.get(f"live:{pid}")
    run = (live or {}).get("run_id", "local")
    key = f"delivery:{run}:{pid}:{rid}"
    budget = float(os.getenv("DELIVERY_BUDGET_S", str(DELIVERY_BUDGET_S)))
    with locks[key]:
        if first := s.get(key):
            return first
        if not live:
            placeholder = pid.startswith("check") or s.get(f"placeholder:{pid}")
            return {"request_id": rid, "status": "handled" if placeholder else "rejected", "served_by_version": (live or {}).get("version", "1.0.0"),
                    "summary": "Contract check: no live product." if placeholder else "No live version for this product."}
        target = _pick_version(live, d.get("virtual_now"))
        request = {k: d.get(k) for k in ("kind", "request_id", "virtual_now", "payload")}
        url = supervisor.ensure(pid, target["dir"])  # the old process keeps running through a switch
        body = {"request": request, "world": target.get("world"), "limit": target.get("limit"), "scope": f"{run}:{pid}"}
        late_flag = [False]
        fut = _bg_pool.submit(_run_app_call, url, body, budget + 30.0, run, pid, rid, d.get("kind"),
                              target["version"], key, s, bool(target.get("world")), late_flag)
        try:
            return fut.result(timeout=budget)
        except concurrent.futures.TimeoutError:
            late_flag[0] = True
            out = {
                "request_id": rid,
                "status": "deferred",
                "served_by_version": target["version"],
                "summary": f"Processing exceeded {int(budget)}s budget; continuing in the background.",
                "ms": int((time.time() - t0) * 1000),
            }
            s.put(key, out)
            db.append("deliveries", f"{run}/deliveries.jsonl", {**out, "product_id": pid, "kind": d.get("kind"), "timed_out_budget": True})
            return out
