"""Routes each stage to a model on any OpenAI-compatible endpoint."""
import json, os, re, sys, time
from pathlib import Path
import httpx

# ---------------------------------------------------------------------------
# Model-id validation
# ---------------------------------------------------------------------------

def _is_invalid_model(m: str) -> bool:
    """Return True if the model string is unusable: empty, a template placeholder,
    contains spaces, or is a null sentinel. Never logs the value."""
    if not m or not m.strip():
        return True
    s = m.strip()
    if "<" in s or ">" in s:
        return True
    if " " in s:
        return True
    if s.lower() in ("none", "null", "undefined", ""):
        return True
    return False


def _validated_model(value: str | None, var_name: str) -> str:
    """Return the value if valid, else warn (naming the variable only) and return ''."""
    v = (value or "").strip()
    if not v:
        return ""
    if _is_invalid_model(v):
        print(f"[model] WARNING: {var_name} is not a valid model id (value not shown)",
              file=sys.stderr, flush=True)
        return ""
    return v


# ---------------------------------------------------------------------------
# Per-process mutable state
# ---------------------------------------------------------------------------

_length_demoted: set[str] = set()          # demoted after finish_reason=length
_network_reset_counts: dict[str, int] = {}  # count of network resets per model

def reset_router_state() -> None:
    """Test-only helper: clear all per-process model-demotion state."""
    _length_demoted.clear()
    _network_reset_counts.clear()


_BUILDER_RESET_THRESHOLD = 2  # skip a model for BUILDER after this many network resets


# ---------------------------------------------------------------------------
# Model resolution
# ---------------------------------------------------------------------------

def model_for(role: str) -> str:
    """Return the first valid model id for a role, in priority order."""
    for env_var in (
        f"SIMHOURS_MODEL_{role}_MODEL",
        "SIMHOURS_MODEL_MODEL",
        f"{role}_MODEL",
        "LLM_MODEL",
    ):
        raw = os.getenv(env_var)
        v = _validated_model(raw, env_var)
        if v:
            return v
    return ""


def models_for(role: str) -> list[str]:
    """Ordered model list for a role.

    Priority within fresh (non-demoted) models:
      1. BUILDER_STRONG_MODEL (or LLM_STRONG_MODEL) if valid, not demoted, and another model is demoted.
      2. Primary model for the role.
      3. LLM_FALLBACK_MODELS (comma-separated), in order.

    Demoted (finish_reason=length) models always come last.
    For the BUILDER role, models with >= _BUILDER_RESET_THRESHOLD network resets this
    process are removed from the list (not skipped by name — skipped by reset count).
    """
    primary = model_for(role)

    extra_raw = os.getenv("LLM_FALLBACK_MODELS", "")
    extra = [
        _validated_model(m.strip(), f"LLM_FALLBACK_MODELS[{i}]")
        for i, m in enumerate(extra_raw.split(",")) if m.strip()
    ]
    extra = [m for m in extra if m]

    strong = _validated_model(
        os.getenv(f"{role}_STRONG_MODEL") or os.getenv("LLM_STRONG_MODEL") or "",
        f"{role}_STRONG_MODEL / LLM_STRONG_MODEL",
    )

    seen: set[str] = set()
    out: list[str] = []
    for m in [primary, *extra, strong]:
        if m and m not in seen:
            seen.add(m)
            out.append(m)

    # For BUILDER, exclude models with too many network resets
    if role == "BUILDER":
        out = [m for m in out if _network_reset_counts.get(m, 0) < _BUILDER_RESET_THRESHOLD]

    fresh = [m for m in out if m not in _length_demoted]
    demoted = [m for m in out if m in _length_demoted]

    # Promote valid strong model to front of fresh list when any other model is demoted
    if strong and strong in fresh and any(m != strong for m in demoted):
        fresh = [strong, *[m for m in fresh if m != strong]]

    return [*fresh, *demoted]


# ---------------------------------------------------------------------------
# Global guard
# ---------------------------------------------------------------------------

calls = 0

def guard():
    """Kill switch (create the KILL_FILE) and a model-call budget for this process."""
    global calls
    if os.path.exists(os.getenv("KILL_FILE", "data/KILL")):
        raise RuntimeError("kill switch is on")
    calls += 1
    if calls > int(os.getenv("MAX_MODEL_CALLS", "2000")):
        raise RuntimeError("model call budget used up")


