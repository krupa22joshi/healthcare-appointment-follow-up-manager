"""LLM integration: prompt validation, deterministic fallback, and failure handling.

The suite runs with LLM_PROVIDER=none (see conftest), so the "no key configured"
path is exercised for free. The "model call raises" and "model call succeeds"
paths are exercised by monkeypatching the transport function directly, since
hitting the real Gemini API in tests would be slow, flaky and cost money.
"""
import pytest

from app.services import llm


# --------------------------------------------------------------------------- #
# Fallback triage (used whenever the model is unavailable)
# --------------------------------------------------------------------------- #
def test_fallback_flags_red_flag_symptoms_as_high_urgency():
    result = llm._fallback_pre_visit({"symptoms": "Sudden chest pain and shortness of breath"})
    assert result["urgency_level"] == "High"


def test_fallback_flags_worsening_symptoms_as_medium_urgency():
    result = llm._fallback_pre_visit({"symptoms": "A persistent, worsening headache for 3 days"})
    assert result["urgency_level"] == "Medium"


def test_fallback_flags_routine_symptoms_as_low_urgency():
    result = llm._fallback_pre_visit({"symptoms": "Mild sore throat since this morning"})
    assert result["urgency_level"] == "Low"


def test_fallback_always_returns_exactly_three_questions():
    result = llm._fallback_pre_visit({"symptoms": "Cough"})
    assert len(result["suggested_questions"]) == 3


def test_fallback_post_visit_lists_one_schedule_line_per_prescription():
    payload = {
        "diagnosis": "Viral pharyngitis",
        "clinical_notes": "Throat inflamed, no fever.",
        "prescriptions": [
            {"medicine_name": "Paracetamol", "dosage": "500mg", "times_per_day": 3, "duration_days": 5},
            {"medicine_name": "Lozenges", "dosage": "", "times_per_day": 4, "duration_days": 3},
        ],
        "follow_up_date": None,
    }
    result = llm._fallback_post_visit(payload)
    assert len(result["medication_schedule"]) == 2
    assert "Paracetamol" in result["medication_schedule"][0]


def test_fallback_post_visit_always_has_at_least_one_follow_up_step():
    result = llm._fallback_post_visit({"prescriptions": []})
    assert len(result["follow_up_steps"]) >= 1


# --------------------------------------------------------------------------- #
# Output validation (protects against a model that ignores the schema)
# --------------------------------------------------------------------------- #
def test_validate_pre_visit_rejects_an_invalid_urgency_level():
    with pytest.raises(ValueError):
        llm._validate_pre_visit(
            {"urgency_level": "Critical", "chief_complaint": "x", "suggested_questions": ["a", "b", "c"]}
        )


def test_validate_pre_visit_rejects_fewer_than_three_questions():
    with pytest.raises(ValueError):
        llm._validate_pre_visit(
            {"urgency_level": "Low", "chief_complaint": "x", "suggested_questions": ["a", "b"]}
        )


def test_validate_pre_visit_normalises_urgency_case():
    result = llm._validate_pre_visit(
        {"urgency_level": "high", "chief_complaint": "x", "suggested_questions": ["a", "b", "c"]}
    )
    assert result["urgency_level"] == "High"


def test_validate_post_visit_rejects_a_too_short_summary():
    with pytest.raises(ValueError):
        llm._validate_post_visit({"patient_summary": "too short"})


def test_validate_post_visit_supplies_a_default_follow_up_step_if_none_given():
    result = llm._validate_post_visit({"patient_summary": "A sufficiently long patient summary sentence."})
    assert len(result["follow_up_steps"]) == 1


# --------------------------------------------------------------------------- #
# End-to-end behaviour of the public functions, including failure handling
# --------------------------------------------------------------------------- #
def test_pre_visit_summary_falls_back_when_no_api_key_is_configured():
    """LLM_PROVIDER=none in the test environment - this must never raise."""
    result = llm.generate_pre_visit_summary({"symptoms": "Mild headache since yesterday"})
    assert result.generated_by == "fallback"
    assert result.degraded is True
    assert result.data["urgency_level"] in {"Low", "Medium", "High"}
    assert result.error  # the reason is recorded, not swallowed


def test_post_visit_summary_falls_back_when_no_api_key_is_configured():
    result = llm.generate_post_visit_summary({"clinical_notes": "Patient recovering well.", "prescriptions": []})
    assert result.generated_by == "fallback"
    assert result.data["patient_summary"]


def test_generate_retries_before_giving_up(monkeypatch):
    monkeypatch.setattr(llm.settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(llm.settings, "LLM_API_KEY", "fake-key-for-test")
    monkeypatch.setattr(llm.settings, "LLM_MAX_ATTEMPTS", 3)

    attempts = []

    def always_fails(prompt):
        attempts.append(1)
        raise TimeoutError("simulated network timeout")

    monkeypatch.setattr(llm, "_call_gemini", always_fails)

    result = llm.generate_pre_visit_summary({"symptoms": "Test symptoms"})

    assert len(attempts) == 3            # exhausted the full retry budget
    assert result.generated_by == "fallback"  # and the caller still got a usable result
    assert "simulated network timeout" in result.error


def test_generate_uses_the_model_result_when_the_call_succeeds(monkeypatch):
    monkeypatch.setattr(llm.settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(llm.settings, "LLM_API_KEY", "fake-key-for-test")

    def fake_call(prompt):
        return {
            "urgency_level": "Medium",
            "chief_complaint": "Recurring headaches",
            "suggested_questions": ["When did it start?", "Any triggers?", "Any vision changes?"],
        }

    monkeypatch.setattr(llm, "_call_gemini", fake_call)

    result = llm.generate_pre_visit_summary({"symptoms": "Headaches for a week"})

    assert result.generated_by == "model"
    assert result.degraded is False
    assert result.data["urgency_level"] == "Medium"


def test_generate_falls_back_when_the_model_returns_malformed_json(monkeypatch):
    """A model that ignores 'Return ONLY valid JSON' must not crash the booking flow."""
    monkeypatch.setattr(llm.settings, "LLM_PROVIDER", "gemini")
    monkeypatch.setattr(llm.settings, "LLM_API_KEY", "fake-key-for-test")
    monkeypatch.setattr(llm.settings, "LLM_MAX_ATTEMPTS", 1)
    monkeypatch.setattr(llm, "_call_gemini", lambda prompt: (_ for _ in ()).throw(ValueError("bad json")))

    result = llm.generate_post_visit_summary({"clinical_notes": "Notes", "prescriptions": []})
    assert result.generated_by == "fallback"


def test_extract_json_recovers_a_fenced_code_block():
    text = 'Sure, here you go:\n```json\n{"a": 1}\n```\nHope that helps.'
    assert llm._extract_json(text) == {"a": 1}


def test_extract_json_recovers_json_wrapped_in_prose():
    text = 'Here is the result: {"a": 1} - let me know if you need more.'
    assert llm._extract_json(text) == {"a": 1}
