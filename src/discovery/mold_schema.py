DEFAULTS = {"rules": [], "kinds": {}, "defaults": [], "decisions": [], "approval_limit": None, "open_questions": []}

def normalise(mold: dict) -> dict:
    out = {**DEFAULTS, **(mold or {})}
    if not out["rules"]:
        raise ValueError("mold has no rules")
    out["defaults"] = [
        {**d, "inferred": True, "default": True} if isinstance(d, dict) else {"value": d, "inferred": True, "default": True}
        for d in out["defaults"]
    ]
    if not isinstance(out["approval_limit"], (int, float)):
        out["approval_limit"] = None
    return out
