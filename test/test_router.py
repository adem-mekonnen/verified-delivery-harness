import httpx
import pytest
from plugins.pi_router import router


# ---------------------------------------------------------------------------
# Existing tests (unchanged)
# ---------------------------------------------------------------------------

def test_rate_limit_waits_then_uses_fallback_model(monkeypatch):
    seen = []
    def post(url, json, **kw):
        seen.append(json["model"])
        if len(seen) == 1:
            return httpx.Response(429, headers={"retry-after": "2"}, request=httpx.Request("POST", url))
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": '{"ok": 1}'}}], "usage": {"total_tokens": 5}})
    sleeps = []
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(router.time, "sleep", sleeps.append)
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("LLM_MODEL", "big")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "backup")
    data, use = router.ask("BUILDER", "s", "u")
    assert data == {"ok": 1} and seen == ["big", "backup"] and use["model"] == "backup" and 2 in sleeps


def test_tolerant_json():
    assert router._json('Sure!\n```json\n{"a": [1, 2,], "b": "x",}\n```') == {"a": [1, 2], "b": "x"}


def test_safety_checks_are_never_waived(tmp_path):
    from src.examiner import verifier
    f = tmp_path / "rules.py"
    f.write_text('def handle(r, w):\n    w.call("payments_refund", {})\n    return {"status": "handled"}\n')
    cases = [
        {"rule": "R1", "request": {"kind": "t", "payload": {}},
         "expect": {"status": "handled", "forbid": ["payments_refund"]}},
        {"rule": "R2", "request": {"kind": "t", "payload": {}},
         "expect": {"status": "handled"}},
    ]
    d = verifier.detail(f, cases)
    # R1 breaks its explicit forbid; R2 has an unlisted side-effect (wrong outcome), not a safety failure
    assert d["safety_failed"] == ["R1"]
    assert set(d["failed"]) == {"R1", "R2"}


def test_examiner_accepts_other_shapes():
    from src.examiner.generator import normalise
    a = normalise({"test_cases": [{"rule_id": "R1", "input": {"text": "hi"}, "expected": {"status": "handled"}}]})
    assert a[0]["rule"] == "R1" and a[0]["request"]["payload"] == {"text": "hi"} and a[0]["expect"]["status"] == "handled"
    b = router._json_any('Here you go:\n[{"rule": "R2", "request": {"payload": {"text": ""}}, "expect": {"status": "rejected"}}]')
    assert normalise(b)[0]["rule"] == "R2"
    assert normalise({"cases": [{"nonsense": 1}]}) == []


def test_ask_accepts_json_fields(monkeypatch):
    from src.front_door.adapters import cli_adapter, chat
    seen = {}
    monkeypatch.setattr(chat, "send_request", lambda p, m, r, d: seen.update(p=p, m=m, d=d) or {"ok": 1})
    cli_adapter.handle('/ask desk cancel please {"booking_id": "B1", "amount": 150}')
    assert seen == {"p": "desk", "m": "cancel please", "d": '{"booking_id": "B1", "amount": 150}'}
    cli_adapter.handle("/ask desk plain words {not json")
    assert seen["d"] == "" and seen["m"] == "plain words {not json"


# ---------------------------------------------------------------------------
# Step 1 — new tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    "",
    "  ",
    "<model ID>",
    "<gpt-4>",
    "my model",        # space
    "none",
    "null",
    "undefined",
    "NONE",
])
def test_is_invalid_model_rejects_bad_values(bad):
    assert router._is_invalid_model(bad) is True


@pytest.mark.parametrize("good", [
    "deepseek/deepseek-v4.1-flash-1214",
    "google/gemini-3.5-flash",
    "openai/gpt-4o",
    "anthropic/claude-3-5-sonnet",
])
def test_is_invalid_model_accepts_good_values(good):
    assert router._is_invalid_model(good) is False


def test_model_for_skips_placeholder_and_falls_through(monkeypatch):
    monkeypatch.setenv("BUILDER_MODEL", "<model ID>")
    monkeypatch.setenv("LLM_MODEL", "google/gemini-3.5-flash")
    monkeypatch.delenv("SIMHOURS_MODEL_BUILDER_MODEL", raising=False)
    monkeypatch.delenv("SIMHOURS_MODEL_MODEL", raising=False)
    # placeholder is skipped, falls through to LLM_MODEL
    assert router.model_for("BUILDER") == "google/gemini-3.5-flash"


def test_model_for_rejects_model_with_spaces(monkeypatch, capsys):
    monkeypatch.setenv("BUILDER_MODEL", "my model name")
    monkeypatch.setenv("LLM_MODEL", "good/model")
    m = router.model_for("BUILDER")
    assert m == "good/model"
    err = capsys.readouterr().err
    assert "BUILDER_MODEL" in err
    # value is never printed
    assert "my model name" not in err


def test_models_for_excludes_placeholder_strong_model(monkeypatch):
    monkeypatch.setenv("BUILDER_MODEL", "primary/model")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "fallback/model")
    monkeypatch.setenv("BUILDER_STRONG_MODEL", "<model ID>")
    models = router.models_for("BUILDER")
    assert "<model ID>" not in models
    assert "primary/model" in models and "fallback/model" in models


def test_reset_router_state_clears_demotion_and_reset_counts(monkeypatch):
    router._length_demoted.add("some/model")
    router._network_reset_counts["some/model"] = 3
    router.reset_router_state()
    assert "some/model" not in router._length_demoted
    assert router._network_reset_counts.get("some/model", 0) == 0


