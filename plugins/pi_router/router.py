"""Routes each stage to a model on any OpenAI-compatible endpoint."""
import json, os, re, sys, time
from pathlib import Path
import httpx

def model_for(role: str) -> str:
    return os.getenv(f"{role}_MODEL") or os.getenv("LLM_MODEL") or ""

calls = 0

def guard():
    """Kill switch (create the KILL_FILE) and a model-call budget for this process."""
    global calls
    if os.path.exists(os.getenv("KILL_FILE", "data/KILL")):
        raise RuntimeError("kill switch is on")
    calls += 1
    if calls > int(os.getenv("MAX_MODEL_CALLS", "2000")):
        raise RuntimeError("model call budget used up")

def cost(model, usage) -> float:
    f = Path(__file__).with_name("pricing.json")
    p = json.loads(f.read_text()).get(model, {}) if f.exists() else {}
    return (usage.get("prompt_tokens", 0) * p.get("in", 0) + usage.get("completion_tokens", 0) * p.get("out", 0)) / 1e6

_last = 0.0
_length_demoted: set[str] = set()

def models_for(role: str) -> list[str]:
    """The stage's model, then LLM_FALLBACK_MODELS (comma separated), then an optional stronger model.
    Models that returned finish_reason=length earlier in this process are tried last."""
    extra = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip()]
    strong = (os.getenv(f"{role}_STRONG_MODEL") or os.getenv("LLM_STRONG_MODEL") or "").strip()
    seen, out = set(), []
    for m in [model_for(role), *extra, strong]:
        if m and m not in seen:
            seen.add(m)
            out.append(m)
    fresh = [m for m in out if m not in _length_demoted]
    demoted = [m for m in out if m in _length_demoted]
    return [*fresh, *demoted]

def pace():
    """LLM_MIN_INTERVAL seconds between calls keeps a free tier under its requests-per-minute limit."""
    global _last
    wait = float(os.getenv("LLM_MIN_INTERVAL", "0")) - (time.time() - _last)
    if wait > 0:
        time.sleep(wait)
    _last = time.time()

def _reasoning_config(base: str):
    """Return OpenRouter reasoning payload or None."""
    if "openrouter.ai" not in (base or "").lower():
        return None
    effort = (os.getenv("LLM_REASONING_EFFORT") or "low").strip().lower()
    if effort in ("", "off", "none", "false", "0"):
        return None
    return {"effort": effort}

def _redact_key(text, key: str) -> str:
    s = str(text)
    return s.replace(key, "[REDACTED]") if key else s

def _base_and_key(role: str) -> tuple[str, str | None]:
    base = (os.getenv(f"{role}_BASE_URL") or os.getenv("SIMHOURS_MODEL_OPENAI_BASE_URL") or os.getenv("LLM_BASE_URL")
            or "https://openrouter.ai/api/v1")
    key = (os.getenv(f"{role}_API_KEY") or os.getenv("SIMHOURS_MODEL_API_KEY") or os.getenv("LLM_API_KEY")
           or os.getenv("OPENROUTER_API_KEY"))
    return base, key

def chat(role: str, system: str, user: str, timeout: float = 120, parse=None, attempts=None):
    """One model call with retries. A rate limit waits (Retry-After if given) and moves to the next model;
    finish_reason=length doubles max_tokens (cap 32000) and moves to the next model; a parse failure retries at
    a higher temperature; OpenRouter 400 with reasoning retries once without reasoning."""
    # each stage may use its own provider (BUILDER_BASE_URL / BUILDER_API_KEY), which doubles free-tier limits
    base, key = _base_and_key(role)
    models = models_for(role)
    if not key or not models:
        raise RuntimeError("Set LLM_API_KEY and LLM_MODEL in .env")
    if len(models) == 1:
        print(f"[model] WARNING: {role} has only one model ({models[0]}); no fallback configured", file=sys.stderr, flush=True)
    guard()
    default_max = 16384 if role == "BUILDER" else 8192 if role == "MOLD" else 4096
    max_tokens = min(int(os.getenv(f"{role}_MAX_TOKENS") or os.getenv("LLM_MAX_TOKENS") or default_max), 32000)
    reasoning = _reasoning_config(base)
    error, tries = None, max(attempts or int(os.getenv("LLM_ATTEMPTS", "6")), len(models))
    model_idx = 0
    for attempt in range(tries):
        model = models[model_idx % len(models)]
        print(f"[model] {role} -> {model} (attempt {attempt + 1}/{tries}, max_tokens={max_tokens})", file=sys.stderr, flush=True)
        delay = 3 * (attempt + 1)
        finish_reason = None
        try:
            pace()
            payload = {
                "model": model,
                "temperature": 0 if attempt == 0 else 0.3,
                "max_tokens": max_tokens,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            }
            if reasoning is not None:
                payload["reasoning"] = reasoning
            r = httpx.post(f"{base.rstrip('/')}/chat/completions", timeout=timeout,
                           headers={"Authorization": f"Bearer {key}"}, json=payload)
            if r.status_code == 400 and reasoning is not None:
                print(f"[model] {role} {model} returned 400 with reasoning; retrying once without reasoning", file=sys.stderr, flush=True)
                reasoning = None
                payload.pop("reasoning", None)
                r = httpx.post(f"{base.rstrip('/')}/chat/completions", timeout=timeout,
                               headers={"Authorization": f"Bearer {key}"}, json=payload)
            if r.status_code == 429:
                after = r.headers.get("retry-after", "")
                delay = min(float(after) if after.replace(".", "", 1).isdigit() else 15 * 2 ** min(attempt, 3), 90)
            r.raise_for_status()
            body = r.json()
            choice = body["choices"][0]
            finish_reason = choice.get("finish_reason")
            text = (choice.get("message") or {}).get("content")
            if not isinstance(text, str) or not text.strip():  # null/empty content: truncated or refused; retry, next model
                raise ValueError(f"empty reply (finish_reason={finish_reason})")
            value = parse(text) if parse else text
            usage = body.get("usage") or {}
            return value, {"model": model, "tokens": usage.get("total_tokens", 0), "cost_usd": cost(model, usage)}
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            error = _redact_key(e, key)
            if finish_reason == "length":
                _length_demoted.add(model)
                new_max = min(max_tokens * 2, 32000)
                if new_max != max_tokens:
                    print(f"[model] {role} {model} hit finish_reason=length; doubling max_tokens {max_tokens} -> {new_max}", file=sys.stderr, flush=True)
                max_tokens = new_max
            model_idx += 1
            print(f"[model] {role} {model} failed: {type(e).__name__}: {str(error)[:160]}; waiting {delay:.0f}s", file=sys.stderr, flush=True)
            time.sleep(delay)
    raise RuntimeError(f"model call failed ({role}): {error}")

