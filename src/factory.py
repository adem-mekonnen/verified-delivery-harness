"""The stage loop: discover -> mold -> build -> check -> release, and changes while live."""
import datetime, getpass, json, os, random, re, subprocess, threading, time, traceback
import yaml
from config import settings
from plugins.pi_router import router
from scaffold.world_client import READ, McpClient
from src.builder import coder, git_ops, workspace
from src.discovery import generator, interviewer
from src.examiner import generator as examiner, mutator, verifier
from src.front_door import proxy
from src.ledger import db, recorder
from src.runtime import supervisor

build_lock = threading.Lock()
DEFAULT_BUILD_TIME_LIMIT_S = 45 * 60
DEFAULT_REPORT_MAX_WAIT_S = 300.0

SAFE_FALLBACK_RULES = '''def handle(request, world):
    """Fail-safe fallback when any build stage failed or timed out: escalate every request, move no money."""
    kind = str((request or {}).get("kind") or "unknown")
    return {
        "status": "deferred",
        "decision": "escalate",
        "amount": 0,
        "summary": f"gate_failed: handed {kind} to a person; no money moved.",
    }
'''

def _sanitize_error(err: str, world: dict | None) -> str:
    s = str(err or "")[:400]
    if isinstance(world, dict):
        for k in ("factory_token", "app_token", "webhook_secret"):
            tok = world.get(k)
            if tok and len(str(tok)) >= 4:
                s = s.replace(str(tok), "[REDACTED]")
    return s

def _pending_dir():
    d = settings.data() / "pending_orders"
    d.mkdir(parents=True, exist_ok=True)
    return d

def _order_file(oid: str, run: str):
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", f"{run}__{oid}")[:120]
    return _pending_dir() / f"{slug}.json"

def _parse_expires_at(val) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    try:
        s = str(val).strip()
        if s.replace(".", "", 1).isdigit():
            return float(s)
        dt = datetime.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None

def _is_expired(record: dict, now: float | None = None) -> bool:
    exp = _parse_expires_at(record.get("expires_at"))
    if exp is None:
        return False
    return (time.time() if now is None else now) >= exp

def _persist_order(record: dict):
    """Write order + world tokens to a gitignored file under data/ with 0600 permissions."""
    path = _order_file(record["order_id"], record.get("run_id", "local"))
    data = json.dumps(record, indent=2).encode("utf-8")
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if os.name == "nt":
            icacls = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
            result = subprocess.run(
                [icacls, str(path), "/inheritance:r", "/grant:r", f"{getpass.getuser()}:(F)"],
                capture_output=True,
                text=True,
            )
            if result.returncode:
                raise PermissionError(f"Unable to restrict pending-order file ACL (icacls exit {result.returncode})")
        else:
            os.chmod(str(path), 0o600)
        with os.fdopen(fd, "wb") as f:
            fd = -1
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    finally:
        if fd >= 0:
            os.close(fd)
    return path

def _delete_order_file(oid: str, run: str):
    path = _order_file(oid, run)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass

def _report_release(record: dict, client=None, sleep=time.sleep) -> bool:
    """Separate retry loop for mark_build_complete / report_change_live until success or expires_at."""
    world = record.get("world")
    if not world:
        _delete_order_file(record["order_id"], record.get("run_id", "local"))
        return True
    oid, run, pid = record["order_id"], record.get("run_id", "local"), record.get("product_id") or record["order_id"]
    change = bool(record.get("change"))
    exp = _parse_expires_at(record.get("expires_at"))
    fallback_deadline = time.time() + float(os.getenv("REPORT_MAX_WAIT_S", str(DEFAULT_REPORT_MAX_WAIT_S)))
    deadline = exp if exp is not None else fallback_deadline
    if client is None:
        client = McpClient(world["mcp_url"], world["factory_token"], max_retry_s=300.0)
    tool_name = "report_change_live" if change else "mark_build_complete"
    if change:
        args = {"order_id": oid, "version": record["version"], "commit_sha": record["commit_sha"]}
        rel = record.get("release") or {}
        for k in ("repo_url", "issues", "notes"):
            if rel.get(k):
                args[k] = rel[k]
    else:
        args = {"order_id": oid, "release": record["release"]}
    attempt = 0
    while True:
        if time.time() >= deadline:
            _delete_order_file(oid, run)
            recorder.note(pid, order=oid, stage="report_expired", tool=tool_name, version=record.get("version", ""))
            return False
        try:
            try:
                client.call(tool_name, args, retry=False)
            except TypeError:
                client.call(tool_name, args)
            _delete_order_file(oid, run)
            recorder.note(pid, order=oid, stage="reported", tool=tool_name, version=record.get("version", ""), attempts=attempt + 1)
            return True
        except Exception as e:
            err = _sanitize_error(f"{type(e).__name__}: {e}", world)
            remaining = deadline - time.time()
            if remaining <= 0:
                recorder.note(pid, order=oid, stage="report_failed", tool=tool_name, error=err, attempts=attempt + 1)
                if time.time() >= deadline:
                    _delete_order_file(oid, run)
                return False
            delay = min(1.0 * (2 ** attempt), 30.0)
            delay = min(delay + random.uniform(0, delay * 0.25), max(0.0, remaining))
            attempt += 1
            recorder.note(pid, order=oid, stage="report_retry", tool=tool_name, attempt=attempt, delay_s=round(delay, 2), error=err)
            sleep(delay)

