"""Rehearse the build and the gate on your own machine. Costs model calls, never a Sim Hours attempt.
    python scripts/dry_gate.py larkspur-order-1            # examiner + builder + gate, up to 4 builder attempts
    python scripts/dry_gate.py larkspur-order-1 --reuse    # keep the examiner's cases from the last rehearsal
Needs data/survey-<product>.json (saved by any real run) and mold/<product>-<version>.yaml."""
import argparse, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import yaml
from config import settings
settings.load_env()
from src.builder import coder
from src.examiner import generator, verifier

ap = argparse.ArgumentParser()
ap.add_argument("product"); ap.add_argument("--reuse", action="store_true"); ap.add_argument("--attempts", type=int, default=4)
a = ap.parse_args()
survey = ROOT / "data" / f"survey-{a.product}.json"
if not survey.exists():
    sys.exit(f"{survey} is missing: run the real order once (it is saved at the start of discovery), then rehearse.")
tools = json.loads(survey.read_text(encoding="utf-8"))["tools"]
molds = sorted((ROOT / "mold").glob(f"{a.product}-*.yaml"))
if not molds:
    sys.exit(f"no mold for {a.product} in mold/")
mold = yaml.safe_load(molds[-1].read_text(encoding="utf-8"))
cases_file, code_file = ROOT / "data" / f"dry-cases-{a.product}.json", ROOT / "data" / f"dry-rules-{a.product}.py"
if a.reuse and cases_file.exists():
    cases = json.loads(cases_file.read_text(encoding="utf-8"))
else:
    cases, _ = generator.make_cases(mold, tools)
    cases_file.write_text(json.dumps(cases, indent=1), encoding="utf-8")
print(f"{len(cases)} cases for rules: {sorted({c['rule'] for c in cases})}")
code, feedback, failed = "", "", ["not built"]
for n in range(a.attempts):
    code, _ = coder.write_code(mold, tools, code, feedback)
    try:
        coder.check_source(code)
    except (ValueError, SyntaxError) as e:
        feedback = f"static check: {e}"; print(f"attempt {n+1}: {feedback}"); continue
    code_file.write_text(code, encoding="utf-8")
    d = verifier.detail(code_file, cases)
    failed = d["failed"]
    print(f"attempt {n+1}: failed rules {failed or 'NONE'}  errors {d['errors']}")
    if not failed:
        break
    feedback = f"failed rules: {failed}; errors: {d['errors']}"
print("GATE WOULD PASS" if not failed else f"GATE WOULD BLOCK: {failed}")
print(f"cases: {cases_file}\ncode:  {code_file}")
