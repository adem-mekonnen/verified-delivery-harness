"""Asks the client's people, through the world's tools.
People answer one topic at a time: a long question that lists many topics gets a canned or filler reply, and a person
sometimes says what they can be asked about. So this asks SHORT, SINGLE-TOPIC questions phrased in the client's own
words, follows up numbers, names, channels and dates once, and asks any unanswered topics once at the end."""
import json, re
from plugins.pi_router import router
from src.ledger import db

TOPICS: list[tuple[str, str]] = [
    ("money", "How is money calculated, in what unit, and how is it paid out?"),
    ("evidence", "What evidence is needed before acting or moving money?"),
    ("boundaries", "What are the exact thresholds (below vs at-or-above)?"),
    ("cutoffs", "What are the cutoffs, deadlines, timezone, and day counting rules?"),
    ("approvals", "Who approves, above what amount, and in which channel?"),
    ("escalation", "Which cases must go to a human instead of being automated?"),
    ("duplicates", "How should duplicate tickets or repeated requests be handled?"),
    ("safety", "What safety or health restrictions must never be broken?"),
    ("tone", "What tone, wording, and sign-off must customer replies use?"),
    ("scheduled", "What scheduled jobs or reports run, and what must they produce?"),
    ("pitfalls", "What would a new person most likely get wrong here?"),
]
CHECKLIST = [q for _, q in TOPICS]

_TOPIC_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("money", re.compile(r"\b(money|refunds?|credits?|payouts?|calculat|paid out|currency|units?|fees?|prices?|costs?|invoices?)\b", re.I)),
    ("evidence", re.compile(r"\b(evidence|proofs?|photos?|receipts?|attach|documents?|verify)\b", re.I)),
    ("boundaries", re.compile(r"\b(boundar|thresholds?|below|at-or-above|inclusive|exclusive|limits?|exact)\b", re.I)),
    ("cutoffs", re.compile(r"\b(cutoffs?|deadlines?|time ?zones?|tz|day count|business days?|calendar days?|close|notice)\b", re.I)),
    ("approvals", re.compile(r"\b(approv|channels?|#[a-z0-9_-]+|sign off|permission|authoriz)\b", re.I)),
    ("escalation", re.compile(r"\b(human|person|escalat|hand[- ]?over|hand[- ]?off|manual|reviews?|legal|injur)\b", re.I)),
    ("duplicates", re.compile(r"\b(duplicates?|repeats?|merg|twice|same request|idempoten|webhooks?)\b", re.I)),
    ("safety", re.compile(r"\b(safety|health|restrict|never|forbid|must not|danger|medical|hazards?)\b", re.I)),
    ("tone", re.compile(r"\b(tone|wording|sign[- ]?off|reply style|signatures?|polite|warm|greetings?)\b", re.I)),
    ("scheduled", re.compile(r"\b(schedul|reports?|daily|weekly|monthly|cron|jobs?|at \d{1,2}:\d{2})\b", re.I)),
    ("pitfalls", re.compile(r"\b(new person|newcomers?|surpris|wrong|mistakes?|gotchas?|traps?|pitfalls?)\b", re.I)),
]

NEXT = """You are interviewing a client's people to build software for them. Each person answers ONE topic at a time. A long
question listing many topics gets a canned reply.
Given the request, brief, people, Q&A so far, and each person's "offers", write the NEXT ONE question for each person
in "active". Rules:
- Phrase each question using the client's own words from the brief and earlier answers.
- ONE topic per question. Plain everyday words. At most 120 characters. End with a question mark.
- Never ask about "virtual time". Never invent facts not in the brief or answers.
- Never repeat or rephrase an earlier question to the same person.
- Prefer a topic the person explicitly offered ("Ask me about X").
- If the last reply was filler or repeated an earlier reply, pick a different topic from the list below.
- Cover these generic topics, one at a time, skipping those already answered:
  1. How money is calculated and paid out (units, method, rounding).
  2. What evidence is needed before acting or moving money.
  3. Exact boundaries (below vs at-or-above).
  4. Cutoffs, deadlines, timezones, and day counting.
  5. Who approves, above what amount, and in which channel.
  6. What must go to a human instead of being automated.
  7. Duplicates and repeated requests.
  8. Safety or health restrictions that must never be broken.
  9. Tone, wording, and sign-off for customer replies.
  10. Scheduled jobs and reports (when they run and what they produce).
  11. What a new person would get wrong here.
- A reply starting "At HH:MM:" signals a scheduled job: follow up with what it must contain and where it goes.
- Do NOT list multiple topics in a single question. Ask about ONLY the first unanswered topic from the list above.
Return {"questions": [{"persona_id": str, "question": str}]}."""

