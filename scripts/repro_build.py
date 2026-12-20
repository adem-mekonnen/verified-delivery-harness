"""Offline build reproducer: replays mold -> examine -> implement -> gate from saved
interview answers and workspaces/<product>/world_samples.json.

Uses FAKE models by default (zero API calls, zero cost). Pass --real to call configured
models via plugins/pi_router/router.py. Writes deploy/gate_diagnosis.md and prints
gate verdict counts.

Usage:
    python scripts/repro_build.py [product]
    python scripts/repro_build.py larkspur-order-1 --real --attempts 5
"""
import argparse, json, os, sys, tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import yaml
from config import settings
from src.builder import coder
from src.discovery import generator as mold_gen
from src.examiner import generator as exam_gen, verifier
from plugins.pi_router import router

VERDICTS = (
    "missing read tool or wrong args",
    "wrong amount",
    "wrong status",
    "crash",
    "wording-only",
)


def _load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    return rows


def _load_world_samples(path: Path, holdouts: list[dict]) -> tuple[dict, list[dict], dict, bool]:
    """Return (brief, tools, samples, existed)."""
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and ("tools" in raw or "samples" in raw or "brief" in raw):
            return raw.get("brief") or {}, raw.get("tools") or [], raw.get("samples") or {}, True
        if isinstance(raw, dict):
            return {}, [], raw, True
    # Derive minimal tool list from saved holdouts when world_samples.json is absent.
    tool_names: dict[str, set[str]] = {}
    for c in holdouts:
        for k in (c.get("world") or {}):
            if k not in ("read", "memory"):
                tool_names.setdefault(k, set())
        exp = c.get("expect") or {}
        for wc in exp.get("calls") or []:
            tname = wc.get("tool")
            if tname:
                arg_keys = tool_names.setdefault(tname, set())
                arg_keys.update((wc.get("args") or {}).keys())
        for ftool in exp.get("forbid") or []:
            tool_names.setdefault(ftool, set())
    tools = [
        {"name": name, "description": "", "input": {"type": "object", "properties": {k: {} for k in sorted(keys)}}}
        for name, keys in sorted(tool_names.items())
    ]
    return {}, tools, {}, False


def _latest_holdouts(product: str, override: str | None) -> tuple[Path | None, list[dict]]:
    if override:
        p = Path(override)
        return (p, json.loads(p.read_text(encoding="utf-8"))) if p.exists() else (None, [])
    hroot = settings.holdouts() / product
    files = sorted(hroot.glob("holdouts_*.json"))
    if not files:
        alt = ROOT.parent / "verified-delivery-holdouts" / product
        files = sorted(alt.glob("holdouts_*.json"))
    if not files:
        return None, []
    p = files[-1]
    return p, json.loads(p.read_text(encoding="utf-8"))


def _strict_pass(case: dict, got: dict) -> bool:
    if "error" in got:
        return False
    want, calls, result = case.get("expect") or {}, got.get("calls") or [], got.get("result") or {}
    if want.get("status") and result.get("status") != want["status"]:
        return False
    if any(c.get("tool") in (want.get("forbid") or []) for c in calls):
        return False
    return all(
        any(
            c.get("tool") == w.get("tool")
            and all(str((c.get("args") or {}).get(k)) == str(v) for k, v in (w.get("args") or {}).items())
            for c in calls
        )
        for w in (want.get("calls") or [])
    )


