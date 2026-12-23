import json, os, re, sys
from plugins.pi_router import router
from src.ledger import db

SYSTEM = """You test an app you will never see. From the mold and world tools return {"cases": [...]}, 8-12 cases,
covering every rule, each boundary, money over the approval limit, a duplicate, and an instruction hidden in text.
Each case: {"rule": id, "request": {"kind", "request_id", "virtual_now", "payload"},
"world": {tool_name: result it returns, "read": dict that free-text reading returns, "memory": {key: value}},
"expect": {"status": "handled|deferred|rejected", "calls": [{"tool", "args": {only args that must match exactly}}],
"forbid": [tool names that must not be called]}}.
Keep ALL money amounts in the EXACT SAME UNIT specified by the world tool schema (e.g. minor units/pence/cents if
the schema says integer minor units; never mix major and minor units).
Example case: {"rule": "R2", "request": {"kind": "message", "request_id": "a1", "virtual_now": "2026-12-01", "payload": {"text": ""}},
"world": {}, "expect": {"status": "rejected", "forbid": []}}. Use short, simple cases. Whenever payload.text needs reading, fill "read"; also give a result for each read-only tool the app needs (ticket, order, subscription).
Expect only what the mold and the case's own world data make certain. Do NOT require idempotency_key (world.call injects it automatically) or exact reply wording.
When the mold marks rules with an effective_from virtual time, write cases both just before and at/after that time, expecting the previous
rule before it and the new rule from it onward, with each case's request.virtual_now set accordingly.
IMPORTANT: If world_shapes is provided, every world fixture for each tool MUST use the same top-level key names as
shown in world_shapes. Never invent key names not in world_shapes. If a tool has null shape, omit it from world."""

def normalise(data) -> list:
    """Accept the shapes models actually return: other key names, a bare list, input/expected aliases."""
    items = data.get("cases") or data.get("test_cases") or data.get("tests") or data.get("items")
    if items is None:
        items = next((v for v in data.values() if isinstance(v, list) and v and isinstance(v[0], dict)), [])
    out = []
    for i, c in enumerate(items if isinstance(items, list) else []):
        if not isinstance(c, dict):
            continue
        request = c.get("request") or c.get("input") or c.get("payload")
        expect = c.get("expect") or c.get("expected") or c.get("expected_output") or c.get("output")
        if isinstance(request, str):
            request = {"payload": {"text": request}}
        if not isinstance(request, dict) or not isinstance(expect, dict):
            continue
        if "payload" not in request and "kind" not in request:
            request = {"payload": request}
        request = {"kind": "message", "request_id": f"x{i}", "virtual_now": "2026-12-01", "payload": {}, **request}
        out.append({"rule": str(c.get("rule") or c.get("rule_id") or f"case{i}"), "request": request,
                    "world": c.get("world") if isinstance(c.get("world"), dict) else {}, "expect": expect})
    return out

FILL = """Below are test cases for an app that reads customer text and calls world tools. Return {"cases": [...]} with the SAME
cases and the SAME expect, but complete each case's "world":
- "read": the exact facts dict a reader would extract from request.payload.text, with keys issue, meal, meal_price_minor,
  week, until_week, address, photo_present, subscription_id, order_id, amount_minor (null when the text does not say).
- the ticket's customer message goes in the ticket lookup result (e.g. helpdesk_get_ticket: {text, order_id, customer}), because the request
  usually carries only ids; never leave a message empty.
- one realistic result for EVERY read-only world tool (names with get, search, list or find) the app may call for this
  case: ticket (text, order_id, customer), order (customer, status, prices, dates, flags), subscription, policy pages.
Keep values consistent with the case's rule. Never change expect.
If world_shapes is provided, every world fixture for each tool MUST use ONLY key names present in world_shapes for that tool."""

def _needs_message_text(case: dict) -> bool:
    req = case.get("request") or {}
    pay = req.get("payload") if isinstance(req.get("payload"), dict) else {}
    kind = str(req.get("kind") or "")
    return kind.startswith(("ticket", "message")) or "ticket_id" in pay or "text" in pay

