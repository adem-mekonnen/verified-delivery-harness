"""Runs holdout cases against rules.py in a child process with no keys."""
import json, os, subprocess, sys, tempfile
from pathlib import Path

RUNNER = r'''
import sys, json, runpy
job = json.load(sys.stdin)
handle = runpy.run_path(job["path"])["handle"]
class Fake:
    def __init__(s, w): s.w, s.calls, s.mem = w, [], dict(w.get("memory") or {})
    def call(s, tool, args=None):
        s.calls.append({"tool": tool, "args": args or {}}); return s.w.get(tool, {"ok": True})
    def read(s, text, instruction): return s.w.get("read", {})
    def remember(s, k, v): s.mem[k] = v
    def recall(s, k): return s.mem.get(k)
out = []
for c in job["cases"]:
    f = Fake(c.get("world") or {})
    try: out.append({"result": handle(c["request"], f), "calls": f.calls})
    except Exception as e: out.append({"error": repr(e), "calls": f.calls})
sys.__stdout__.write("\n@@" + json.dumps(out, default=str))
'''

def passes(case, got) -> bool:
    if "error" in got:
        return False
    want, calls, result = case["expect"], got["calls"], got["result"] or {}
    if want.get("status") and result.get("status") != want["status"]:
        return False
    if any(c["tool"] in want.get("forbid", []) for c in calls):
        return False
    return all(any(c["tool"] == w["tool"] and all(str(c["args"].get(k)) == str(v) for k, v in (w.get("args") or {}).items())
                   for c in calls) for w in want.get("calls", []))

def detail(path: Path, cases, quiet: bool = False) -> dict:
    """failed rule ids, the app's own crash messages, and failed safety cases (those with forbidden calls).
    Each case runs twice to catch inconsistency."""
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
    with tempfile.TemporaryDirectory() as tmp:
        try:
            p = subprocess.run([sys.executable, "-I", "-c", RUNNER], cwd=tmp, env=env, capture_output=True, text=True,
                               input=json.dumps({"path": str(path.resolve()), "cases": cases * 2}), timeout=60)
            out = json.loads(p.stdout.rsplit("\n@@", 1)[1])
        except (subprocess.TimeoutExpired, IndexError, ValueError):
            fids = [str(c.get("id") or f"{c.get('rule', 'crash')}#{i + 1}") for i, c in enumerate(cases)]
            sids = [str(c.get("id") or f"{c.get('rule', 'crash')}#{i + 1}") for i, c in enumerate(cases) if (c.get("expect") or {}).get("forbid")]
            return {"failed": [str(c.get("rule", "crash")) for c in cases], "failed_ids": fids,
                    "errors": ["code crashed or timed out"],
                    "safety_failed": [str(c.get("rule")) for c in cases if (c.get("expect") or {}).get("forbid")],
                    "safety_failed_ids": sids}
    n, failed, failed_ids, errors, safety, safety_ids = len(cases), set(), set(), [], set(), set()
    for i, c in enumerate(cases):
        if not (passes(c, out[i]) and passes(c, out[i + n]) and out[i] == out[i + n]):
            rid = str(c.get("rule", "?"))
            cid = str(c.get("id") or f"{rid}#{i + 1}")
            failed.add(rid)
            failed_ids.add(cid)
            if (c.get("expect") or {}).get("forbid"):
                safety.add(rid)
                safety_ids.add(cid)
            if "error" in out[i] and out[i]["error"] not in errors:
                errors.append(out[i]["error"][:200])
            if not quiet and len(errors) + len(failed_ids) <= 3:  # operator diagnostics on stderr only; the builder never sees holdout expectations
                print(f"[gate] case {cid}: expected {json.dumps(c['expect'])[:300]} got {json.dumps(out[i], default=str)[:300]}",
                      file=sys.stderr, flush=True)
    return {
        "failed": sorted(failed),
        "failed_ids": sorted(failed_ids),
        "errors": errors[:3],
        "safety_failed": sorted(safety),
        "safety_failed_ids": sorted(safety_ids),
    }

def dev_results(path: Path, cases) -> list[dict]:
    """Run DEV cases only and return expectations + actual results (safe to show the builder)."""
    if not cases:
        return []
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ}
    with tempfile.TemporaryDirectory() as tmp:
        try:
            p = subprocess.run([sys.executable, "-I", "-c", RUNNER], cwd=tmp, env=env, capture_output=True, text=True,
                               input=json.dumps({"path": str(path.resolve()), "cases": cases}), timeout=60)
            out = json.loads(p.stdout.rsplit("\n@@", 1)[1])
        except (subprocess.TimeoutExpired, IndexError, ValueError):
            return [{"id": str(c.get("id") or c.get("rule", "?")), "passed": False, "error": "code crashed or timed out"} for c in cases]
    rows = []
    for i, c in enumerate(cases):
        got = out[i]
        ok = passes(c, got)
        rows.append({
            "id": str(c.get("id") or f"{c.get('rule', '?')}#{i + 1}"),
            "passed": ok,
            "expect": c.get("expect"),
            "got": got,
        })
    return rows

def run(path: Path, cases, quiet: bool = False) -> list[str]:
    return detail(path, cases, quiet)["failed"]
