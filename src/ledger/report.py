"""python -m src.ledger.report : rebuild RELEASES.md and RESULTS.md from ledger/deploy/deliveries files only."""
import collections, json, statistics
from config import settings

def _load_jsonl(path):
    if path.exists():
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    return []

def rows():
    for f in sorted(settings.records("ledger").glob("*/runs.jsonl")):
        yield from _load_jsonl(f)

def _release_line(r: dict) -> str:
    ts, prod, ver = r.get("ts"), r.get("product"), r.get("version")
    sha, run = str(r.get("commit") or "")[:12], r.get("run") or "local"
    status = r.get("gate_status") or ("gate_failed" if r.get("gate_failed") else "passed")
    if status == "gate_partial":
        detail = (f"**ungated / gate_partial** ({r.get('failed_ids') or []} failed case ids; "
                  "all safety cases passed)")
    elif r.get("change_rejected"):
        detail = (f"**change_rejected / kept previous live** (stage `{r.get('failed_stage')}`; "
                  f"failed ids {r.get('failed_ids') or []})")
    elif status == "gate_failed":
        detail = (f"**ungated / gate_failed** (stage: `{r.get('failed_stage') or 'gate'}`; "
                  f"failed case ids: {r.get('failed_ids') or r.get('failed_rules') or []}; "
                  "safe escalate-only fallback, no money moved)")
    else:
        detail = "**gated / passed**"
    if run == "local":
        detail += " — local rehearsal with a fake model, not a Sim Hours run"
    return f"- {ts} `{prod}` `{ver}` commit `{sha}` {detail} (run `{run}`)"

def _stage_totals(all_rows):
    total = collections.defaultdict(lambda: [0, 0, 0, 0.0])
    for r in all_rows:
        if "ms" in r:
            t = total[(r.get("product"), r["stage"], r.get("model", "none"))]
            t[0] += 1; t[1] += r.get("ms", 0); t[2] += r.get("tokens", 0); t[3] += r.get("cost_usd", 0)
    return total

def _change_rows(all_rows, releases):
    out = []
    rel_by_key = {(r.get("product"), r.get("version")): r for r in releases}
    for r in all_rows:
        stage = r.get("stage")
        if stage in ("change_rejected", "release_partial", "release", "release_ungated") and r.get("version"):
            key = (r.get("product"), r["version"])
            rel = rel_by_key.get(key, {})
            minor = int(str(rel.get("version", "0.0.0")).split(".")[1] or 0)
            out.append({
                "product": r.get("product"), "order": r.get("order"),
                "version": r["version"], "outcome": stage,
                "accepted_change": stage != "change_rejected" and minor > 0,
                "kept_version": r.get("kept_version", ""), "elapsed_s": r.get("elapsed_s", ""),
                "commit": str(rel.get("commit") or "")[:12], "ts": r.get("ts", ""),
            })
    return out

def _delivery_rows():
    out = []
    for f in sorted(settings.records("deliveries").glob("*/deliveries.jsonl")):
        run = f.parent.name
        rows_ = _load_jsonl(f)
        ms = [r.get("ms") for r in rows_ if isinstance(r.get("ms"), (int, float))]
        out.append({
            "run": run, "deliveries": len(rows_),
            "with_latency": len(ms),
            "avg_ms": int(statistics.mean(ms)) if ms else "",
            "max_ms": int(max(ms)) if ms else "",
            "budget_timeouts": sum(1 for r in rows_ if r.get("timed_out_budget")),
            "deferred": sum(1 for r in rows_ if r.get("status") == "deferred"),
        })
    return out