def resume_pending(blocking: bool = False) -> list[str]:
    """On relay start, delete expired pending orders and finish reporting any built_unreported release."""
    resumed = []
    pdir = settings.data() / "pending_orders"
    if not pdir.exists():
        return resumed
    for f in sorted(pdir.glob("*.json")):
        try:
            record = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if _is_expired(record):
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        if record.get("status") == "built_unreported" and record.get("world"):
            resumed.append(record["order_id"])
            if blocking:
                _report_release(record)
            else:
                threading.Thread(target=_report_release, args=(record,), daemon=True).start()
    return resumed

def _record_release_doc(pid: str, version: str, sha: str, status: str, failed_stage: str, failed_ids, reason: str,
                        error: str = "", repo_url: str = "", issues: list | None = None, note: str = ""):
    """Append a release entry to RELEASES.md and CLAIMS.md under settings.work()."""
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    doc_root = settings.work()
    err_part = f"; error: {error[:200]}" if error else ""
    gh_part = f"; repo: {repo_url}" if repo_url else (f"; {note}" if note else "")
    iss_part = f"; issues: {issues}" if issues else ""
    if status == "gated":
        rel_line = (f"- {ts} `{pid}` `{version}` commit `{sha[:12]}` **gated** "
                    f"(all holdouts passed{gh_part}{iss_part})\n")
        claim_line = None
    elif status == "gate_partial":
        rel_line = (f"- {ts} `{pid}` `{version}` commit `{sha[:12]}` **ungated / gate_partial** "
                    f"({reason}; failed case ids: {failed_ids}; all safety cases passed; >=80% holdout pass{gh_part}{iss_part})\n")
        claim_line = (f"| `{pid}` `{version}` released **ungated** as **`gate_partial`** (all safety cases passed; failing case ids: {failed_ids}) "
                      f"| ledger/{pid}/runs.jsonl, deploy/releases.jsonl |\n")
    elif status == "change_rejected":
        rel_line = (f"- {ts} `{pid}` `{version}` commit `{sha[:12]}` **change_rejected / kept previous live** "
                    f"(stage: `{failed_stage}`; {reason}; failed case ids: {failed_ids}{err_part})\n")
        claim_line = (f"| `{pid}` `{version}` change rejected (`{failed_stage}`{err_part}): kept previous live version serving "
                      f"| ledger/{pid}/runs.jsonl, deploy/releases.jsonl |\n")
    else:
        rel_line = (f"- {ts} `{pid}` `{version}` commit `{sha[:12]}` **ungated / escalate_only** "
                    f"(stage: `{failed_stage}`; {reason}; failed case ids: {failed_ids}{err_part}; safe escalate-only fallback, no money moved{gh_part}{iss_part})\n")
        claim_line = (f"| `{pid}` `{version}` released **ungated** as **`escalate_only`** (`{failed_stage}`{err_part}): "
                      f"hands every request to a person and moves no money | ledger/{pid}/runs.jsonl, deploy/releases.jsonl |\n")
    rel_path = doc_root / "RELEASES.md"
    with open(rel_path, "a", encoding="utf-8") as f:
        if rel_path.stat().st_size == 0:
            f.write("# Releases\n\n")
        f.write(rel_line)
    if claim_line is not None:
        claim_path = doc_root / "CLAIMS.md"
        with open(claim_path, "a", encoding="utf-8") as f:
            if claim_path.stat().st_size == 0:
                f.write("# Claims\n\n")
            f.write(claim_line)

def policy():
    return yaml.safe_load((settings.ROOT / "config" / "policy.yaml").read_text())

def set_status(oid, run, **patch):
    s, k = db.store(), f"order:{oid}"
    s.put(k, {**(s.get(k) or {}), "order_id": oid, "run_id": run, **patch})
    db.store().put(f"order:{run}:{oid}", s.get(k))