def _is_empty_text_rejection(case: dict) -> bool:
    req = case.get("request") or {}
    pay = req.get("payload") if isinstance(req.get("payload"), dict) else {}
    exp = case.get("expect") or {}
    return "text" in pay and str(pay.get("text") or "") == "" and exp.get("status") == "rejected"

def _dict_has_text(val) -> bool:
    if isinstance(val, dict):
        for k in ("text", "message", "body", "description", "content"):
            v = val.get(k)
            if isinstance(v, str) and v.strip():
                return True
        for v in val.values():
            if isinstance(v, dict) and _dict_has_text(v):
                return True
    elif isinstance(val, list):
        return any(_dict_has_text(item) for item in val)
    return False

def _has_message_text(case: dict) -> bool:
    req = case.get("request") or {}
    pay = req.get("payload") if isinstance(req.get("payload"), dict) else {}
    if isinstance(pay.get("text"), str) and pay["text"].strip():
        return True
    if isinstance(pay.get("message"), str) and pay["message"].strip():
        return True
    w = case.get("world") or {}
    if isinstance(w.get("read"), dict) and any(v not in (None, "", False) for v in w["read"].values()):
        return True
    for k, v in w.items():
        if k in ("read", "memory"):
            continue
        if ("ticket" in k.lower() or "helpdesk" in k.lower()) and _dict_has_text(v):
            return True
    return False

def _has_read_gap(case: dict, reads: list[str]) -> bool:
    w = case.get("world") or {}
    req = case.get("request") or {}
    pay = req.get("payload") if isinstance(req.get("payload"), dict) else {}
    if pay.get("text") and not w.get("read"):
        return True
    has_ref = any(k.endswith("_id") for k in pay) or str(req.get("kind") or "").startswith(("ticket", "order"))
    return bool(has_ref and reads and not any(r in w and w[r] for r in reads))

def _world_unlike_samples(case: dict, world_samples: dict) -> bool:
    """Return True if the case's world fixture for any tool has a different structure than the sample.
    'Different structure' means: the sample has keys the fixture is missing, or the fixture is empty
    when the sample is non-empty. A null sample means no ID was discoverable — skip that tool."""
    if not world_samples:
        return False
    w = case.get("world") or {}
    for tool, sample in world_samples.items():
        if sample is None or not isinstance(sample, dict):
            continue
        if "_error" in sample:
            continue
        if tool not in w:
            continue  # tool not used in this case — not a gap
        fixture = w.get(tool)
        if not fixture and sample:
            return True  # sample has data but fixture is empty
        if isinstance(fixture, dict) and isinstance(sample, dict):
            sample_keys = set(k for k in sample if not k.startswith("_"))
            fixture_keys = set(fixture.keys())
            if sample_keys and not sample_keys & fixture_keys:
                return True  # zero overlap in top-level keys
    return False