def _routing_changes(all_rows):
    """A routing change is a stage whose model differs from its previous run for that product."""
    reasons = {(r.get("key")): r.get("reason") for r in _load_jsonl(settings.records("deploy") / "routing_reasons.jsonl")}
    seq = collections.defaultdict(list)
    for r in all_rows:
        if r.get("model") and r.get("stage"):
            seq[(r.get("product"), r["stage"])].append(r)
    per = collections.defaultdict(list)
    for r in all_rows:
        if "ms" in r and r.get("stage"):
            per[(r.get("product"), r["stage"], r.get("model", "none"))].append(r)
    out = []
    for (product, stage), runs in seq.items():
        prev = None
        for r in runs:
            model = r["model"]
            if prev is not None and model != prev:
                def agg(m):
                    rs = per.get((product, stage, m)) or []
                    return (int(statistics.mean([x.get("ms", 0) for x in rs])) if rs else "",
                            int(statistics.mean([x.get("tokens", 0) for x in rs])) if rs else "")
                b_ms, b_tok = agg(prev); a_ms, a_tok = agg(model)
                out.append({
                    "product": product, "stage": stage, "from": prev, "to": model,
                    "reason": reasons.get(f"{product}:{stage}:{model}")
                    or "model rotation/fallback or env override (no operator note recorded)",
                    "before": f"{b_ms} ms/{b_tok} tok avg", "after": f"{a_ms} ms/{a_tok} tok avg",
                })
            prev = model
    return out

def main():
    # Standalone use (`python -m src.ledger.report`) must read .env; inside tests the
    # caller wraps this in an env snapshot so operator config cannot leak between tests.
    settings.load_env()
    all_rows = list(rows())
    releases = _load_jsonl(settings.records("deploy") / "releases.jsonl")
    rel = ["# Releases", ""]
    rel += [_release_line(r) for r in releases] or ["_No releases recorded in deploy/releases.jsonl._"]
    total = _stage_totals(all_rows)
    res = ["# Results (generated from ledger/, deploy/ and deliveries/)", "",
           "## Cost and time per stage", "",
           "| product | stage | model | runs | total ms | tokens | USD |", "|---|---|---|---|---|---|---|"]
    res += [f"| {p} | {s} | {m} | {n} | {ms} | {tok} | {usd:.4f} |"
            for (p, s, m), (n, ms, tok, usd) in sorted(total.items(), key=str)]
    changes = _change_rows(all_rows, releases)
    res += ["", "## Per accepted change", "",
            "| product | order | version | outcome | accepted | kept_version | elapsed_s | commit |", "|---|---|---|---|---|---|---|---|"]
    res += [f"| {c['product']} | {c['order']} | {c['version']} | {c['outcome']} | {c['accepted_change']} | "
            f"{c['kept_version']} | {c['elapsed_s']} | `{c['commit']}`" for c in changes] or ["_No change orders recorded._"]
    deliveries = _delivery_rows()
    res += ["", "## Per delivery (per run)", "",
            "| run | deliveries | with_latency | avg ms | max ms | budget timeouts | deferred |", "|---|---|---|---|---|---|---|"]
    res += [f"| {d['run']} | {d['deliveries']} | {d['with_latency']} | {d['avg_ms']} | {d['max_ms']} | "
            f"{d['budget_timeouts']} | {d['deferred']}" for d in deliveries] or ["_No deliveries recorded._"]
    routing = _routing_changes(all_rows)
    res += ["", "## Routing changes", "",
            "| product | stage | from | to | reason | effect (before -> after) |", "|---|---|---|---|---|---|"]
    res += [f"| {c['product']} | {c['stage']} | {c['from']} | {c['to']} | {c['reason']} | {c['before']} -> {c['after']}"
            for c in routing] or ["_No routing changes recorded._"]
    res += ["", "Delivery rows recorded before latency logging carry no ms; runs served after that change do.",
            "Model calls made by a live app (free-text reading) are not yet in the ledger.",
            "Costs are 0.0000 until plugins/pi_router/pricing.json has prices for the models used."]
    (settings.work() / "RELEASES.md").write_text("\n".join(rel) + "\n", encoding="utf-8")
    (settings.work() / "RESULTS.md").write_text("\n".join(res) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()
