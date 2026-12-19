"""python -m src.ledger.report : rebuild RELEASES.md and RESULTS.md from the ledger files only."""
import collections, json
from config import settings

def rows():
    for f in settings.records("ledger").glob("*/runs.jsonl"):
        yield from (json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip())

def main():
    settings.load_env()
    all_rows = list(rows())
    rel = ["# Releases", "", "| product | version | commit | time | run |", "|---|---|---|---|---|"]
    dep = settings.records("deploy") / "releases.jsonl"
    for r in map(json.loads, dep.read_text().splitlines() if dep.exists() else []):
        rel.append(f"| {r['product']} | {r['version']} | {r['commit']} | {r['ts']} | {r['run']} |")
    total = collections.defaultdict(lambda: [0, 0, 0, 0.0])
    for r in all_rows:
        if "ms" in r:
            t = total[(r.get("product"), r["stage"], r.get("model", "none"))]
            t[0] += 1; t[1] += r.get("ms", 0); t[2] += r.get("tokens", 0); t[3] += r.get("cost_usd", 0)
    res = ["# Results (generated from ledger/)", "", "| product | stage | model | runs | ms | tokens | USD |", "|---|---|---|---|---|---|---|"]
    res += [f"| {p} | {s} | {m} | {n} | {ms} | {tok} | {usd:.4f} |" for (p, s, m), (n, ms, tok, usd) in sorted(total.items(), key=str)]
    res += ["", "Model calls made by a live app (free-text reading) are not yet in the ledger."]
    (settings.ROOT / "RELEASES.md").write_text("\n".join(rel) + "\n", encoding="utf-8")
    (settings.ROOT / "RESULTS.md").write_text("\n".join(res) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()
