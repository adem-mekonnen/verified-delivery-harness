"""Asks the client's people, through the world's tools.
People answer one topic at a time: a long question that lists many topics gets a canned or filler reply, and a person
sometimes says what they can be asked about. So this asks SHORT, SINGLE-TOPIC questions, follows the topics people offer,
drops filler ("At 09:00: ..."), and keeps going until each person stops giving new facts or the question limit is reached."""
import json, re
from plugins.pi_router import router
from src.ledger import db

CHECKLIST = [
    "What are the approval limits, and who approves each kind of exception or large amount?",
    "What repeat, duplicate, merged-request, or exception rules apply?",
    "Which cases must go to a human instead of being decided automatically?",
    "What tone must customer replies use, what must they say, and how should they be signed?",
    "Which scheduled jobs or reports are needed, when do they run, and what exact output do they produce?",
    "What service errors or retries can happen, and how should they be handled safely?",
    "Which rules, cutoffs, or time zones most often surprise new staff?",
    "What else would a new person get wrong?",
    "What money amounts, limits, rounding and currency units apply?",
    "What must the software never do?",
    "What changes by season, holiday or policy update?",
]
NEXT = """You are interviewing a client's people to build software for them. Each person answers ONE topic at a time. A long
question that lists many topics gets a canned or filler reply.
Given the request, the people, the Q&A so far, and what each person offered to be asked about ("offers"), write the NEXT
question for each person in "active". Rules: ONE topic, plain words, at most 160 characters. Never repeat or rephrase an
earlier question. Prefer a topic the person offered. If the last reply was filler or repeated an earlier reply, change topic. A reply that starts "At HH:MM:" is a hint about a
scheduled job or report that person wants: ask what it must contain, where it is posted, and how often.
Cover approval limits and who approves, repeat or exception rules, what goes to a human, tone and sign-off,
scheduled jobs and their output, service errors and retries, rules that surprise new staff, and what else a new person
would get wrong.
Return {"questions": [{"persona_id": str, "question": str}]}."""

