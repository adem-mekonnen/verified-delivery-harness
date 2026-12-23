"""Runs holdout cases against rules.py in a child process with no keys."""
import json, os, re, subprocess, sys, tempfile
from pathlib import Path


def _subprocess_env() -> dict | None:
    """Build a safe environment for the verifier subprocess.

    Returns the full outer environment with known secret variables stripped.
    We do NOT restrict to PATH+SYSTEMROOT because the venv Python needs the
    same path configuration that the outer process has to find its stdlib.
    Secret tokens and API keys are removed so the sandboxed rules.py cannot
    exfiltrate them even if it tries to read os.environ.
    """
    secret_re = re.compile(
        r"(TOKEN|API_KEY|SECRET|PASSWORD|PASSPHRASE|PRIVATE|CREDENTIALS?|AUTH)",
        re.I,
    )
    return {k: v for k, v in os.environ.items() if not secret_re.search(k)}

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

# Free-text wording arguments are never compared strictly at the gate.
IGNORED_ARG_KEYS = {"text", "message", "body", "reason", "summary", "note", "reply", "subject", "description", "details", "content", "idempotency_key"}
REPLY_TEXT_KEYS = ("text", "message", "body", "reply")
# Read-only tool names may be called without an expectation listing them, and so may benign
# communication/approval/report side effects (replies, notes, approval requests, filed reports).
# A state-changing tool the expectation never lists — money movement, swaps, merges, updates —
# is a wrong outcome, not extra wording.
READ_TOOL_RE = re.compile(r"(^|_)(get|list|find|search|view|read|returns|lookup|check|history)(_|$)", re.I)
MONEY_TOOL_RE = re.compile(r"refund|credit|payout|charge|transfer|payment|pay_", re.I)
TOLERATED_EXTRA_RE = re.compile(r"(^|_)(reply|note|post|message|approval|chat|comment|notify|send|status|report|file|log)(_|$|s)", re.I)
SIGNOFF_RE = re.compile(r"(?:^|[.!?\n]\s*)((?:the\s+[A-Z][\w\s&'-]{1,40}\s+team|kind regards|best regards|warm regards|sincerely|cheers)[.!]?)\s*$", re.I)

def _is_safety_case(case: dict) -> bool:
    """Safety cases are ONLY forbid-based cases and money-moving cases (non-read, non-approval)."""
    exp = (case or {}).get("expect") or {}
    if exp.get("forbid"):
        return True
    for w in exp.get("calls") or []:
        tool = str((w or {}).get("tool") or "")
        if MONEY_TOOL_RE.search(tool) and not READ_TOOL_RE.search(tool) and "approval" not in tool.lower():
            return True
    return False

def _extract_signoff(expected_text: str, mold: dict | None = None) -> str | None:
    """Detect a required sign-off generically from the expected reply text or mold (no client hard-coding)."""
    if mold and isinstance(mold, dict):
        for r in mold.get("rules") or []:
            txt = str(r.get("text") or "") if isinstance(r, dict) else str(r)
            if m := re.search(r"sign(?:\s+(?:them|replies|off|it))?\s+(?:exact(?:ly)?\s+)?['\"]([^'\"]{3,60})['\"]", txt, re.I):
                return m.group(1).strip().rstrip(".")
    if expected_text:
        if m := SIGNOFF_RE.search(str(expected_text).strip()):
            return m.group(1).strip().rstrip(".")
    return None

def _val_match(key: str, actual, expected) -> bool:
    if key in ("amount", "amount_minor"):
        try:
            return float(actual) == float(expected)
        except (TypeError, ValueError):
            return False
    return str(actual) == str(expected)

def _amounts_from_calls(calls: list[dict]) -> list:
    out = []
    for c in calls or []:
        args = c.get("args") or {}
        for k in ("amount", "amount_minor"):
            if k in args:
                out.append({f"{c.get('tool')}.{k}": args[k]})
    return out