# ---------------------------------------------------------------------------
# Startup model validation
# ---------------------------------------------------------------------------

BUILD_ROLES = ("MOLD", "EXAMINER", "BUILDER", "READER")


def validate_startup_models() -> list[str]:
    """Check all build roles have a valid model configured.  Returns a list of
    warning strings (empty = all good).  Never raises; never makes a network call."""
    warnings = []
    for role in BUILD_ROLES:
        m = model_for(role)
        if not m:
            warnings.append(f"[startup] WARNING: no valid model configured for role {role}; "
                            f"builds will fail when this role is needed")
        elif _is_invalid_model(m):
            warnings.append(f"[startup] WARNING: {role} model id is invalid (placeholder or malformed); "
                            f"builds will fail")
    return warnings


# ---------------------------------------------------------------------------
# Cost lookup
# ---------------------------------------------------------------------------

def cost(model: str, usage: dict) -> float:
    f = Path(__file__).with_name("pricing.json")
    p = json.loads(f.read_text()).get(model, {}) if f.exists() else {}
    return (usage.get("prompt_tokens", 0) * p.get("in", 0)
            + usage.get("completion_tokens", 0) * p.get("out", 0)) / 1e6


# ---------------------------------------------------------------------------
# Pacing
# ---------------------------------------------------------------------------

_last = 0.0

def pace():
    global _last
    wait = float(os.getenv("LLM_MIN_INTERVAL", "0")) - (time.time() - _last)
    if wait > 0:
        time.sleep(wait)
    _last = time.time()


# ---------------------------------------------------------------------------
# Reasoning config
# ---------------------------------------------------------------------------

def _reasoning_config(base: str) -> dict | None:
    if "openrouter.ai" not in (base or "").lower():
        return None
    effort = (os.getenv("LLM_REASONING_EFFORT") or "low").strip().lower()
    if effort in ("", "off", "none", "false", "0"):
        return None
    return {"effort": effort}


# ---------------------------------------------------------------------------
# Base URL / API key resolution
# ---------------------------------------------------------------------------

def _redact_key(text, key: str) -> str:
    s = str(text)
    return s.replace(key, "[REDACTED]") if key else s


def _base_and_key(role: str) -> tuple[str, str | None]:
    base = (os.getenv(f"{role}_BASE_URL")
            or os.getenv(f"SIMHOURS_MODEL_{role}_BASE_URL")
            or os.getenv("SIMHOURS_MODEL_BASE_URL")
            or os.getenv("SIMHOURS_MODEL_OPENAI_BASE_URL")
            or os.getenv("SIMHOURS_GATEWAY_BASE_URL")
            or os.getenv("LLM_BASE_URL")
            or "https://openrouter.ai/api/v1")
    key = (os.getenv(f"{role}_API_KEY")
           or os.getenv(f"SIMHOURS_MODEL_{role}_API_KEY")
           or os.getenv("SIMHOURS_MODEL_API_KEY")
           or os.getenv("SIMHOURS_MODEL_OPENAI_API_KEY")
           or os.getenv("SIMHOURS_GATEWAY_API_KEY")
           or os.getenv("LLM_API_KEY")
           or os.getenv("OPENROUTER_API_KEY"))
    return base, key


# ---------------------------------------------------------------------------
# Gateway (Sim Hours model_gateway field)
# ---------------------------------------------------------------------------

GATEWAY_ROLES = ("MOLD", "EXAMINER", "BUILDER", "READER")


def _first(gateway: dict, *names: str) -> str:
    for n in names:
        v = gateway.get(n)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def apply_gateway(gateway) -> bool:
    if not isinstance(gateway, dict):
        return False
    base = _first(gateway, "base_url", "url", "openai_base_url", "openai_base_url_v1")
    key = _first(gateway, "api_key", "key", "token")
    models = gateway.get("models")
    applied = False
    if base:
        os.environ.setdefault("SIMHOURS_GATEWAY_BASE_URL", base)
        applied = True
    if key:
        os.environ.setdefault("SIMHOURS_GATEWAY_API_KEY", key)
        applied = True
    for role in GATEWAY_ROLES:
        if isinstance(models, dict):
            m = models.get(role) or models.get(role.lower())
            if isinstance(m, str) and m.strip():
                os.environ.setdefault(f"{role}_MODEL", m.strip())
                applied = True
        elif isinstance(models, list) and models:
            os.environ.setdefault(f"{role}_MODEL", str(models[0]))
            applied = True
    default_model = _first(gateway, "model", "default_model")
    if default_model:
        os.environ.setdefault("LLM_MODEL", default_model)
        applied = True
    return applied