def _classify_case(case: dict, got: dict, mold: dict | None) -> tuple[str, str]:
    if "error" in got:
        return "crash", str(got["error"])[:120]
    loose_ok = verifier.passes(case, got, mold=mold)
    strict_ok = _strict_pass(case, got)
    if loose_ok and strict_ok:
        return "passed", "ok"
    if loose_ok and not strict_ok:
        return "wording-only", "status/tools/ids/amounts match; only reply wording/reason differs"

    exp = case.get("expect") or {}
    exp_calls = exp.get("calls") or []
    got_calls = got.get("calls") or []
    exp_tools = [c.get("tool") for c in exp_calls if c.get("tool")]
    got_tools = [c.get("tool") for c in got_calls if c.get("tool")]
    got_status = (got.get("result") or {}).get("status")
    exp_status = exp.get("status")

    # Check forbidden tool called
    forbid_hit = [t for t in got_tools if t in (exp.get("forbid") or [])]
    if forbid_hit:
        return "missing read tool or wrong args", f"forbidden tool called: {forbid_hit}"

    # Check missing expected tool or unexpected state-changing tool
    missing_tools = [t for t in exp_tools if t not in got_tools]
    if missing_tools:
        return "missing read tool or wrong args", f"missing tools {missing_tools}; got {got_tools}"

    # Check numeric amount mismatch when expected tool was called
    for wc in exp_calls:
        wtool = wc.get("tool")
        wargs = wc.get("args") or {}
        matching = [gc for gc in got_calls if gc.get("tool") == wtool]
        if not matching:
            return "missing read tool or wrong args", f"missing call {wtool}"
        for ak in ("amount", "amount_minor"):
            if ak in wargs:
                if not any(verifier._val_match(ak, (gc.get("args") or {}).get(ak), wargs[ak]) for gc in matching):
                    actual_vals = [(gc.get("args") or {}).get(ak) for gc in matching]
                    return "wrong amount", f"{wtool}.{ak}: expected {wargs[ak]}, got {actual_vals}"

    # Check non-amount argument mismatch
    for wc in exp_calls:
        wtool = wc.get("tool")
        wargs = {k: v for k, v in (wc.get("args") or {}).items() if k not in verifier.IGNORED_ARG_KEYS}
        matching = [gc for gc in got_calls if gc.get("tool") == wtool]
        if not any(all(verifier._val_match(k, (gc.get("args") or {}).get(k), v) for k, v in wargs.items()) for gc in matching):
            return "missing read tool or wrong args", f"wrong args on {wtool}"

    # Tools & args match; check if only status differs
    if exp_status and got_status != exp_status:
        return "wrong status", f"expected status={exp_status}, got status={got_status}"

    return "missing read tool or wrong args", f"unlisted side-effect or mismatch: got_tools={got_tools}"


def _install_fake_models(saved_mold: dict, saved_holdouts: list[dict], replay_code: str):
    """Install deterministic offline fake router hooks (zero network/API calls)."""
    def fake_ask(role, system, user, timeout=0, attempts=None):
        if "independent QA reviewer" in system:
            return {"drop": [], "fix": []}, {"model": "fake-reviewer", "tokens": 0, "cost_usd": 0.0}
        if role == "MOLD":
            if saved_mold and saved_mold.get("rules"):
                return saved_mold, {"model": "fake-mold", "tokens": 0, "cost_usd": 0.0}
            return {
                "rules": [{"id": "R1", "text": "Default replayed rule", "source": None}],
                "approval_limit": None,
                "defaults": [{"value": "escalate unclear requests", "reason": "fake repro", "inferred": True, "default": True}],
            }, {"model": "fake-mold", "tokens": 0, "cost_usd": 0.0}
        if role == "EXAMINER":
            return {"cases": saved_holdouts}, {"model": "fake-examiner", "tokens": 0, "cost_usd": 0.0}
        return {}, {"model": "fake", "tokens": 0, "cost_usd": 0.0}

    def fake_ask_code(role, system, user, timeout=0):
        return replay_code, {"model": "fake-builder", "tokens": 0, "cost_usd": 0.0}

    router.ask = fake_ask
    router.ask_code = fake_ask_code


def _fmt_calls(calls: list[dict]) -> str:
    parts = []
    for c in calls or []:
        a = {k: (v[:35] + "…" if isinstance(v, str) and len(v) > 35 else v)
             for k, v in (c.get("args") or {}).items() if k != "idempotency_key"}
        parts.append(f"`{c.get('tool')}({json.dumps(a, ensure_ascii=False)})`")
    return ", ".join(parts) or "(none)"


def _fmt_amounts(calls: list[dict]) -> str:
    vals = []
    for c in calls or []:
        a = c.get("args") or {}
        for k in ("amount", "amount_minor"):
            if k in a:
                vals.append(f"{c.get('tool')}.{k}={a[k]}")
    return ", ".join(vals) or "-"