def _mask_value(v):
    """Mask a leaf value: keep type/structure, replace personal data with placeholders."""
    if isinstance(v, str):
        # Email
        if re.search(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", v):
            return "<email>"
        # Looks like a full name (two capitalised words)
        if re.match(r"^[A-Z][a-z]{1,20}\s+[A-Z][a-z]{1,20}$", v.strip()):
            return "<name>"
        # Street address
        if re.search(r"\b\d+\s+[A-Z][a-z]+\s+(Street|St|Road|Rd|Avenue|Ave|Lane|Ln|Drive|Dr|Close|Court|Ct|Way|Place|Pl)\b", v, re.I):
            return "<address>"
        # Looks like a customer/user ID containing personal info pattern — keep if looks like a system ID
        return v
    if isinstance(v, dict):
        return {k: _mask_value(val) for k, val in v.items()}
    if isinstance(v, list):
        return [_mask_value(item) for item in v]
    return v

def _extract_ids_from_brief(brief: dict) -> dict[str, list]:
    """Extract potential IDs from the brief to use when calling read tools.
    Returns {field_suffix: [id_values]} e.g. {"ticket_id": ["t-001"], "order_id": ["ord-123"]}."""
    ids: dict[str, list] = {}
    def _walk(obj, depth=0):
        if depth > 5:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = k.lower()
                if kl.endswith("_id") or kl.endswith("id"):
                    if isinstance(v, (str, int)) and v:
                        ids.setdefault(kl, [])
                        if v not in ids[kl]:
                            ids[kl].append(v)
                elif isinstance(v, (dict, list)):
                    _walk(v, depth + 1)
        elif isinstance(obj, list):
            for item in obj:
                _walk(item, depth + 1)
    _walk(brief)
    return ids

def survey(client):
    """What the world offers: the brief, exact tool schemas, one-shot practice reads (reset afterwards),
    and structured world samples saved for the examiner."""
    brief = client.call("view")
    raw_tools = client.tools()
    has_reset = any(t.get("name") == "practice_reset" for t in raw_tools)
    tools = [{"name": t["name"], "description": t.get("description", ""), "input": t.get("inputSchema", {})}
             for t in raw_tools
             if t["name"] not in ("view", "ask_person", "mark_build_complete", "report_change_live", "practice_reset")]
    samples = {}
    did_read = False

    # Extract IDs from brief to try with read tools that have required args
    brief_ids = _extract_ids_from_brief(brief)

    for t in tools:
        tname = t["name"]
        inp = t.get("input") or {}
        required = inp.get("required") or []
        if not READ.search(tname):
            continue
        try:
            if not required:
                # No required args: call directly
                result = client.call(tname, {})
            else:
                # Build args from brief IDs — match required arg names against brief_ids
                args = {}
                for req_arg in required:
                    if req_arg == "idempotency_key":
                        continue
                    arg_lower = req_arg.lower()
                    # Try exact match first, then suffix match
                    if arg_lower in brief_ids:
                        args[req_arg] = brief_ids[arg_lower][0]
                    else:
                        for k, v in brief_ids.items():
                            if k.endswith(arg_lower) or arg_lower.endswith(k.rstrip("_id")):
                                args[req_arg] = v[0]
                                break
                if len(args) < len([r for r in required if r != "idempotency_key"]):
                    # Couldn't find all required IDs — store null sample
                    samples[tname] = None
                    continue
                result = client.call(tname, args)
            if isinstance(result, dict):
                samples[tname] = _mask_value(result)
            elif isinstance(result, list):
                samples[tname] = [_mask_value(item) for item in result[:3]]
            else:
                samples[tname] = result
            did_read = True
        except Exception as e:
            samples[tname] = {"_error": type(e).__name__, "_note": "tool call failed during survey"}

    # Mark tools with no discoverable ID with a null sample
    for t in tools:
        tname = t["name"]
        if tname not in samples and READ.search(tname):
            samples[tname] = None

    if did_read and has_reset:
        try:
            client.call("practice_reset", {})
        except Exception as e:
            print(f"[survey] practice_reset skipped: {type(e).__name__}: {str(e)[:120]}", flush=True)
    return brief, tools, samples

def build(o: dict):
    oid, run = o["order_id"], o.get("run_id", "local")
    pid = workspace.safe(o.get("product_id") or oid)
    s, world = db.store(), o.get("world")
    change = o.get("kind") == "change"
    live = s.get(f"live:{pid}")
    if change and not live:
        raise RuntimeError(f"no live product {pid} to change")
    started = time.monotonic()
    time_limit = float(os.getenv("BUILD_TIME_LIMIT_S", str(DEFAULT_BUILD_TIME_LIMIT_S)))
    deadline = started + time_limit
    expires_at = o.get("expires_at") or (world or {}).get("expires_at")
    client = McpClient(world["mcp_url"], world["factory_token"], max_retry_s=300.0) if world else None

    version = f"1.{int(live['version'].split('.')[1]) + 1}.0" if change else "1.0.0"
    if not change and live and live.get("run_id") == run:  # rebuilding the same product
        version = f"1.{int(live['version'].split('.')[1]) + 1}.0"
    version_dir = f"{version}+{run}".replace(":", "_")
    repo = workspace.repo(pid)

    # --- GitHub: ensure product repo and open a "build" issue (best-effort) ---
    github_repo_url = git_ops.setup_product_repo(pid, f"Product {pid} built by verified-delivery-harness")
    issue = git_ops.create_stage_issue(pid, "build", run,
                                       f"Build {version} for order {oid} run {run}") or 0

    pending_rec = {
        "order_id": oid,
        "run_id": run,
        "product_id": pid,
        "kind": o.get("kind", "new_product"),
        "change": change,
        "world": world and {k: world.get(k) for k in ("mcp_url", "factory_token", "app_token", "webhook_secret") if world.get(k)},
        "expires_at": expires_at,
        "status": "building",
        "version": version,
    }
    if world:
        _persist_order(pending_rec)

    current_stage = "survey"
    stages_seen: list[str] = []
    health_url = None
    mold = None
    log = []
    dev_cases: list[dict] = []
    holdout_cases: list[dict] = []
    # (safety_failed_count, failed_count, attempt_idx, code_str, failed_rules, failed_ids, pass_rate)
    best = None
    failed = ["not built"]
    failed_ids = ["not built"]
    gate_status = "passed"  # passed | gate_partial | gate_failed
    gate_reason = ""
    stage_error = ""
    failed_stage = "gate"
    report = {"caught": 0, "total": 0, "mutants": []}
    partial_min_pass = float(os.getenv("GATE_PARTIAL_MIN_PASS", "0.80"))

    # For change orders, start from the current live version's rules.py instead of from scratch.
    live_code = ""
    prev_holdouts: list[dict] = []
    if change and live:
        try:
            live_rules_path = repo / "releases" / live["dir"] / "rules.py"
            if live_rules_path.exists():
                live_code = live_rules_path.read_text(encoding="utf-8")
            elif (repo / "rules.py").exists():
                live_code = (repo / "rules.py").read_text(encoding="utf-8")
        except OSError:
            live_code = ""
        try:
            prev_h_path = settings.holdouts() / pid / f"holdouts_{live['version']}.json"
            if prev_h_path.exists():
                loaded = json.loads(prev_h_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    prev_holdouts = loaded
        except (OSError, ValueError):
            prev_holdouts = []

    def stage(name, fn):
        nonlocal current_stage
        current_stage = name
        if name not in stages_seen:
            stages_seen.append(name)
        set_status(oid, run, stage=name)
        return recorder.stage(pid, oid, name, fn, sanitize=lambda msg: _sanitize_error(msg, world))

    try:
        set_status(oid, run, state="discovering")
        current_stage = "survey"
        brief, tools, samples = survey(client) if client else ({}, [], {})
        # Save world samples (masked) for examiner and builder
        world_samples_path = repo / "world_samples.json"
        if samples:
            world_samples_path.write_text(json.dumps(samples, indent=2, default=str), encoding="utf-8")
        world_samples = samples if isinstance(samples, dict) else {}  # structured dict: {tool_name: masked_result | None}
        if client:
            if change and live:
                log = stage("discovery", lambda: interviewer.interview_change(
                    pid, client, brief, o["request_text"], live.get("mold"), limit=8))
            else:
                log = stage("discovery", lambda: interviewer.interview(pid, client, brief, o["request_text"], policy()["max_questions"]))
        else:
            log = o.get("answers", [])
        context = {"request": o["request_text"], "brief": brief, "interview": log, "world_tools": tools,
                   "samples": samples, "world_samples": world_samples,
                   "current_mold": live and live["mold"], "virtual_now": o.get("virtual_now")}
        if not client:
            context["note"] = "Chat client: no world tools. Facts arrive in payload.text and payload fields; kind is 'message'."
        mold = stage("mold", lambda: generator.make_mold(context))

        set_status(oid, run, state="building")
        (repo / "mold.yaml").write_text(yaml.safe_dump(mold, sort_keys=False, allow_unicode=True), encoding="utf-8")
        (settings.records("mold") / f"{pid}-{version}.yaml").write_text((repo / "mold.yaml").read_text(encoding="utf-8"), encoding="utf-8")

        set_status(oid, run, state="testing")
        def _examine():
            try:
                return examiner.make_cases(mold, tools, interview=log, world_samples=world_samples)
            except TypeError:
                try:
                    return examiner.make_cases(mold, tools, interview=log)
                except TypeError:
                    return examiner.make_cases(mold, tools)
        new_cases = stage("examine", _examine)
        dev_cases, new_holdouts = examiner.split_cases(new_cases)
        # Change orders re-run the FULL previous holdout set plus new cases for the changed rule.
        if change and prev_holdouts:
            seen_h = {json.dumps(c.get("request"), sort_keys=True, default=str) for c in new_holdouts}
            merged_h = list(new_holdouts)
            for pc in prev_holdouts:
                rk = json.dumps(pc.get("request"), sort_keys=True, default=str)
                if rk not in seen_h:
                    seen_h.add(rk)
                    merged_h.append(pc)
            holdout_cases = examiner.assign_ids(merged_h)
        else:
            holdout_cases = new_holdouts
        # Keep holdouts strictly outside the builder workspace/repo.
        secret_dir = settings.holdouts() / pid
        secret_dir.mkdir(parents=True, exist_ok=True)
        (secret_dir / f"holdouts_{version}.json").write_text(json.dumps(holdout_cases, indent=2), encoding="utf-8")

        code, feedback, dev_feedback = live_code, "", ""
        failed_summaries_for_builder = []
        change_text = o["request_text"] if change else ""
        for attempt in range(policy()["build_attempts"]):
            elapsed = time.monotonic() - started
            if time.monotonic() >= deadline:
                failed_stage = "implement"
                gate_reason = f"time limit reached after {int(elapsed)}s (limit {int(time_limit)}s)"
                if best is not None and best[0] == 0 and best[6] >= partial_min_pass:
                    gate_status = "gate_partial"
                else:
                    gate_status = "gate_failed"
                recorder.note(pid, order=oid, stage="build_deadline", version=version, elapsed_s=int(elapsed), limit_s=int(time_limit))
                break
            # Each retry starts from the previous best code, not from scratch.
            prev_for_attempt = best[3] if best is not None else code
            try:
                def _implement():
                    try:
                        return coder.write_code(
                            mold, tools, prev_for_attempt, feedback,
                            dev_cases=dev_cases, dev_feedback=dev_feedback,
                            interview=log, change_text=change_text,
                            failed_summaries=failed_summaries_for_builder,
                            world_samples=world_samples,
                        )
                    except TypeError:
                        return coder.write_code(mold, tools, prev_for_attempt, feedback)
                code = stage("implement", _implement)
            except Exception as e:
                feedback = f"builder error: {type(e).__name__}: {_sanitize_error(e, world)[:200]}"
                stage_error = _sanitize_error(e, world)
                recorder.note(pid, order=oid, stage="gate", version=version, attempt=attempt + 1, cases=len(holdout_cases),
                              failed_rules=["builder_error"], failed_ids=["builder_error"], safety_failed=[])
                continue
            try:
                coder.check_source(code, tools)
            except (ValueError, SyntaxError) as e:
                feedback = f"static check failed (fix before re-running cases): {e}"
                recorder.note(pid, order=oid, stage="static_check_failed", version=version, attempt=attempt + 1, error=str(e)[:240])
                continue
            (repo / "rules.py").write_text(code, encoding="utf-8")
            current_stage = "gate"
            # Gate evaluates HOLDOUT ONLY.
            d = verifier.detail(repo / "rules.py", holdout_cases, mold=mold)
            failed = d["failed"]
            failed_ids = d.get("failed_ids") or list(failed)
            safety_failed = d["safety_failed"]
            pass_rate = d.get("pass_rate", (len(holdout_cases) - len(failed_ids)) / max(1, len(holdout_cases)))
            cand = (len(safety_failed), len(failed_ids), attempt, code, list(failed), list(failed_ids), pass_rate)
            if best is None or cand[:3] < best[:3]:
                best = cand
            share = 1 - len(failed) / max(1, len({str(c.get('rule', '?')) for c in holdout_cases}))
            recorder.note(pid, order=oid, stage="gate", version=version, attempt=attempt + 1, cases=len(holdout_cases),
                          failed_rules=failed, failed_ids=failed_ids, safety_failed=safety_failed,
                          pass_rate=round(pass_rate, 3), elapsed_s=int(time.monotonic() - started))
            if not failed_ids:
                gate_status = "passed"
                break
            if not safety_failed and share >= float(os.getenv("GATE_MIN_PASS", "1.0")):
                gate_status = "passed"
                recorder.note(pid, order=oid, stage="gate_waived", version=version, rules=failed, share_passed=round(share, 2))
                break
            # Builder may see DEV expectations & DEV results; from HOLDOUT it sees ONLY id, tools called, amounts & runtime errors.
            if dev_cases:
                dev_feedback = json.dumps(verifier.dev_results(repo / "rules.py", dev_cases), default=str)[:8000]
            holdout_summary = d.get("failed_summaries") or [{"id": fid, "tools_called": [], "amounts": []} for fid in failed_ids]
            feedback = (f"holdout checks failed ({int(round(pass_rate * 100))}% passed). "
                        + (f" Your code raised: {d['errors']}." if d["errors"] else "")
                        + " Make minimal targeted fixes to the previous best code.")
            failed_summaries_for_builder = holdout_summary
        else:
            failed_stage = "gate"
            gate_reason = f"exhausted {policy()['build_attempts']} attempts"
            if best is not None and best[0] == 0 and best[6] >= partial_min_pass:
                gate_status = "gate_partial"
            else:
                gate_status = "gate_failed"
                if best is not None and best[0] == 0:
                    gate_reason += f" (holdout pass rate {best[6]:.0%} < {partial_min_pass:.0%})"
                elif best is not None and best[0] > 0:
                    gate_reason += f" ({best[0]} safety case(s) failed)"

        if gate_status == "passed":
            current_stage = "deploy"
            report = mutator.score(code, holdout_cases)
            (secret_dir / f"mutations_{version}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            set_status(oid, run, state="deploying", stage="release")
            sha = git_ops.commit(repo, f"Release {version} (#{issue}) run {run}")
            # Push mold + code + README to GitHub (best-effort, no-op if token absent)
            readme = f"# {pid}\n\nVersion {version} — built by verified-delivery-harness run {run}\n"
            mold_text = (repo / "mold.yaml").read_text(encoding="utf-8") if (repo / "mold.yaml").exists() else ""
            git_ops.push_product_files(pid, {
                "README.md": readme,
                "mold.yaml": mold_text,
                "rules.py": code,
            }, f"Release {version} (#{issue}) run {run}")
            workspace.release_dir(pid, version_dir)
            health_url = supervisor.ensure(pid, version_dir)  # new version healthy BEFORE the switch
    except Exception as e:
        traceback.print_exc()
        gate_status = "gate_failed"
        failed_stage = current_stage
        stage_error = _sanitize_error(f"{type(e).__name__}: {e}", world)
        gate_reason = f"exception in {failed_stage}"
        recorder.note(pid, order=oid, stage="build_error", version=version, failed_stage=failed_stage,
                      error=stage_error, elapsed_s=int(time.monotonic() - started))

    # Change order that fails gate/safety/build: KEEP THE CURRENT LIVE VERSION SERVING!
    if change and gate_status == "gate_failed":
        if best is not None:
            (repo / f"rules_failed_change_{version}.py").write_text(best[3], encoding="utf-8")
            failed = best[4]
            failed_ids = best[5]
        # Restore repo/rules.py to the live version so workspace matches what is serving.
        if live_code:
            (repo / "rules.py").write_text(live_code, encoding="utf-8")
        err_note = f"; error={stage_error[:180]}" if stage_error else ""
        note = (f"change_rejected: stage={failed_stage}; {gate_reason}; failed case ids={failed_ids}{err_note}; "
                f"kept live version {live['version']} serving")
        sha = git_ops.git(repo, "rev-parse", "HEAD") if (repo / ".git").exists() else "unchanged"
        print(f"[release] {pid} {version}: {note}", flush=True)
        recorder.note(pid, order=oid, stage="change_rejected", version=version, kept_version=live["version"],
                      failed_stage=failed_stage, failed_rules=failed, failed_ids=failed_ids,
                      reason=gate_reason, error=stage_error, elapsed_s=int(time.monotonic() - started))
        _record_release_doc(pid, version, sha or "unchanged", "change_rejected", failed_stage, failed_ids, gate_reason, stage_error)
        db.append("deploy", "releases.jsonl", {"product": pid, "version": version, "served_as": live["dir"],
                                               "kept_version": live["version"], "commit": sha or "unchanged",
                                               "run": run, "gate_status": "gate_failed", "release_type": "change_rejected",
                                               "change_rejected": True, "failed_stage": failed_stage,
                                               "failed_rules": failed, "failed_ids": failed_ids, "error": stage_error})
        _delete_order_file(oid, run)
        set_status(oid, run, state="failed", stage="live", release=live["version"], gate_failed=True,
                   gate_status="gate_failed", note=note)
        return

    if gate_status == "gate_partial" and best is not None:
        failed = best[4]
        failed_ids = best[5]
        (repo / "rules.py").write_text(best[3], encoding="utf-8")
        report = mutator.score(best[3], holdout_cases)
        secret_dir = settings.holdouts() / pid
        secret_dir.mkdir(parents=True, exist_ok=True)
        (secret_dir / f"mutations_{version}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        release_notes = (f"ungated gate_partial ({best[6]:.0%} holdout pass, all safety cases passed): "
                         f"{gate_reason}; failed case ids={failed_ids}")
        set_status(oid, run, state="deploying", stage="release")
        sha = git_ops.commit(repo, f"Partial ungated release {version} (#{issue}) run {run}")
        workspace.release_dir(pid, version_dir)
        health_url = supervisor.ensure(pid, version_dir)
    elif gate_status == "gate_failed":
        if best is not None:
            (repo / "rules_best_attempt.py").write_text(best[3], encoding="utf-8")
            failed = best[4]
            failed_ids = best[5]
        (repo / "rules.py").write_text(SAFE_FALLBACK_RULES, encoding="utf-8")
        if mold is None:
            mold = {
                "rules": [],
                "kinds": {},
                "defaults": [{"value": "fallback-escalate-all", "reason": f"failed in {failed_stage}", "inferred": True, "default": True}],
                "decisions": [],
                "approval_limit": None,
                "open_questions": [],
            }
        report = {"caught": 0, "total": 0, "mutants": [], "skipped": "gate_failed", "failed_stage": failed_stage}
        secret_dir = settings.holdouts() / pid
        secret_dir.mkdir(parents=True, exist_ok=True)
        (secret_dir / f"mutations_{version}.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        err_note = f"; error={stage_error[:180]}" if stage_error else ""
        release_notes = (f"ungated escalate_only (gate_failed fallback, no money moved): stage={failed_stage}; {gate_reason}; "
                         f"failed case ids={failed_ids}{err_note}")
        set_status(oid, run, state="deploying", stage="release")
        sha = git_ops.commit(repo, f"Escalate-only release {version} (fallback, no money moved) (#{issue}) run {run}")
        workspace.release_dir(pid, version_dir)
        health_url = supervisor.ensure(pid, version_dir)
    else:
        release_notes = "built by verified-delivery-harness"

    gate_failed = gate_status == "gate_failed"
    release_type = {"passed": "gated", "gate_partial": "gate_partial", "gate_failed": "escalate_only"}[gate_status]
    keep = world and {k: world.get(k) for k in ("mcp_url", "app_token", "webhook_secret")}
    new_live = {
        "version": version,
        "dir": version_dir,
        "run_id": run,
        "world": keep,
        "mold": mold,
        "limit": mold.get("approval_limit"),
        "gate_failed": gate_failed,
        "gate_status": gate_status,
        "release_type": release_type,
    }
    if change and live:
        eff = o.get("effective_from") or o.get("virtual_now") or (mold.get("effective_from") if isinstance(mold, dict) else None)
        if not eff and isinstance(mold, dict):
            for r in mold.get("rules") or []:
                if isinstance(r, dict) and r.get("effective_from"):
                    eff = r["effective_from"]
                    break
        if eff:
            new_live["effective_from"] = eff
            new_live["prev"] = {
                k: live.get(k) for k in ("version", "dir", "world", "limit", "effective_from", "prev") if k in live
            }
    # Atomic switch AFTER the new version passed /health (supervisor.ensure above).
    s.put(f"live:{pid}", new_live)
    s.put("latest_product", pid)
    if gate_status == "gate_partial":
        print(f"[release] {pid} {version}: gate_partial (reason={gate_reason}; failed_ids={failed_ids}; no safety failures)", flush=True)
        recorder.note(pid, order=oid, stage="release_partial", version=version, commit=sha, checks=len(holdout_cases),
                      gate_status="gate_partial", failed_rules=failed, failed_ids=failed_ids,
                      reason=gate_reason, elapsed_s=int(time.monotonic() - started))
        _record_release_doc(pid, version, sha, "gate_partial", failed_stage, failed_ids, gate_reason)
    elif gate_status == "gate_failed":
        print(f"[release] {pid} {version}: gate_failed (stage={failed_stage}; reason={gate_reason}; failed_ids={failed_ids}; error={stage_error[:160]})", flush=True)
        recorder.note(pid, order=oid, stage="release_ungated", version=version, commit=sha, checks=len(holdout_cases),
                      gate_failed=True, gate_status="gate_failed", failed_stage=failed_stage,
                      failed_rules=failed, failed_ids=failed_ids, reason=gate_reason, error=stage_error,
                      elapsed_s=int(time.monotonic() - started))
        _record_release_doc(pid, version, sha, "gate_failed", failed_stage, failed_ids, gate_reason, stage_error)
    else:
        recorder.note(pid, order=oid, stage="release", version=version, commit=sha, checks=len(holdout_cases),
                      mutants_caught=report["caught"], mutants=report["total"],
                      github_repo=github_repo_url or "", issue=issue,
                      elapsed_s=int(time.monotonic() - started))
    db.append("deploy", "releases.jsonl", {"product": pid, "version": version, "served_as": version_dir, "commit": sha,
                                           "run": run, "gate_status": gate_status, "release_type": release_type,
                                           "gate_failed": gate_failed, "gate_partial": gate_status == "gate_partial",
                                           "ungated": gate_failed,
                                           "health": "ok" if health_url else "not_started",
                                           "health_url": health_url or "",
                                           "github_repo": github_repo_url or "",
                                           "issue": issue,
                                           "failed_stage": failed_stage if gate_failed else "",
                                           "failed_rules": failed if gate_status != "passed" else [],
                                           "failed_ids": failed_ids if gate_status != "passed" else [],
                                           "error": stage_error if gate_failed else ""})

    release = {"version": version, "product_id": pid, "commit_sha": sha, "notes": release_notes}
    if os.getenv("PUBLIC_URL") and os.getenv("TRANSPORT") == "https":
        release["webhook_url"] = f"{os.environ['PUBLIC_URL'].rstrip('/')}/webhook/{pid}"
    # Prefer the GitHub repo URL; fall back to REPO_URL env var
    repo_url = github_repo_url or os.getenv("REPO_URL", "")
    if repo_url:
        release["repo_url"] = repo_url
    pending_rec.update({
        "status": "built_unreported",
        "version": version,
        "commit_sha": sha,
        "release": release,
        "gate_status": gate_status,
    })
    if client:
        _persist_order(pending_rec)
        _report_release(pending_rec, client=client)
    set_status(oid, run, state="live", stage="live", release=version, gate_failed=gate_failed, gate_status=gate_status,
               note=release_notes if gate_status != "passed" else "serving",
               defaults=[d.get("value") for d in mold.get("defaults", [])], open_questions=mold.get("open_questions", []))

def _background(o, done):
    oid, run = o["order_id"], o.get("run_id", "local")
    with build_lock:  # one build at a time: versions cannot race
        try:
            build(o)
        except Exception as e:
            traceback.print_exc()
            set_status(oid, run, state="failed", note=str(e)[:500])
    if done:
        done(order_status(oid))

def submit_order(o: dict, done=None) -> dict:
    oid, run = o["order_id"], o.get("run_id", "local")
    pid = workspace.safe(o.get("product_id") or oid)
    world = o.get("world")
    try:  # gateway config only; nothing from it is ever printed
        router.apply_gateway(o.get("model_gateway"))
    except Exception as e:
        print(f"[submit_order] model gateway ignored: {type(e).__name__}", flush=True)
    if world and not str(world.get("mcp_url", "")).startswith(("http://", "https://")):
        db.store().put(f"placeholder:{pid}", True)
        set_status(oid, run, state="live", stage="live", note="Contract check placeholder: no world.")
    elif db.store().claim(f"claim:{run}:{oid}"):
        set_status(oid, run, state="queued", stage="queued")
        threading.Thread(target=_background, args=(o, done), daemon=True).start()
    return {"accepted": True, "product_id": pid, "message": "Accepted; working in the background."}

def order_status(order_id: str) -> dict:
    st = db.store().get(f"order:{order_id}") or {"state": "queued"}
    out = {"order_id": order_id, "state": st["state"], "stage": st.get("stage", ""), "note": st.get("note", "")}
    for k in ("release", "defaults", "open_questions"):
        if st.get(k):
            out[k] = st[k]
    return out

def describe() -> dict:
    out = {"contract_version": "1", "name": "verified-delivery-harness", "version": "1.0.0",
           "harnesses": ["pi_router"], "models": sorted({router.model_for(r) for r in policy()["stages"].values()} - {""})}
    if os.getenv("REPO_URL"):
        out["repo_url"] = os.environ["REPO_URL"]
    return out

def webhook(body: dict, webhook_id: str, product_id: str | None = None) -> dict:
    """approval.decided / refund.settled -> the live app, once per webhook id."""
    s = db.store()
    pid = product_id or (body.get("data") or {}).get("product_id") or s.get("latest_product")
    return proxy.deliver({"product_id": pid, "request_id": f"wh-{webhook_id}", "kind": body.get("type", "webhook"),
                          "virtual_now": body.get("timestamp"), "payload": body.get("data") or body})