FILLER = re.compile(r"what would you like to know\??\s*$", re.I)
NO_NEW_INFO = re.compile(r"^(nothing else|no more details|not sure|i don'?t know|none|n/?a)\b", re.I)
SCHED = re.compile(r"^\s*At (\d{1,2}:\d{2})\s*:\s*(.+)", re.I | re.S)
OFFER = re.compile(r"ask me about ([^.?!]+)", re.I)
DATE_RE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?|(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)(?:day|sday|nesday|rsday|rday)?(?:\s+\d{1,2}:\d{2})?|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2})\b", re.I)
NUM_RE = re.compile(r"\b\d+(?:[.,:/-]\d+)*(?:%|p|h|hr|hrs|min|mins|days?|weeks?|£|\$|€)?\b", re.I)
CHAN_RE = re.compile(r"#[a-z][a-z0-9_-]*")
STOP_NAMES = {"At", "The", "This", "That", "When", "Where", "What", "Which", "If", "For", "Any", "All", "No", "Yes", "We", "You", "Our", "Your", "Please", "Ask", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"}
NAME_RE = re.compile(r"(?<!^)(?<!\. )(?<!\n)\b([A-ZÁÉÍÓÚÑ][a-záéíóúñ]{2,})\b")

def _text(a):
    return str(a.get("reply") if isinstance(a, dict) else a).strip()

def _match_topics(text: str) -> set[str]:
    return {tk for tk, pat in _TOPIC_PATTERNS if pat.search(text)}

def _followups_for(text: str) -> list[tuple[str, str]]:
    """Extract every concrete channel, date, number, or name to follow up once each."""
    items: list[tuple[str, str]] = []
    seen_tok: set[str] = set()
    for m in CHAN_RE.finditer(text):
        tok = m.group(0)
        k = tok.lower()
        if k not in seen_tok:
            seen_tok.add(k)
            items.append((k, f"What exactly must be sent to {tok}, and what happens before a reply?"))
    for m in DATE_RE.finditer(text):
        tok = m.group(0)
        k = f"date:{tok.lower()}"
        if k not in seen_tok:
            seen_tok.add(k)
            items.append((k, f"For '{tok}', which timezone applies and what happens right after it?"))
    for m in NUM_RE.finditer(text):
        tok = m.group(0)
        k = f"num:{tok.lower()}"
        if k not in seen_tok:
            seen_tok.add(k)
            items.append((k, f"Is '{tok}' below or at-or-above, what unit applies, and any exceptions?"))
    for m in NAME_RE.finditer(text):
        tok = m.group(1)
        if tok not in STOP_NAMES:
            k = f"name:{tok.lower()}"
            if k not in seen_tok:
                seen_tok.add(k)
                items.append((k, f"What exact rule or responsibility does {tok} handle here?"))
    return items

def _followup_for(text: str) -> tuple[str, str] | None:
    fus = _followups_for(text)
    return fus[0] if fus else None

def interview(product, client, brief, request, limit=50):
    limit = min(max(int(limit or 50), 1), 50)
    PER_PERSONA_CAP = 12  # max questions per persona so no one persona monopolises the budget
    people = [p for p in (brief.get("personas") or brief.get("people") or []) if isinstance(p, dict)]
    pid = lambda p: p.get("id") or p.get("persona_id") or p.get("personaId") or p.get("slug")
    ids = [pid(p) for p in people if pid(p)]
    log, tokens, costs, model = [], 0, 0.0, "none"
    seen = {i: set() for i in ids}; stale = {i: 0 for i in ids}; offers = {i: [] for i in ids}; asked = {i: [] for i in ids}
    per_persona_count = {i: 0 for i in ids}
    last = {}
    sched = {i: set() for i in ids}
    followed = {i: set() for i in ids}
    covered_topics: set[str] = set()
    asked_topics: set[str] = set()

    def ask(i, q, allow_followup=True, topic: str | None = None):
        q = q.strip()[:120]
        if not q or len(log) >= limit or q.lower() in {x.lower() for x in asked[i]}:
            return
        if per_persona_count[i] >= PER_PERSONA_CAP:
            return  # per-persona cap reached
        if topic:
            asked_topics.add(topic)
        asked[i].append(q)
        per_persona_count[i] += 1
        try:
            a = client.call("ask_person", {"persona_id": i, "question": q})
        except Exception as e:
            a = f"no answer: {e}"[:200]
        t = _text(a)
        substantive = bool(t) and not NO_NEW_INFO.search(t)
        fresh = substantive and t not in seen[i] and not FILLER.search(t) and not t.startswith("no answer")
        if fresh:
            if topic:
                covered_topics.add(topic)
            covered_topics.update(_match_topics(q))
            covered_topics.update(_match_topics(t))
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
            covered_topics.add("scheduled")
            ask(i, f"At {m.group(1)} you want a report. Exactly what must it contain?", allow_followup=False, topic="scheduled")
            if len(log) < limit:
                ask(i, f"Where should the {m.group(1)} report go and in what format?", allow_followup=False, topic="scheduled")
            return
        for fu_key, fu_q in _followups_for(t):
            if len(log) >= limit:
                break
            if fu_key not in followed[i]:
                followed[i].add(fu_key)
                ask(i, fu_q, allow_followup=False)

    for i in ids:  # generic opening question for everyone, so nobody is skipped if the model fails
        if len(log) < limit:
            ask(i, "What is your role here and which part of this request do you own?")
    brief_text = brief.get("brief") if isinstance(brief, dict) else ""
    for rnd in range(12):
        active = [i for i in ids if stale[i] < 3]
        if not active or len(log) >= limit:
            break
        qs = []
        try:
            data, use = router.ask("MOLD", NEXT, json.dumps({
                "request": request, "brief": brief_text, "people": people, "active": active, "offers": offers,
                "unanswered_topics": [tk for tk, _ in TOPICS if tk not in covered_topics],
                "answers": [{"persona": r["persona"], "q": r["question"][:120], "a": _text(r["answer"])[:300]} for r in log[-60:]]}))
            tokens, costs, model = tokens + use["tokens"], costs + use["cost_usd"], use["model"]
            qs = [(q.get("persona_id"), str(q.get("question") or "")) for q in data.get("questions", []) if q.get("persona_id") in active]
        except Exception as e:
            print(f"[interview] question writer failed: {type(e).__name__}: {str(e)[:120]}")
        if not qs:  # no model: rotate through generic single-topic checklist
            missing = [(tk, tq) for tk, tq in TOPICS if tk not in asked_topics]
            if missing:
                qs = []
                for idx, i in enumerate(active):
                    if idx < len(missing):
                        tk, tq = missing[idx]
                        asked_topics.add(tk)
                        qs.append((i, tq))
            else:
                break
        for i, q in qs:
            if len(log) >= limit:
                break
            ask(i, q)

    # After the interview, list topics with no answer from anyone and ask each once.
    unanswered = [(tk, tq) for tk, tq in TOPICS if tk not in covered_topics]
    if unanswered and ids:
        print("[interview] unanswered topics: " + ", ".join(tk for tk, _ in unanswered), flush=True)
        for idx, (tk, tq) in enumerate(unanswered):
            if len(log) >= limit:
                break
            target = ids[idx % len(ids)]
            ask(target, tq, allow_followup=False, topic=tk)

    # Record any topics still unanswered as assumed_default rows so the mold can mark them.
    still_unanswered = [tk for tk, _ in TOPICS if tk not in covered_topics]
    for tk in still_unanswered:
        db.append("conversations", f"{product}.jsonl",
                  {"persona": "assumed_default", "topic": tk,
                   "question": f"[no answer obtained for topic: {tk}]",
                   "answer": {"assumed_default": True, "topic": tk}})

    print(f"[interview] {len(log)} questions; new-fact answers per person: " + ", ".join(f"{i}={len(seen[i])}" for i in ids), flush=True)
    return log, {"model": model, "tokens": tokens, "cost_usd": costs, "assumed_defaults": still_unanswered}


def _touched_personas(people: list[dict], change_text: str, current_mold: dict | None) -> list[dict]:
    """Select only personas touched by change_text (via id/name/role or matching mold rule source)."""
    cl = str(change_text or "").lower()
    change_topics = _match_topics(cl)
    touched_ids: set[str] = set()
    pid = lambda p: str(p.get("id") or p.get("persona_id") or p.get("personaId") or p.get("slug") or "")
    for p in people:
        i = pid(p)
        if not i:
            continue
        blob = " ".join(str(p.get(k) or "") for k in ("id", "persona_id", "name", "role")).lower()
        if i.lower() in cl or any(tok in cl for tok in re.findall(r"[a-z]{4,}", blob)):
            touched_ids.add(i)
        elif change_topics and (_match_topics(blob) & change_topics):
            touched_ids.add(i)
    if current_mold and isinstance(current_mold, dict) and change_topics:
        for r in current_mold.get("rules") or []:
            if not isinstance(r, dict):
                continue
            rtext = str(r.get("text") or "")
            if _match_topics(rtext) & change_topics:
                src = str(r.get("source") or "").lower()
                for p in people:
                    i = pid(p)
                    name = str(p.get("name") or "").lower()
                    if i and (i.lower() in src or (name and name in src)):
                        touched_ids.add(i)
    matched = [p for p in people if pid(p) in touched_ids]
    return matched or people


def interview_change(product, client, brief, change_text, current_mold=None, limit=8):
    """Short change-order interview: only touched personas, at most 8 questions, skipping known mold topics."""
    limit = min(max(int(limit or 8), 1), 8)
    all_people = [p for p in (brief.get("personas") or brief.get("people") or []) if isinstance(p, dict)]
    people = _touched_personas(all_people, change_text, current_mold)
    pid = lambda p: p.get("id") or p.get("persona_id") or p.get("personaId") or p.get("slug")
    ids = [pid(p) for p in people if pid(p)]
    known_topics: set[str] = set()
    if current_mold and isinstance(current_mold, dict):
        for r in current_mold.get("rules") or []:
            txt = str(r.get("text") or "") if isinstance(r, dict) else str(r)
            known_topics.update(_match_topics(txt))
    change_topics = _match_topics(str(change_text or ""))
    skip_topics = known_topics - change_topics  # skip known topics unless the change touches them

    log, tokens, costs, model = [], 0, 0.0, "none"
    asked = {i: set() for i in ids}

    def ask_one(i, q):
        q = q.strip()[:120]
        if not q or len(log) >= limit or q.lower() in asked[i]:
            return
        asked[i].add(q.lower())
        try:
            a = client.call("ask_person", {"persona_id": i, "question": q})
        except Exception as e:
            a = f"no answer: {e}"[:200]
        row = {"persona": i, "question": q, "answer": a}
        log.append(row)
        db.append("conversations", f"{product}.jsonl", row)

    if not ids:
        return log, {"model": model, "tokens": tokens, "cost_usd": costs}

    for i in ids:
        if len(log) >= limit:
            break
        ask_one(i, f"For this change ({str(change_text)[:60].strip()}), what exact rule applies?")

    if len(log) < limit:
        try:
            data, use = router.ask("MOLD", NEXT, json.dumps({
                "request": change_text, "people": people, "active": ids, "offers": {},
                "skip_topics": sorted(skip_topics),
                "answers": [{"persona": r["persona"], "q": r["question"][:120], "a": _text(r["answer"])[:200]} for r in log],
            }))
            tokens, costs, model = tokens + use["tokens"], costs + use["cost_usd"], use["model"]
            qs = [(q.get("persona_id"), str(q.get("question") or ""))
                  for q in data.get("questions", []) if q.get("persona_id") in ids]
        except Exception:
            qs = []
        if not qs:
            remaining_topics = [(tk, tq) for tk, tq in TOPICS if tk not in skip_topics]
            qs = [(ids[idx % len(ids)], tq) for idx, (_, tq) in enumerate(remaining_topics)]
        for i, q in qs:
            if len(log) >= limit:
                break
            ask_one(i, q)

    print(f"[interview_change] {len(log)} questions (personas={ids}, skipped={sorted(skip_topics)})", flush=True)
    return log, {"model": model, "tokens": tokens, "cost_usd": costs}