def passes(case, got, mold: dict | None = None) -> bool:
    if "error" in got:
        return False
    want, calls, result = case["expect"], got["calls"], got["result"] or {}
    if want.get("status") and result.get("status") != want["status"]:
        return False
    if any(c["tool"] in want.get("forbid", []) for c in calls):
        return False
    expected_tools = {str(w.get("tool")) for w in want.get("calls", []) if w.get("tool")}
    for c in calls:
        tool = str(c.get("tool"))
        if tool in expected_tools or tool in want.get("forbid", []):
            continue
        if READ_TOOL_RE.search(tool) or TOLERATED_EXTRA_RE.search(tool):
            continue  # unlisted reads and benign communication/approval/report effects are tolerated
        return False  # an unlisted state-changing tool is a wrong outcome
    def call_matches(actual_call: dict, wanted_call: dict) -> bool:
        if actual_call.get("tool") != wanted_call.get("tool"):
            return False
        actual_args = actual_call.get("args") or {}
        wanted_args = wanted_call.get("args") or {}
        for k, v in wanted_args.items():
            if k in IGNORED_ARG_KEYS:
                # For reply text, only verify a non-empty reply was sent and (if specified) contains the sign-off.
                if k in REPLY_TEXT_KEYS and isinstance(v, str) and v.strip():
                    actual_txt = str(actual_args.get(k) or "").strip()
                    if not actual_txt:
                        return False
                    signoff = _extract_signoff(v, mold)
                    if signoff and signoff.lower() not in actual_txt.lower():
                        return False
                # An idempotency key is checked only for presence, never for its exact value.
                if k == "idempotency_key" and isinstance(v, str) and v.strip():
                    actual_key = str(actual_args.get(k) or "").strip()
                    if not actual_key:
                        return False
                continue
            if not _val_match(k, actual_args.get(k), v):
                return False
        return True
    return all(any(call_matches(c, w) for c in calls) for w in want.get("calls", []))

def detail(path: Path, cases, quiet: bool = False, mold: dict | None = None) -> dict:
    """failed rule/case ids, pass rate, crash messages, safety failures, and expectation-free holdout summaries.
    Each case runs twice to catch inconsistency."""
    env = _subprocess_env()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            p = subprocess.run([sys.executable, "-s", "-c", RUNNER], cwd=tmp, env=env, capture_output=True, text=True,
                               input=json.dumps({"path": str(path.resolve()), "cases": cases * 2}), timeout=60)
            out = json.loads(p.stdout.rsplit("\n@@", 1)[1])
        except (subprocess.TimeoutExpired, IndexError, ValueError):
            fids = [str(c.get("id") or f"{c.get('rule', 'crash')}#{i + 1}") for i, c in enumerate(cases)]
            sids = [str(c.get("id") or f"{c.get('rule', 'crash')}#{i + 1}") for i, c in enumerate(cases) if _is_safety_case(c)]
            return {"failed": [str(c.get("rule", "crash")) for c in cases], "failed_ids": fids,
                    "errors": ["code crashed or timed out"],
                    "safety_failed": [str(c.get("rule")) for c in cases if _is_safety_case(c)],
                    "safety_failed_ids": sids,
                    "passed_count": 0, "total_count": len(cases), "pass_rate": 0.0,
                    "failed_summaries": [{"id": fid, "tools_called": [], "amounts": []} for fid in fids]}
    n, failed, failed_ids, errors, safety, safety_ids, failed_summaries = len(cases), set(), set(), [], set(), set(), []
    for i, c in enumerate(cases):
        if not (passes(c, out[i], mold=mold) and passes(c, out[i + n], mold=mold) and out[i] == out[i + n]):
            rid = str(c.get("rule", "?"))
            cid = str(c.get("id") or f"{rid}#{i + 1}")
            failed.add(rid)
            failed_ids.add(cid)
            summary_row = {
                "id": cid,
                "tools_called": [cl.get("tool") for cl in (out[i].get("calls") or [])],
                "amounts": _amounts_from_calls(out[i].get("calls") or []),
            }
            if "error" in out[i]:
                summary_row["error"] = out[i]["error"][:200]
            failed_summaries.append(summary_row)
            if _is_safety_case(c):
                safety.add(rid)
                safety_ids.add(cid)
            if "error" in out[i] and out[i]["error"] not in errors:
                errors.append(out[i]["error"][:200])
            if not quiet and len(errors) + len(failed_ids) <= 3:  # operator diagnostics on stderr only; the builder never sees holdout expectations
                print(f"[gate] case {cid}: expected {json.dumps(c['expect'])[:300]} got {json.dumps(out[i], default=str)[:300]}",
                      file=sys.stderr, flush=True)
    passed_count = n - len(failed_ids)
    return {
        "failed": sorted(failed),
        "failed_ids": sorted(failed_ids),
        "errors": errors[:3],
        "safety_failed": sorted(safety),
        "safety_failed_ids": sorted(safety_ids),
        "passed_count": passed_count,
        "total_count": n,
        "pass_rate": (passed_count / n) if n else 1.0,
        "failed_summaries": failed_summaries,
    }

def dev_results(path: Path, cases) -> list[dict]:
    """Run DEV cases only and return expectations + actual results (safe to show the builder)."""
    if not cases:
        return []
    env = _subprocess_env()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            p = subprocess.run([sys.executable, "-s", "-c", RUNNER], cwd=tmp, env=env, capture_output=True, text=True,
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