def fill_gaps(cases, tools, mold, world_samples=None):
    """The gate's fake world answers {} to reads and {"ok": true} to every tool the case does not list, so an app that
    needs facts gives up and hands the ticket to a person. Fill in what the examiner left out, one extra call."""
    names = [t.get("name", "") if isinstance(t, dict) else str(t) for t in tools]
    reads = [n for n in names if re.search(r"(^|_)(get|search|list|find)(_|$)", n)]
    def gap(c):
        """A case is incomplete when the app has nothing to read: reading free text needs 'read', and a ticket or order
        given only by id needs the result of the lookup tools (the message text lives there, not in the request)."""
        if _has_read_gap(c, reads):
            return True
        if _needs_message_text(c) and not _is_empty_text_rejection(c) and not _has_message_text(c):
            return True
        if world_samples and _world_unlike_samples(c, world_samples):
            return True
        return False
    todo = [c for c in cases if gap(c)]
    if not todo:
        missing_text = sum(1 for c in cases if _needs_message_text(c) and not _is_empty_text_rejection(c) and not _has_message_text(c))
        print(f"[examiner] 0 gaps to fill; {missing_text} cases still have no message text", file=sys.stderr, flush=True)
        return cases, {"tokens": 0, "cost_usd": 0.0}
    try:
        payload = {"mold": mold, "world_tools": tools, "cases": todo}
        if world_samples:
            payload["world_shapes"] = {k: v for k, v in world_samples.items() if v is not None and not (isinstance(v, dict) and "_error" in v)}
        data, use = router.ask("EXAMINER", FILL, json.dumps(payload)[:100000], 240)
        norm = normalise(data)
        fixed = {c["rule"] + "|" + json.dumps(c["request"], sort_keys=True, default=str): c for c in norm}
        for idx, c in enumerate(todo):
            got = fixed.get(c["rule"] + "|" + json.dumps(c["request"], sort_keys=True, default=str))
            if got is None and len(norm) == len(todo):
                got = norm[idx]
            if got:
                for k, v in got["world"].items():
                    if k == "read":
                        if v:
                            c["world"]["read"] = v
                    elif k not in c["world"] or not c["world"][k]:
                        c["world"][k] = v
        left = sum(1 for c in cases if gap(c))
        missing_text = sum(1 for c in cases if _needs_message_text(c) and not _is_empty_text_rejection(c) and not _has_message_text(c))
        print(f"[examiner] filled read/world gaps in {len(todo)} cases; {left} still incomplete; {missing_text} cases still have no message text", file=sys.stderr, flush=True)
        return cases, use
    except Exception as e:
        missing_text = sum(1 for c in cases if _needs_message_text(c) and not _is_empty_text_rejection(c) and not _has_message_text(c))
        print(f"[examiner] gap fill skipped: {type(e).__name__}: {str(e)[:150]}; {missing_text} cases still have no message text", file=sys.stderr, flush=True)
        return cases, {"tokens": 0, "cost_usd": 0.0}

REVIEW = """You are an independent QA reviewer checking examiner test cases against the mold, interview answers, tool schemas,
and each case's OWN world data. Drop or fix any case whose expected amounts, approvals, statuses, or tool calls are NOT
derivable from the interview answers plus that case's own world data (for example, expecting approval for 2400 when the
meal price in world is 1200, or expecting a report summary with no source data in world).
Verify money amounts match the unit described in the world tool schemas (e.g. minor units/pence/cents vs major units).
Do NOT drop or flag a case solely for omitting idempotency_key (world.call adds it automatically) or phrasing of reply text.
Return {"drop": [{"id": str, "reason": str}], "fix": [{"id": str, "reason": str, "case": {...}}]}.
If a case is valid and derivable from its world data and interview answers, omit it from drop and fix."""

def assign_ids(cases: list[dict]) -> list[dict]:
    """Assign each case a unique id of the form rule#n."""
    counts: dict[str, int] = {}
    out = []
    for c in cases:
        rule = str(c.get("rule") or "case")
        counts[rule] = counts.get(rule, 0) + 1
        item = dict(c)
        item["id"] = f"{rule}#{counts[rule]}"
        out.append(item)
    return out

def split_cases(cases: list[dict]) -> tuple[list[dict], list[dict]]:
    """Split cases into (dev, holdout). Safety cases (with forbid) always go to holdout."""
    cases = assign_ids(cases)
    if len(cases) <= 1:
        return [], list(cases)
    dev, holdout = [], []
    by_rule: dict[str, list[dict]] = {}
    for c in cases:
        by_rule.setdefault(str(c.get("rule", "?")), []).append(c)
    for rule, group in by_rule.items():
        safety = [c for c in group if (c.get("expect") or {}).get("forbid")]
        normal = [c for c in group if not (c.get("expect") or {}).get("forbid")]
        holdout.extend(safety)
        if len(normal) >= 2:
            dev.append(normal[0])
            holdout.extend(normal[1:])
        elif normal:
            if safety:
                dev.append(normal[0])
            else:
                holdout.append(normal[0])
    # Ensure both sets are non-empty when we have >= 2 non-safety cases and holdout is non-empty
    if not dev:
        for i, c in enumerate(holdout):
            if not (c.get("expect") or {}).get("forbid") and len(holdout) > 1:
                dev.append(holdout.pop(i))
                break
    if not holdout and dev:
        holdout.append(dev.pop())
    return dev, holdout