# ---------------------------------------------------------------------------
# Core chat function
# ---------------------------------------------------------------------------

def _is_network_reset(exc: Exception) -> bool:
    name = type(exc).__name__
    msg = str(exc)
    return (isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError))
            or "WinError 10054" in msg or "Connection reset" in msg
            or name in ("RemoteProtocolError", "ReadError", "ConnectionResetError"))


def chat(role: str, system: str, user: str, timeout: float = 120, parse=None, attempts=None):
    """One model call with retries.

    - 400 with reasoning: strip reasoning AND temperature, retry the same model once.
    - 400 without reasoning: bad model name or unsupported; move to next model immediately.
    - 429: wait Retry-After (or exponential back-off) and move to next model.
    - finish_reason=length or empty reply: demote the model, double max_tokens, move to next.
    - Network reset: count per model; for BUILDER skip after >= _BUILDER_RESET_THRESHOLD.
      Never fall back to an unconfigured default.
    """
    base, key = _base_and_key(role)
    model_list = models_for(role)
    if not key or not model_list:
        raise RuntimeError("Set LLM_API_KEY and LLM_MODEL in .env")
    if len(model_list) == 1:
        print(f"[model] WARNING: {role} has only one model ({model_list[0]}); no fallback configured",
              file=sys.stderr, flush=True)
    guard()
    default_max = 16384 if role == "BUILDER" else 8192 if role == "MOLD" else 4096
    max_tokens = min(int(os.getenv(f"{role}_MAX_TOKENS") or os.getenv("LLM_MAX_TOKENS") or default_max), 32000)
    reasoning = _reasoning_config(base)
    error = None
    tries = max(attempts or int(os.getenv("LLM_ATTEMPTS", "6")), len(model_list))
    # Use a fixed index into model_list; rebuild the effective list each attempt only to
    # apply BUILDER network-reset exclusions.  Demotion reorders models_for() output, so
    # we keep advancing model_idx through model_list (the original order) and look each
    # model up in models_for() to skip excluded ones.
    model_idx = 0
    for attempt in range(tries):
        # Walk forward in model_list until we find a model that models_for() still accepts.
        effective = models_for(role)
        # Pick the next model from model_list that is in effective, starting at model_idx.
        model = None
        for offset in range(len(model_list)):
            candidate = model_list[(model_idx + offset) % len(model_list)]
            if candidate in effective:
                model = candidate
                break
        if model is None:
            # All models excluded; fall back to the first item in effective if any.
            if not effective:
                break
            model = effective[0]
        print(f"[model] {role} -> {model} (attempt {attempt + 1}/{tries}, max_tokens={max_tokens})",
              file=sys.stderr, flush=True)
        delay = 3 * (attempt + 1)
        finish_reason = None
        try:
            pace()
            payload: dict = {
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

            # 400 with reasoning: strip reasoning + temperature, retry same model once
            if r.status_code == 400 and reasoning is not None:
                print(f"[model] {role} {model} returned 400 with reasoning; "
                      "retrying without reasoning/temperature", file=sys.stderr, flush=True)
                reasoning = None
                payload.pop("reasoning", None)
                payload.pop("temperature", None)
                r = httpx.post(f"{base.rstrip('/')}/chat/completions", timeout=timeout,
                               headers={"Authorization": f"Bearer {key}"}, json=payload)

            # 400 without reasoning: bad model name → move on immediately
            if r.status_code == 400:
                raise ValueError(f"400 Bad Request for model {model!r}; check model name")

            if r.status_code == 429:
                after = r.headers.get("retry-after", "")
                delay = min(float(after) if after.replace(".", "", 1).isdigit()
                            else 15 * 2 ** min(attempt, 3), 90)

            r.raise_for_status()
            body = r.json()
            choice = body["choices"][0]
            finish_reason = choice.get("finish_reason")
            text = (choice.get("message") or {}).get("content")
            if not isinstance(text, str) or not text.strip():
                raise ValueError(f"empty reply (finish_reason={finish_reason})")
            value = parse(text) if parse else text
            usage = body.get("usage") or {}
            return value, {"model": model, "tokens": usage.get("total_tokens", 0),
                           "cost_usd": cost(model, usage)}

        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            error = _redact_key(e, key)
            is_reset = _is_network_reset(e)
            if is_reset:
                _network_reset_counts[model] = _network_reset_counts.get(model, 0) + 1
                count = _network_reset_counts[model]
                print(f"[model] {role} {model} network reset #{count}; "
                      f"{'will skip for BUILDER' if count >= _BUILDER_RESET_THRESHOLD and role == 'BUILDER' else 'retrying'}",
                      file=sys.stderr, flush=True)
            if finish_reason == "length":
                _length_demoted.add(model)
                new_max = min(max_tokens * 2, 32000)
                if new_max != max_tokens:
                    print(f"[model] {role} {model} hit finish_reason=length; "
                          f"doubling max_tokens {max_tokens} -> {new_max}", file=sys.stderr, flush=True)
                max_tokens = new_max
            model_idx += 1
            print(f"[model] {role} {model} failed: {type(e).__name__}: {str(error)[:160]}; "
                  f"waiting {delay:.0f}s", file=sys.stderr, flush=True)
            time.sleep(delay)

    raise RuntimeError(f"model call failed ({role}): {error}")


# ---------------------------------------------------------------------------
# Probe (health check)
# ---------------------------------------------------------------------------

def probe_role(role: str, timeout: float = 30) -> dict:
    base, key = _base_and_key(role)
    model = model_for(role)
    if not key or not model:
        return {"role": role, "model": model or "unset", "status": "error",
                "finish_reason": None, "detail": "missing key or model"}
    reasoning = _reasoning_config(base)
    payload: dict = {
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
            payload.pop("temperature", None)
            r = httpx.post(f"{base.rstrip('/')}/chat/completions", timeout=timeout,
                           headers={"Authorization": f"Bearer {key}"}, json=payload)
        if r.status_code == 400:
            return {"role": role, "model": model, "status": "error", "finish_reason": None,
                    "detail": "400 Bad Request; model name may be invalid"}
        r.raise_for_status()
        body = r.json()
        choice = (body.get("choices") or [{}])[0]
        finish_reason = choice.get("finish_reason")
        text = (choice.get("message") or {}).get("content")
        if not isinstance(text, str) or not text.strip():
            return {"role": role, "model": model, "status": "empty",
                    "finish_reason": finish_reason, "detail": "empty content"}
        try:
            _json_any(text)
        except ValueError:
            return {"role": role, "model": model, "status": "error",
                    "finish_reason": finish_reason, "detail": "non-JSON reply"}
        return {"role": role, "model": model, "status": "ok",
                "finish_reason": finish_reason, "detail": ""}
    except Exception as e:
        return {"role": role, "model": model, "status": "error", "finish_reason": None,
                "detail": _redact_key(f"{type(e).__name__}: {e}", key)[:160]}


# ---------------------------------------------------------------------------
# JSON parsing helpers
# ---------------------------------------------------------------------------

def _json(text: str):
    body = text[text.index("{"):]
    dec = json.JSONDecoder(strict=False)
    try:
        return dec.raw_decode(body)[0]
    except ValueError:
        return dec.raw_decode(re.sub(r",\s*([}\]])", r"\1", body))[0]


def _json_any(text: str):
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


# ---------------------------------------------------------------------------
# Public ask helpers
# ---------------------------------------------------------------------------

def ask(role: str, system: str, user: str, timeout: float = 120, attempts=None):
    return chat(role, system + " Reply with one JSON object only.", user, timeout, _json_any, attempts)


def ask_code(role: str, system: str, user: str, timeout: float = 120):
    def parse(text: str) -> str:
        m = re.search(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
        code = (m.group(1) if m else text).strip()
        if "def handle(" not in code:
            raise ValueError("no handle function in reply")
        return code
    return chat(role, system + " Reply with the full file in one ```python block and nothing else.",
                user, timeout, parse)