FILLER = re.compile(r"what would you like to know\??\s*$", re.I)
SCHED = re.compile(r"^\s*At (\d{1,2}:\d{2})\s*:\s*(.+)", re.I | re.S)
OFFER = re.compile(r"ask me about ([^.?!]+)", re.I)
NUM_RE = re.compile(r"\b\d+(?:[.,:/-]\d+)*(?:%|p|h|hr|hrs|min|mins|days?|weeks?|£|\$|€)?\b", re.I)
EXC_RE = re.compile(r"\b(except\w*|unless|only if|office-[a-z0-9-]*|holiday|duplicate|merge\w*|allergen\w*|photo|override|out of date|cutoff|503|429|retry)\b", re.I)
CHAN_RE = re.compile(r"#[a-z][a-z0-9_-]*")
STOP_NAMES = {"At", "The", "This", "That", "When", "Where", "What", "Which", "If", "For", "Any", "All", "No", "Yes", "We", "You", "Our", "Your", "Please", "Ask", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday", "Europe", "Dublin", "Irish"}
NAME_RE = re.compile(r"(?<!^)(?<!\. )(?<!\n)\b([A-ZÁÉÍÓÚÑ][a-záéíóúñ]{2,})\b")

def _text(a):
    return str(a.get("reply") if isinstance(a, dict) else a).strip()

def _followup_for(text: str) -> tuple[str, str] | None:
    """Extract one concrete number, exception, channel, or name to ask a targeted follow-up about."""
    if m := CHAN_RE.search(text):
        tok = m.group(0)
        return tok.lower(), f"What exactly must be sent to {tok}, and what happens before approval arrives?"
    if m := EXC_RE.search(text):
        tok = m.group(0)
        return tok.lower(), f"What are the exact boundary details and exceptions for '{tok}'?"
    if m := NUM_RE.search(text):
        tok = m.group(0)
        return tok.lower(), f"Is '{tok}' inclusive or exclusive, what unit/time zone applies, and are there exceptions?"
    for m in NAME_RE.finditer(text):
        tok = m.group(1)
        if tok not in STOP_NAMES:
            return tok.lower(), f"What exact rule or responsibility does {tok} handle here?"
    return None

def interview(product, client, brief, request, limit=50):
    limit = min(int(limit or 50), 60)
    people = [p for p in (brief.get("personas") or brief.get("people") or []) if isinstance(p, dict)]
    pid = lambda p: p.get("id") or p.get("persona_id") or p.get("personaId") or p.get("slug")
    ids = [pid(p) for p in people if pid(p)]
    log, tokens, costs, model = [], 0, 0.0, "none"
    seen = {i: set() for i in ids}; stale = {i: 0 for i in ids}; offers = {i: [] for i in ids}; asked = {i: [] for i in ids}
    last = {}
    sched = {i: set() for i in ids}
    followed = {i: set() for i in ids}

    def ask(i, q, allow_followup=True):
        q = q.strip()[:500]
        if not q or len(log) >= limit or q.lower() in {x.lower() for x in asked[i]}:
            return
        asked[i].append(q)
        try:
            a = client.call("ask_person", {"persona_id": i, "question": q})
        except Exception as e:
            a = f"no answer: {e}"[:200]
        t = _text(a)
        fresh = bool(t) and t not in seen[i] and not FILLER.search(t) and not t.startswith("no answer")
        if m := OFFER.search(t):
            offers[i] = [x.strip() for x in re.split(r",| or | and ", m.group(1)) if x.strip()]
        seen[i].add(t); stale[i] = 0 if fresh else stale[i] + 1; last[i] = t
        row = {"persona": i, "question": q, "answer": a}
        log.append(row)
        db.append("conversations", f"{product}.jsonl", row)
        if not allow_followup or not fresh or len(log) >= limit:
            return
        if (m := SCHED.match(t)) and m.group(1) not in sched[i]:
            sched[i].add(m.group(1))  # a scheduled job: find out what it must contain and where it goes
            stale[i] = 0
            ask(i, f"At {m.group(1)} you want a report. Exactly what must it contain, with numbers and period?", allow_followup=False)
            if len(log) < limit:
                ask(i, f"Where should the {m.group(1)} report go (channel or ticket) and in what format?", allow_followup=False)
            return
        if (fu := _followup_for(t)) and fu[0] not in followed[i]:
            followed[i].add(fu[0])
            ask(i, fu[1], allow_followup=False)

    for i in ids:  # opening question for everyone, so nobody is skipped if the model fails
        if len(log) < limit:
            ask(i, "What is your role here and which part of this request do you own?")
    for rnd in range(12):
        active = [i for i in ids if stale[i] < 3]
        if not active or len(log) >= limit:
            break
        qs = []
        try:
            data, use = router.ask("MOLD", NEXT, json.dumps({
                "request": request, "people": people, "active": active, "offers": offers,
                "answers": [{"persona": r["persona"], "q": r["question"][:160], "a": _text(r["answer"])[:300]} for r in log[-60:]]}))
            tokens, costs, model = tokens + use["tokens"], costs + use["cost_usd"], use["model"]
            qs = [(q.get("persona_id"), str(q.get("question") or "")) for q in data.get("questions", []) if q.get("persona_id") in active]
        except Exception as e:
            print(f"[interview] question writer failed: {type(e).__name__}: {str(e)[:120]}")
        if not qs:  # no model: fall back to a fixed single-topic checklist
            qs = [(i, CHECKLIST[len(asked[i]) % len(CHECKLIST)]) for i in active]
        for i, q in qs:
            if len(log) >= limit:
                break
            ask(i, q[:160] if len(q) > 160 else q)
    print(f"[interview] {len(log)} questions; new-fact answers per person: " + ", ".join(f"{i}={len(seen[i])}" for i in ids), flush=True)
    return log, {"model": model, "tokens": tokens, "cost_usd": costs}
