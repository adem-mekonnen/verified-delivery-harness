import ast, json
from plugins.pi_router import router

SYSTEM = """Write the file rules.py. It defines handle(request, world) -> dict.
request = {kind, request_id, virtual_now, payload}. The returned dict always has:
  status: 'handled' (action complete), 'deferred' (waiting for approval/webhook), or 'rejected' (not actionable)
  summary: short plain-text description of what was done or why
  decision: a short label
  amount: 0 or the money amount moved (in the world tool's unit)

RULE 1 — READ FIRST, ALWAYS.
Before any branch or decision, call every read tool needed to get the customer's message, order,
subscription, policy, or other facts. Use the ids from the request payload or ticket. Never use
request.payload.text as the message — the message text lives in the ticket returned by the
ticket/message read tool. After reading, every number, id and text used in branching or actions must
come from what the read tools returned, never from hard-coded constants or values copied from
examples or the mold.

RULE 2 — UNKNOWN / EMPTY / UNCLEAR → ALWAYS DEFERRED, NEVER HANDLED.
If the ticket text is empty, the read tools return nothing useful, the request kind is unrecognised,
or the situation is ambiguous, return status='deferred', decision='escalate', amount=0, and a
plain-text summary saying the case was handed to a person. Never return status='handled' in an
ambiguous case. Never return status='rejected' unless the mold explicitly says to reject that case.

RULE 3 — APPROVAL AND EVIDENCE GATES.
Before moving money or making any change that the mold marks as needing approval or evidence:
  * Check the approval threshold (approval_limit) from world.recall or the mold.
  * If the amount exceeds the limit, call the approval request tool with the channel from the mold
    rules, store the pending action with world.remember, and return status='deferred'.
  * If the mold requires evidence (e.g. a photo), check whether the evidence is present in the
    ticket. If not, ask for it and return status='deferred'. Never issue a credit or refund
    without the required evidence.
  * When kind == 'approval.decided' and decision == 'approved', read back the pending action with
    world.recall and execute it. Never pay money before an approval arrives.

RULE 4 — EXACT TOOL, ARGUMENT AND STATUS NAMES.
Use only tool names that appear in world_tools. Use only argument names from that tool's schema.
Include every required argument (idempotency_key is automatic). Money in the EXACT UNIT the schema
says. Status values are exactly: 'handled', 'deferred', 'rejected'.

RULE 5 — WORDING AND SIGN-OFF.
Reply text and sign-off come only from what the mold's rules and defaults say. Never invent
wording or a sign-off not mentioned in the mold.

RULE 6 — VIRTUAL TIME.
Use request.virtual_now for all date/time checks, never the real clock. When a mold rule has an
effective_from time, requests with virtual_now before that time follow the previous rule; at or
after it they follow the new rule.

RULE 7 — EDITING.
When editing previous code, make the smallest targeted change needed to fix the failing cases.
Preserve all working behaviour.

Only import: re, json, datetime, decimal, math, collections, itertools.
No files, network, eval, dunder names, or hard-coded client-specific values."""

ALLOWED = {"re", "json", "datetime", "decimal", "math", "collections", "itertools", "__future__"}
BANNED = {"open", "eval", "exec", "compile", "__import__", "globals", "getattr", "input", "breakpoint", "vars"}


def _tool_schemas(tools) -> dict[str, dict]:
    out = {}
    for t in tools or []:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        inp = t.get("input") or t.get("inputSchema") or {}
        has_props = isinstance(inp.get("properties"), dict)
        props = inp.get("properties") if has_props else {}
        req = [r for r in (inp.get("required") or []) if r != "idempotency_key"]
        out[str(t["name"])] = {"props": set(props.keys()), "has_props": has_props, "required": set(req)}
    return out