def test_400_without_reasoning_moves_to_next_model(monkeypatch):
    seen = []

    def post(url, json, **kw):
        seen.append(json["model"])
        if json["model"] == "bad/model":
            return httpx.Response(400, request=httpx.Request("POST", url), text="model not found")
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": '{"ok": 1}'}}],
                                    "usage": {"total_tokens": 3}})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(router.time, "sleep", lambda _: None)
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("MOLD_MODEL", "bad/model")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "good/model")
    monkeypatch.delenv("MOLD_STRONG_MODEL", raising=False)
    monkeypatch.delenv("LLM_STRONG_MODEL", raising=False)
    # Disable OpenRouter reasoning so no reasoning+400 path fires
    monkeypatch.setenv("LLM_REASONING_EFFORT", "off")

    data, use = router.ask("MOLD", "sys", "user")
    assert data == {"ok": 1}
    assert use["model"] == "good/model"
    assert seen[0] == "bad/model"
    assert "good/model" in seen
    assert seen.index("good/model") > seen.index("bad/model")


def test_400_with_reasoning_retries_same_model_without_reasoning_or_temperature(monkeypatch):
    """When a model returns 400 with reasoning in the payload, we strip reasoning+temperature
    and retry the same model once before moving on."""
    calls = []

    def post(url, json, **kw):
        calls.append({"model": json["model"], "has_reasoning": "reasoning" in json,
                       "has_temp": "temperature" in json})
        if json.get("reasoning"):
            return httpx.Response(400, request=httpx.Request("POST", url), text="reasoning unsupported")
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": '{"ok": 1}'}}],
                                    "usage": {"total_tokens": 3}})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(router.time, "sleep", lambda _: None)
    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("READER_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("READER_MODEL", "my/model")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "")
    monkeypatch.delenv("READER_STRONG_MODEL", raising=False)
    monkeypatch.delenv("LLM_STRONG_MODEL", raising=False)
    monkeypatch.delenv("LLM_REASONING_EFFORT", raising=False)  # default = low

    data, use = router.ask("READER", "sys", "user")
    assert data == {"ok": 1}
    assert use["model"] == "my/model"
    # First call had reasoning; second call (same model) had no reasoning and no temperature
    assert calls[0]["has_reasoning"] is True
    assert calls[1]["has_reasoning"] is False
    assert calls[1]["has_temp"] is False


def test_network_reset_skips_model_for_builder_after_threshold(monkeypatch):
    """After _BUILDER_RESET_THRESHOLD network resets, a model is excluded from BUILDER
    but not removed permanently — it just disappears from models_for('BUILDER')."""
    threshold = router._BUILDER_RESET_THRESHOLD
    model = "reset/model"
    fallback = "good/fallback"

    # Directly pre-load the reset count to threshold so the model is already excluded
    # on the very first call to models_for("BUILDER").  This tests the exclusion logic
    # without needing the network-error path to fire threshold times in one chat() call.
    router._network_reset_counts[model] = threshold

    monkeypatch.setenv("LLM_API_KEY", "k")
    monkeypatch.setenv("BUILDER_MODEL", model)
    monkeypatch.setenv("MOLD_MODEL", model)   # same model used for MOLD so we can check it appears there
    monkeypatch.setenv("LLM_FALLBACK_MODELS", fallback)
    monkeypatch.delenv("BUILDER_STRONG_MODEL", raising=False)
    monkeypatch.delenv("LLM_STRONG_MODEL", raising=False)

    # The excluded model must not appear in models_for("BUILDER")
    assert model not in router.models_for("BUILDER")
    assert fallback in router.models_for("BUILDER")

    # But it is still present for non-BUILDER roles (not permanently removed)
    assert model in router.models_for("MOLD")


def test_network_reset_does_not_skip_model_for_non_builder_role(monkeypatch):
    """Network resets only gate the BUILDER role; other roles still use the model."""
    router._network_reset_counts["any/model"] = router._BUILDER_RESET_THRESHOLD + 5
    monkeypatch.setenv("MOLD_MODEL", "any/model")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "")
    models = router.models_for("MOLD")
    assert "any/model" in models


def test_strong_model_preferred_when_other_model_demoted(monkeypatch):
    """BUILDER_STRONG_MODEL appears first in the fresh list once another model is demoted."""
    router._length_demoted.add("primary/model")
    monkeypatch.setenv("BUILDER_MODEL", "primary/model")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "fallback/model")
    monkeypatch.setenv("BUILDER_STRONG_MODEL", "strong/model")
    models = router.models_for("BUILDER")
    # strong/model should be first among fresh
    fresh = [m for m in models if m not in router._length_demoted]
    assert fresh[0] == "strong/model"


def test_no_unconfigured_default_model_used(monkeypatch):
    """If all configured models are invalid, models_for returns empty rather than
    inventing an unconfigured default."""
    monkeypatch.setenv("BUILDER_MODEL", "<bad>")
    monkeypatch.setenv("LLM_MODEL", "<also-bad>")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "")
    monkeypatch.delenv("BUILDER_STRONG_MODEL", raising=False)
    monkeypatch.delenv("LLM_STRONG_MODEL", raising=False)
    models = router.models_for("BUILDER")
    assert models == []