def probe_role(role: str, timeout: float = 30) -> dict:
    """Tiny single-request health check for one role. Never returns or prints API keys."""
    base, key = _base_and_key(role)
    model = model_for(role)
    if not key or not model:
        return {"role": role, "model": model or "unset", "status": "error", "finish_reason": None, "detail": "missing key or model"}
    reasoning = _reasoning_config(base)
    payload = {
        "model": model,
        "temperature": 0,
        "max_tokens": 256,
        "messages": [
            {"role": "system", "content": 'Reply with {"ok": true} only.'},
            {"role": "user", "content": "ping"},
        ],
    }
    if reasoning is not None:
        payload["reasoning"] = reasoning
    try:
        r = httpx.post(f"{base.rstrip('/')}/chat/completions", timeout=timeout,
                       headers={"Authorization": f"Bearer {key}"}, json=payload)
        if r.status_code == 400 and reasoning is not None:
            payload.pop("reasoning", None)
            r = httpx.post(f"{base.rstrip('/')}/chat/completions", timeout=timeout,
                           headers={"Authorization": f"Bearer {key}"}, json=payload)
        r.raise_for_status()
        body = r.json()
        choice = (body.get("choices") or [{}])[0]
        finish_reason = choice.get("finish_reason")
        text = (choice.get("message") or {}).get("content")
        if not isinstance(text, str) or not text.strip():
            return {"role": role, "model": model, "status": "empty", "finish_reason": finish_reason, "detail": "empty content"}
        try:
            _json_any(text)
        except ValueError:
            return {"role": role, "model": model, "status": "error", "finish_reason": finish_reason, "detail": "non-JSON reply"}
        return {"role": role, "model": model, "status": "ok", "finish_reason": finish_reason, "detail": ""}
    except Exception as e:
        return {"role": role, "model": model, "status": "error", "finish_reason": None,
                "detail": _redact_key(f"{type(e).__name__}: {e}", key)[:160]}

def _json(text):
    """Accepts fenced, chatty or trailing-comma JSON, which weak models often produce."""
    body = text[text.index("{"):]
    dec = json.JSONDecoder(strict=False)
    try:
        return dec.raw_decode(body)[0]
    except ValueError:
        return dec.raw_decode(re.sub(r",\s*([}\]])", r"\1", body))[0]

def _json_any(text):
    """First JSON object or array in the reply; a bare array comes back as {"items": [...]}."""
    for m in sorted(re.finditer(r"[\[{]", text), key=lambda m: m.start()):
        body = text[m.start():]
        for candidate in (body, re.sub(r",\s*([}\]])", r"\1", body)):
            try:
                value = json.JSONDecoder(strict=False).raw_decode(candidate)[0]
            except ValueError:
                continue
            if isinstance(value, list) and value:
                return {"items": value}
            if isinstance(value, dict) and value:
                return value
    raise ValueError("no JSON in reply")

def ask(role: str, system: str, user: str, timeout: float = 120, attempts=None):
    return chat(role, system + " Reply with one JSON object only.", user, timeout, _json_any, attempts)

def ask_code(role: str, system: str, user: str, timeout: float = 120):
    """Code comes back as a fenced block, not inside JSON, so quotes and newlines cannot break it."""
    def parse(text):
        m = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
        code = (m.group(1) if m else text).strip()
        if "def handle(" not in code:
            raise ValueError("no handle function in reply")
        return code
    return chat(role, system + " Reply with the full file in one ```python block and nothing else.", user, timeout, parse)