def run_repro(product: str, use_real: bool = False, attempts: int = 5, out_path: Path | None = None,
              conv_override: str | None = None, samples_override: str | None = None,
              holdouts_override: str | None = None, code_override: str | None = None) -> dict:
    if use_real:
        settings.load_env()

    conv_path = Path(conv_override) if conv_override else ROOT / "conversations" / f"{product}.jsonl"
    samples_path = Path(samples_override) if samples_override else ROOT / "workspaces" / product / "world_samples.json"
    holdouts_path, saved_holdouts = _latest_holdouts(product, holdouts_override)
    answers = _load_jsonl(conv_path)
    brief, tools, samples, samples_existed = _load_world_samples(samples_path, saved_holdouts)

    saved_mold_path = ROOT / "workspaces" / product / "mold.yaml"
    saved_mold = yaml.safe_load(saved_mold_path.read_text(encoding="utf-8")) if saved_mold_path.exists() else {}

    if code_override:
        replay_code = Path(code_override).read_text(encoding="utf-8")
    else:
        best_path = ROOT / "workspaces" / product / "rules_best_attempt.py"
        rules_path = ROOT / "workspaces" / product / "rules.py"
        if best_path.exists():
            replay_code = best_path.read_text(encoding="utf-8")
        elif rules_path.exists():
            replay_code = rules_path.read_text(encoding="utf-8")
        else:
            replay_code = 'def handle(request, world):\n    return {"status": "deferred", "summary": "no saved rules.py"}\n'

    orig_ask, orig_ask_code = router.ask, router.ask_code
    prev_env = {k: os.environ.get(k) for k in ("SIMHOURS_WORKDIR", "PY_DATA_DIR", "HOLDOUTS_DIR")}

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        tmp_path = Path(tmp)
        os.environ["SIMHOURS_WORKDIR"] = str(tmp_path)
        os.environ["PY_DATA_DIR"] = str(tmp_path / "data")
        os.environ["HOLDOUTS_DIR"] = str(tmp_path / "holdouts")
        try:
            if not use_real:
                os.environ["EXAMINER_MODEL"] = "fake-examiner"
                os.environ["EXAMINER_REVIEW_MODEL"] = "fake-reviewer"
                _install_fake_models(saved_mold, saved_holdouts, replay_code)

            # Stage 1: mold
            context = {
                "request": f"Replay saved build for {product}",
                "brief": brief,
                "interview": answers,
                "world_tools": tools,
                "samples": samples,
            }
            mold, _ = mold_gen.make_mold(context)

            # Stage 2: examine
            if use_real:
                cases, _ = exam_gen.make_cases(mold, tools, interview=answers)
            else:
                cases = exam_gen.assign_ids(saved_holdouts) if saved_holdouts else []
            if not cases:
                cases = [{
                    "id": "R1#1", "rule": "R1",
                    "request": {"kind": "message", "request_id": "repro-1", "payload": {"text": "hello"}},
                    "world": {"read": {"ok": True}},
                    "expect": {"status": "handled"},
                }]

            # Stage 3: implement
            code, feedback, static_err = "", "", ""
            rules_file = tmp_path / "rules.py"
            best_code = None
            best_score = None
            for attempt in range(max(1, attempts)):
                code, _ = coder.write_code(mold, tools, best_code or code, feedback, interview=answers)
                try:
                    coder.check_source(code, tools if samples_existed else None)
                except (ValueError, SyntaxError) as e:
                    static_err = str(e)
                    feedback = f"static check failed: {e}"
                    continue
                rules_file.write_text(code, encoding="utf-8")
                d = verifier.detail(rules_file, cases, quiet=True, mold=mold)
                score = (len(d["safety_failed"]), len(d["failed_ids"]), attempt)
                if best_score is None or score < best_score:
                    best_score = score
                    best_code = code
                if not d["failed_ids"]:
                    break
                feedback = (f"failed holdout cases: {d.get('failed_summaries')}; "
                            + (f"errors: {d['errors']}" if d["errors"] else ""))
                if not use_real:
                    break  # deterministic fake model returns the same code every attempt

            if best_code is not None:
                rules_file.write_text(best_code, encoding="utf-8")
            elif not rules_file.exists():
                rules_file.write_text(code, encoding="utf-8")

            # Stage 4: gate diagnosis
            rows = verifier.dev_results(rules_file, cases)
            diag_rows = []
            counts = Counter()
            for c, r in zip(cases, rows):
                verdict, note = _classify_case(c, r["got"], mold)
                counts[verdict] += 1
                diag_rows.append((c, r["got"], verdict, note))
        finally:
            router.ask, router.ask_code = orig_ask, orig_ask_code
            for k, v in prev_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    report_path = out_path or (ROOT / "deploy" / "gate_diagnosis.md")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Gate Diagnosis (Offline Repro)",
        "",
        f"- Product: `{product}`",
        f"- Mode: `{'real' if use_real else 'fake'}`",
        f"- Conversations: `{conv_path.name}` ({len(answers)} rows)",
        f"- World samples: `{samples_path.name}` ({'found' if samples_existed else 'missing; derived from holdouts'})",
        f"- Holdouts: `{holdouts_path.name if holdouts_path else 'synthetic'}` ({len(cases)} cases)",
        f"- Static check error: `{static_err or 'none'}`",
        "",
        "## Verdict Counts",
        "",
        "| Verdict | Count |",
        "|---|---:|",
    ]
    for v in (*VERDICTS, "passed"):
        lines.append(f"| {v} | {counts.get(v, 0)} |")
    lines.append(f"| **Total** | **{len(diag_rows)}** |")
    lines.extend([
        "",
        "## Per-Case Results",
        "",
        "| Case ID | Expected Tools & Amounts | Actual Tools & Status | Verdict | Notes |",
        "|---|---|---|---|---|",
    ])
    for c, got, verdict, note in diag_rows:
        exp = c.get("expect") or {}
        exp_str = f"status=`{exp.get('status')}`; calls={_fmt_calls(exp.get('calls'))}; amounts={_fmt_amounts(exp.get('calls'))}; forbid={exp.get('forbid') or []}"
        got_str = f"status=`{(got.get('result') or {}).get('status')}`; calls={_fmt_calls(got.get('calls'))}; amounts={_fmt_amounts(got.get('calls'))}"
        lines.append(f"| `{c.get('id')}` | {exp_str.replace('|', '/')} | {got_str.replace('|', '/')} | {verdict} | {note.replace('|', '/')} |")
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Print verdict counts in exactly 3 summary lines.
    print(f"[repro_build] product={product} mode={'real' if use_real else 'fake'} total={len(diag_rows)} passed={counts.get('passed', 0)} report={report_path}")
    print(
        f"missing read tool or wrong args: {counts.get('missing read tool or wrong args', 0)} | "
        f"wrong amount: {counts.get('wrong amount', 0)} | "
        f"wrong status: {counts.get('wrong status', 0)}"
    )
    print(
        f"crash: {counts.get('crash', 0)} | "
        f"wording-only: {counts.get('wording-only', 0)}"
    )
    return {"counts": dict(counts), "total": len(diag_rows), "report": str(report_path)}


def main():
    ap = argparse.ArgumentParser(description="Replay mold, examine, implement and gate offline.")
    ap.add_argument("product", nargs="?", default="larkspur-order-1")
    ap.add_argument("--real", action="store_true", help="Call real configured models (default: fake offline replay).")
    ap.add_argument("--attempts", type=int, default=5)
    ap.add_argument("--out", default=None, help="Output markdown path (default: deploy/gate_diagnosis.md).")
    ap.add_argument("--conversations", default=None)
    ap.add_argument("--samples", default=None)
    ap.add_argument("--holdouts", default=None)
    ap.add_argument("--code", default=None)
    args = ap.parse_args()
    run_repro(
        args.product,
        use_real=args.real,
        attempts=args.attempts,
        out_path=Path(args.out) if args.out else None,
        conv_override=args.conversations,
        samples_override=args.samples,
        holdouts_override=args.holdouts,
        code_override=args.code,
    )


if __name__ == "__main__":
    raise SystemExit(main())
