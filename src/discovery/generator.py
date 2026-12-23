import json, re
from plugins.pi_router import router
from src.discovery.mold_schema import normalise

SYSTEM = """Write a COMPACT JSON mold (specification) for a request-handling app from the request, brief, deduplicated
interview answers and tools. Keep strings terse and omit boilerplate or markdown. Keys:
rules ([{id, text, source}]), kinds ({kind: {fields, do}}), decisions ([]), approval_limit (number in tool unit or null),
defaults ([{value, reason, inferred: true, default: true}]), open_questions ([]).
Include EVERY confirmed rule in rules with source set to the persona who said it.
Mark EVERY gap you filled yourself inside defaults with inferred: true and default: true.
If assumed_defaults is provided, add one entry per topic to defaults with inferred: true, default: true,
assumed_default: true, and value = "assumed: <reasonable default for the topic>".
Preserve EVERY exact number, date, cutoff, time zone, name, channel, currency unit, and exception from the answers.
If current_mold is given, apply only the change and state the virtual time each new rule takes effect: use the exact virtual time
from the change text (or the change order's virtual_now when the text gives none). Never invent relative phrasings such as
"two changes from now" or "next season"; every new rule carries an explicit effective_from virtual time, and rules without one
apply from the change order's virtual_now."""

_FILLER_RE = re.compile(r"what would you like to know\??\s*$", re.I)

def _answer_text(ans) -> str:
    if isinstance(ans, dict):
        val = ans.get("reply") or ans.get("answer") or ans.get("text") or ans
    else:
        val = ans
    return re.sub(r"\s+", " ", str(val)).strip()

def _short_q(q: str, limit: int = 80) -> str:
    q = re.sub(r"\s+", " ", str(q or "")).strip()
    return q if len(q) <= limit else q[:limit - 1].rstrip() + "…"

def _compact_context(context: dict) -> dict:
    """Shrink context under ~12k tokens: deduplicate answers per persona, shorten questions, compact tool schemas."""
    by_persona: dict[str, list[dict]] = {}
    seen_per_persona: dict[str, set[str]] = {}
    for row in context.get("interview") or []:
        if not isinstance(row, dict):
            continue
        p = str(row.get("persona") or row.get("persona_id") or "unknown")
        ans = _answer_text(row.get("answer"))
        if not ans or ans.startswith("no answer") or _FILLER_RE.search(ans):
            continue
        norm_key = ans.lower()
        seen = seen_per_persona.setdefault(p, set())
        if norm_key in seen:
            continue
        seen.add(norm_key)
        by_persona.setdefault(p, []).append({"q": _short_q(row.get("question", "")), "a": ans})

    tools_compact = []
    for t in context.get("world_tools") or []:
        if not isinstance(t, dict):
            continue
        inp = t.get("input") or {}
        props = inp.get("properties") if isinstance(inp.get("properties"), dict) else {}
        tools_compact.append({
            "name": t.get("name", ""),
            "desc": re.sub(r"\s+", " ", str(t.get("description", ""))).strip()[:140],
            "req": inp.get("required") or [],
            "args": list(props.keys()),
        })

    samples_compact = {
        k: re.sub(r"\s+", " ", str(v)).strip()[:600]
        for k, v in (context.get("samples") or {}).items()
    }

    brief = context.get("brief") or {}
    if isinstance(brief, dict):
        people = [
            {k: p[k] for k in ("id", "persona_id", "name", "role") if p.get(k)}
            for p in (brief.get("personas") or brief.get("people") or []) if isinstance(p, dict)
        ]
        brief_compact = {k: v for k, v in brief.items() if k not in ("personas", "people")}
        if people:
            brief_compact["people"] = people
    else:
        brief_compact = brief

    out = {
        "request": context.get("request", ""),
        "brief": brief_compact,
        "answers_by_persona": by_persona,
        "tools": tools_compact,
    }
    if samples_compact:
        out["samples"] = samples_compact
    if context.get("current_mold"):
        out["current_mold"] = context["current_mold"]
    if context.get("virtual_now"):
        out["virtual_now"] = context["virtual_now"]
    if context.get("note"):
        out["note"] = context["note"]
    # Pass through assumed_defaults from interview metadata so MOLD marks them
    if context.get("assumed_defaults"):
        out["assumed_defaults"] = context["assumed_defaults"]
    return out

def make_mold(context: dict):
    compact = _compact_context(context)
    payload = json.dumps(compact, separators=(",", ":"), ensure_ascii=False)[:44000]
    data, use = router.ask("MOLD", SYSTEM, payload, 180)
    return normalise(data), use