def check_tool_calls(code: str, tools):
    """Static check: every literal world.call() uses a listed tool, only listed arg names,
    and all required args. Raises ValueError with a precise message so the builder can fix it."""
    schemas = _tool_schemas(tools)
    if not schemas:
        return
    tree = ast.parse(code)
    world_names = {"world"}
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "handle" and len(node.args.args) >= 2:
            world_names.add(node.args.args[1].arg)
    problems = []
    for n in ast.walk(tree):
        if not (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "call"):
            continue
        if not (isinstance(n.func.value, ast.Name) and n.func.value.id in world_names):
            continue
        tool_node = n.args[0] if n.args else next((kw.value for kw in n.keywords if kw.arg == "tool"), None)
        if not isinstance(tool_node, ast.Constant) or not isinstance(tool_node.value, str):
            continue
        tname = tool_node.value
        if tname not in schemas:
            problems.append(f"line {n.lineno}: unknown tool '{tname}' (allowed: {sorted(schemas)})")
            continue
        schema = schemas[tname]
        arg_node = n.args[1] if len(n.args) >= 2 else next(
            (kw.value for kw in n.keywords if kw.arg == "args"), None)
        if arg_node is None:
            if schema["required"]:
                problems.append(
                    f"line {n.lineno}: world.call('{tname}') missing required args {sorted(schema['required'])}")
            continue
        if isinstance(arg_node, ast.Dict):
            has_unpack = any(k is None for k in arg_node.keys)
            keys = {k.value for k in arg_node.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            if not has_unpack and len(keys) == len(arg_node.keys):
                if schema["has_props"]:
                    extra = sorted(k for k in keys if k not in schema["props"] and k != "idempotency_key")
                    if extra:
                        problems.append(
                            f"line {n.lineno}: world.call('{tname}') has unlisted args {extra} "
                            f"(allowed: {sorted(schema['props'])})")
                missing = sorted(k for k in schema["required"] if k not in keys)
                if missing:
                    problems.append(
                        f"line {n.lineno}: world.call('{tname}') missing required args {missing}")
    if problems:
        raise ValueError("invalid world.call schema usage: " + "; ".join(problems[:6]))


def check_source(code: str, tools=None):
    """Static guard. Validates imports, bans dangerous names, and checks world.call schemas."""
    for n in ast.walk(ast.parse(code)):
        names = ([a.name for a in n.names] if isinstance(n, ast.Import)
                 else [n.module or ""] if isinstance(n, ast.ImportFrom) else [])
        if any(m.split(".")[0] not in ALLOWED for m in names):
            raise ValueError(f"import not allowed: {names}")
        if (isinstance(n, ast.Name) and n.id in BANNED) or (
                isinstance(n, ast.Attribute) and n.attr.startswith("__")):
            raise ValueError("banned name")
    if "def handle(" not in code:
        raise ValueError("no handle function")
    if tools:
        check_tool_calls(code, tools)


def _compact_tools_for_builder(tools) -> list[dict]:
    """Compact tool schema: name, one-line description, required args, all arg names.
    Keeps the builder prompt under token limits without losing schema information."""
    out = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        inp = t.get("input") or t.get("inputSchema") or {}
        props = inp.get("properties") if isinstance(inp.get("properties"), dict) else {}
        req = [r for r in (inp.get("required") or []) if r != "idempotency_key"]
        desc = str(t.get("description", "")).strip()[:100]
        entry: dict = {"name": t.get("name", ""), "req": req, "args": sorted(props.keys())}
        if desc:
            entry["desc"] = desc
        out.append(entry)
    return out


def _safe_holdout_feedback(failed_summaries: list[dict]) -> str:
    """Format feedback for failed holdout cases.
    Contains ONLY: case_id, tools_called, amounts and error text.
    Never contains expected status, expected calls, or expected amounts."""
    rows = []
    for s in failed_summaries or []:
        cid = str(s.get("id") or s.get("case_id") or "?")
        tools = s.get("tools_called") or []
        amounts = s.get("amounts") or []
        error = str(s.get("error") or "")[:200]
        row = {"id": cid, "tools_called": tools, "amounts": amounts}
        if error:
            row["error"] = error
        rows.append(row)
    return json.dumps(rows, default=str)


def _compact_world_shapes(world_samples: dict) -> dict:
    """Extract only the shape (key names and types) from world_samples for the builder.
    Never includes actual values — just the structure so the builder knows what keys to expect."""
    def _shape(val):
        if val is None:
            return None
        if isinstance(val, dict):
            return {k: _shape(v) for k, v in val.items()}
        if isinstance(val, list):
            return [_shape(val[0])] if val else []
        return type(val).__name__
    out = {}
    for tool, sample in (world_samples or {}).items():
        if sample is None:
            out[tool] = None
        elif isinstance(sample, dict) and sample.get("_error"):
            out[tool] = None  # call failed during survey
        else:
            out[tool] = _shape(sample)
    return out


def write_code(mold, tools, previous="", feedback="", dev_cases=None, dev_feedback="",
               interview=None, change_text="", failed_summaries=None, world_samples=None):
    payload = {"mold": mold, "world_tools": _compact_tools_for_builder(tools)}
    if interview:
        payload["interview"] = interview[-50:]
    if dev_cases:
        payload["dev_cases"] = dev_cases
    if change_text:
        payload["change_request"] = change_text
    if world_samples:
        # Include only shapes (key names, types) — no masked personal data values
        payload["world_shapes"] = _compact_world_shapes(world_samples)
    user = json.dumps(payload, ensure_ascii=False)
    if previous:
        mode = ("Apply this change request to the live code below "
                "(smallest diff; preserve unaffected rules)." if change_text else
                "Update the previous best code below with minimal targeted edits "
                "to fix the failures (do not rewrite from scratch).")
        user += f"\n\n{mode}\nPrevious code:\n```python\n{previous}\n```"
    if feedback:
        user += f"\n\nFailure summary (failed holdout cases — id, tools called, amounts, errors only):\n{feedback}"
    if failed_summaries:
        user += f"\n\nFailed holdout cases:\n{_safe_holdout_feedback(failed_summaries)}"
    if dev_feedback:
        user += f"\n\nDEV results:\n{dev_feedback}"
    return router.ask_code("BUILDER", SYSTEM, user[:100000], 240)