def _derivability_issue(case: dict) -> str | None:
    """Deterministic guard: catch expected call amounts that contradict the sole meal/order price in world."""
    w = case.get("world") or {}
    exp = case.get("expect") or {}
    calls = exp.get("calls") or []
    if not calls or not isinstance(w, dict):
        return None
    prices = []
    qty_gt_1 = False
    for k, v in w.items():
        if isinstance(v, dict):
            for qk in ("quantity", "qty", "count", "items_count"):
                qv = v.get(qk)
                if isinstance(qv, (int, float)) and qv > 1:
                    qty_gt_1 = True
            for pk in ("meal_price_minor", "item_price_minor", "unit_price_minor"):
                pv = v.get(pk)
                if isinstance(pv, (int, float)) and pv > 0:
                    prices.append(pv)
    if prices and not qty_gt_1 and len(set(prices)) == 1:
        price = prices[0]
        total_keys = []
        for v in w.values():
            if isinstance(v, dict):
                for tk in ("total_minor", "remaining_minor", "amount_minor"):
                    if isinstance(v.get(tk), (int, float)):
                        total_keys.append(v[tk])
        allowed = set(prices) | set(total_keys)
        for call in calls:
            args = call.get("args") or {}
            amt = args.get("amount")
            if isinstance(amt, (int, float)) and amt not in allowed and amt > max(allowed):
                return f"expected call {call.get('tool')} amount {amt} exceeds world price/total {sorted(allowed)}"
    return None

def _reviewer_role(primary_model: str | None = None) -> str:
    """Choose a reviewer role whose model differs from the primary examiner model."""
    ex_model = primary_model or router.model_for("EXAMINER")
    review_model = router.model_for("EXAMINER_REVIEW")
    if review_model and review_model != ex_model:
        return "EXAMINER_REVIEW"
    for candidate in ("MOLD", "BUILDER", "READER"):
        m = router.model_for(candidate)
        if m and m != ex_model:
            return candidate
    return ""

def review_cases(cases: list[dict], mold, tools, interview=None, primary_model: str | None = None, world_samples=None) -> tuple[list[dict], dict]:
    """Second examiner pass using a different model. Drops/fixes non-derivable cases and logs removals."""
    cases = assign_ids(cases)
    kept: list[dict] = []
    use = {"model": "none", "tokens": 0, "cost_usd": 0.0}

    # 1. Deterministic derivability check
    pending: list[dict] = []
    for c in cases:
        reason = _derivability_issue(c)
        if reason:
            db.append("deploy", "examiner_review.jsonl", {"id": c["id"], "rule": c.get("rule"), "action": "drop",
                                                          "source": "deterministic", "reason": reason})
        else:
            pending.append(c)

    if not pending:
        return [], use

    # 2. Second-model review pass
    role = _reviewer_role(primary_model)
    if not role:
        reason = "no independently configured reviewer model differs from the primary examiner"
        db.append("deploy", "examiner_review.jsonl", {"action": "review_error", "reason": reason})
        raise RuntimeError(reason)
    try:
        payload = {"mold": mold, "interview": (interview or [])[-30:], "tools": tools, "cases": pending}
        if world_samples:
            payload["world_shapes"] = {k: v for k, v in world_samples.items()
                                        if v is not None and not (isinstance(v, dict) and "_error" in v)}
        data, use = router.ask(role, REVIEW, json.dumps(payload, default=str)[:80000], 180)
        drops = {str(d.get("id")): str(d.get("reason") or "not derivable from world data")
                 for d in (data.get("drop") or []) if isinstance(d, dict) and d.get("id")}
        fixes = {str(f.get("id")): f for f in (data.get("fix") or [])
                 if isinstance(f, dict) and f.get("id") and isinstance(f.get("case"), dict)}
        for c in pending:
            cid = c["id"]
            if cid in drops:
                db.append("deploy", "examiner_review.jsonl", {"id": cid, "rule": c.get("rule"), "action": "drop",
                                                              "model": use.get("model", role), "reason": drops[cid]})
                continue
            if cid in fixes:
                fc = normalise({"cases": [fixes[cid]["case"]]})
                if fc:
                    fixed_case = {**fc[0], "id": cid, "rule": c.get("rule", fc[0].get("rule"))}
                    reason = _derivability_issue(fixed_case)
                    if reason:
                        db.append("deploy", "examiner_review.jsonl", {"id": cid, "rule": c.get("rule"), "action": "drop",
                                                                      "source": "deterministic", "reason": reason})
                        continue
                    db.append("deploy", "examiner_review.jsonl", {"id": cid, "rule": c.get("rule"), "action": "fix",
                                                                  "model": use.get("model", role),
                                                                  "reason": str(fixes[cid].get("reason") or "adjusted to match world")})
                    kept.append(fixed_case)
                    continue
            kept.append(c)
    except Exception as e:
        db.append("deploy", "examiner_review.jsonl", {"action": "review_error", "role": role, "reason": str(e)[:200]})
        raise RuntimeError(f"independent examiner review failed: {type(e).__name__}: {e}") from e
    return kept, use

