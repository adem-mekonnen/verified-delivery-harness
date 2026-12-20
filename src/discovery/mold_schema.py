import re, sys

DEFAULTS = {"rules": [], "kinds": {}, "defaults": [], "decisions": [], "approval_limit": None, "open_questions": []}

_PLACEHOLDER_RULE_RE = re.compile(r"^(unknown|no rule|placeholder|tbd|todo|n/?a)$", re.I)

def normalise(mold: dict) -> dict:
    out = {**DEFAULTS, **(mold or {})}
    raw_rules = out.get("rules") if isinstance(out.get("rules"), list) else []
    real_rules = []
    for idx, r in enumerate(raw_rules, start=1):
        if isinstance(r, dict):
            if _PLACEHOLDER_RULE_RE.match(str(r.get("id") or "").strip()):
                continue
            real_rules.append(r)
        elif isinstance(r, str) and r.strip():
            real_rules.append({"id": f"R{idx}", "text": r.strip(), "source": None})
    out["rules"] = real_rules
    if len(out["rules"]) < 4:
        print(f"[mold] WARNING: mold has only {len(out['rules'])} rule(s) (fewer than 4); continuing",
              file=sys.stderr, flush=True)
    raw_defaults = out.get("defaults") if isinstance(out.get("defaults"), list) else []
    out["defaults"] = [
        {**d, "inferred": True, "default": True} if isinstance(d, dict) else {"value": d, "inferred": True, "default": True}
        for d in raw_defaults
    ]
    if not isinstance(out["approval_limit"], (int, float)):
        out["approval_limit"] = None
    return out