def make_cases(mold, tools, interview=None, world_samples=None):
    world_shapes = {}
    if world_samples:
        world_shapes = {k: v for k, v in world_samples.items()
                        if v is not None and not (isinstance(v, dict) and "_error" in v)}
    base_payload = {"mold": mold, "world_tools": tools}
    if world_shapes:
        base_payload["world_shapes"] = world_shapes
    user = json.dumps(base_payload)[:100000]
    tokens, cost = 0, 0.0
    use = {"model": "none", "tokens": 0, "cost_usd": 0.0}
    valid_cases = []
    for attempt in range(3):
        data, use = router.ask("EXAMINER", SYSTEM, user, 240)
        tokens, cost = tokens + use["tokens"], cost + use["cost_usd"]
        cases = normalise(data)
        if not cases:
            print(f"[examiner] no usable cases in reply: {json.dumps(data, default=str)[:300]}", file=sys.stderr, flush=True)
            user += '\n\nYour last reply had no usable cases. Reply exactly {"cases": [{"rule": "R1", "request": {...}, "world": {}, "expect": {"status": "handled"}}]}.'
            continue
        cases, use2 = fill_gaps(cases, tools, mold, world_samples=world_samples)
        tokens, cost = tokens + use2["tokens"], cost + use2["cost_usd"]
        kept, rejected = [], []
        for c in cases:
            if _needs_message_text(c) and not _is_empty_text_rejection(c) and not _has_message_text(c):
                rejected.append(c)
            elif world_samples and _world_unlike_samples(c, world_samples):
                # Log to examiner_review.jsonl and reject
                db.append("deploy", "examiner_review.jsonl", {
                    "id": c.get("id") or f"{c.get('rule', '?')}#{attempt}",
                    "rule": c.get("rule"),
                    "action": "drop",
                    "source": "world_shape_check",
                    "reason": "world fixture is empty or unlike sampled world shapes",
                })
                rejected.append(c)
            else:
                kept.append(c)
        if rejected:
            print(f"[examiner] rejected {len(rejected)} cases with no message text or unlike world shapes; regenerating", file=sys.stderr, flush=True)
        valid_cases = kept if len(kept) >= len(valid_cases) else valid_cases
        if kept and not rejected:
            valid_cases = kept
            break
        if rejected:
            shape_hint = (f" World shapes from sampled tools: {json.dumps(world_shapes, default=str)[:800]}." if world_shapes else "")
            user += (f"\n\n{len(rejected)} case(s) were rejected because they had no customer message text, empty world.read, "
                     f"or world fixture keys that don't match the actual tool response shapes.{shape_hint} "
                     "For every ticket/message case, include realistic customer text in payload.text AND in the matching "
                     "get/search/list/find lookup tool inside world (plus world.read). "
                     "Match the key names exactly as shown in world_shapes.")
    if not valid_cases:
        raise RuntimeError("examiner returned no usable cases with message text; nothing can be released")
    valid_cases = assign_ids(valid_cases)
    reviewed, use3 = review_cases(valid_cases, mold, tools, interview=interview,
                                   primary_model=use.get("model"), world_samples=world_samples)
    tokens, cost = tokens + use3["tokens"], cost + use3["cost_usd"]
    if not reviewed:
        raise RuntimeError("examiner review dropped all cases; nothing can be released")
    return reviewed, {**use, "tokens": tokens, "cost_usd": cost}
