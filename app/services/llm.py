"""Language-model integration for the pre-visit and post-visit summaries.

Reliability design
------------------
Clinical workflow must never depend on a third-party API being up. Every call
here is wrapped so that:

1. the request has a hard timeout and a small retry budget;
2. the response must parse into the exact shape we asked for, or it is rejected;
3. any failure falls through to a deterministic, rule-based generator.

The caller therefore always receives a valid result object, and the record
stores *which* path produced it (`generated_by`) plus the error text, so a
degraded summary is visible rather than silent.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

# --------------------------------------------------------------------------- #
# Prompts  (kept as module constants so they are versionable and documented)
# --------------------------------------------------------------------------- #
PRE_VISIT_PROMPT = """You are a clinical intake assistant preparing a briefing for a doctor.

Analyse these symptoms and return: urgency level (Low / Medium / High), chief complaint, and three suggested questions for the doctor.

Patient-reported information:
- Symptoms: {symptoms}
- Duration: {duration}
- Severity as described by patient: {severity}
- Existing conditions: {existing_conditions}
- Current medications: {current_medications}
- Known allergies: {allergies}

Rules:
- "High" means the description contains red-flag features that warrant being seen urgently.
- "Medium" means the problem is persistent, worsening, or affects daily function.
- "Low" means a routine or mild complaint.
- The chief complaint must be one sentence in clinical language, under 25 words.
- The three questions must be ones the DOCTOR should ask the patient at the visit.
- Do not diagnose, do not prescribe, do not invent information that was not provided.

Return ONLY valid JSON in exactly this shape:
{{"urgency_level": "Low|Medium|High", "chief_complaint": "string", "suggested_questions": ["string", "string", "string"]}}"""

POST_VISIT_PROMPT = """You are helping a clinic explain a consultation to the patient.

Convert these clinical notes into a patient-friendly summary with medication schedule and follow-up steps.

Clinical notes: {clinical_notes}
Diagnosis recorded by the doctor: {diagnosis}
Prescribed medicines: {prescriptions}
Follow-up date: {follow_up_date}

Rules:
- Write at roughly a 12-year-old reading level, warm and plain, second person ("you").
- Do not add any medicine, dose or instruction that is not in the list above.
- Do not contradict or reinterpret the diagnosis.
- The summary must be 3 to 5 sentences.
- Each medication schedule line must name the medicine, the dose, when to take it and for how long.
- Follow-up steps must be concrete actions the patient can take.

Return ONLY valid JSON in exactly this shape:
{{"patient_summary": "string", "medication_schedule": ["string"], "follow_up_steps": ["string"]}}"""


# --------------------------------------------------------------------------- #
# Result container
# --------------------------------------------------------------------------- #
@dataclass
class LLMResult:
    data: dict[str, Any]
    generated_by: str            # "model" or "fallback"
    model_name: str = ""
    error: str = ""

    @property
    def degraded(self) -> bool:
        return self.generated_by == "fallback"


# --------------------------------------------------------------------------- #
# Transport
# --------------------------------------------------------------------------- #
def _extract_json(text: str) -> dict[str, Any]:
    """Models sometimes wrap JSON in prose or code fences. Recover it or fail."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    else:
        first, last = text.find("{"), text.rfind("}")
        if first != -1 and last > first:
            text = text[first : last + 1]
    return json.loads(text)


def _call_gemini(prompt: str) -> dict[str, Any]:
    url = GEMINI_URL.format(model=settings.LLM_MODEL)
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "maxOutputTokens": 800,
        },
    }
    with httpx.Client(timeout=settings.LLM_TIMEOUT_SECONDS) as client:
        response = client.post(
            url,
            params={"key": settings.LLM_API_KEY},
            json=payload,
            headers={"Content-Type": "application/json"},
        )
        response.raise_for_status()
        body = response.json()
    text = body["candidates"][0]["content"]["parts"][0]["text"]
    return _extract_json(text)


def _generate(prompt: str, validator) -> Optional[dict[str, Any]]:
    """Run the model with a retry budget. Returns None if it cannot be trusted."""
    if not settings.llm_enabled:
        raise RuntimeError("Language model is not configured (LLM_API_KEY is empty)")

    last_error: Exception | None = None
    for attempt in range(1, settings.LLM_MAX_ATTEMPTS + 1):
        try:
            raw = _call_gemini(prompt)
            return validator(raw)
        except Exception as exc:  # network, HTTP, JSON, or shape error
            last_error = exc
            logger.warning("LLM attempt %s/%s failed: %s", attempt, settings.LLM_MAX_ATTEMPTS, exc)
    raise RuntimeError(str(last_error))


# --------------------------------------------------------------------------- #
# Validators: the model's output is untrusted until it matches our contract
# --------------------------------------------------------------------------- #
VALID_URGENCY = {"low": "Low", "medium": "Medium", "high": "High"}


def _validate_pre_visit(raw: dict[str, Any]) -> dict[str, Any]:
    urgency = VALID_URGENCY.get(str(raw.get("urgency_level", "")).strip().lower())
    complaint = str(raw.get("chief_complaint", "")).strip()
    questions = [str(q).strip() for q in raw.get("suggested_questions", []) if str(q).strip()]
    if not urgency:
        raise ValueError(f"urgency_level not one of Low/Medium/High: {raw.get('urgency_level')!r}")
    if not complaint:
        raise ValueError("chief_complaint missing")
    if len(questions) < 3:
        raise ValueError(f"expected 3 suggested questions, got {len(questions)}")
    return {
        "urgency_level": urgency,
        "chief_complaint": complaint[:500],
        "suggested_questions": questions[:3],
    }


def _validate_post_visit(raw: dict[str, Any]) -> dict[str, Any]:
    summary = str(raw.get("patient_summary", "")).strip()
    meds = [str(m).strip() for m in raw.get("medication_schedule", []) if str(m).strip()]
    steps = [str(s).strip() for s in raw.get("follow_up_steps", []) if str(s).strip()]
    if len(summary) < 20:
        raise ValueError("patient_summary too short to be useful")
    return {
        "patient_summary": summary,
        "medication_schedule": meds,
        "follow_up_steps": steps or ["Contact the clinic if your symptoms get worse."],
    }


# --------------------------------------------------------------------------- #
# Deterministic fallbacks
# --------------------------------------------------------------------------- #
RED_FLAGS = (
    "chest pain", "chest tightness", "shortness of breath", "breathless", "cannot breathe",
    "difficulty breathing", "unconscious", "fainted", "seizure", "fit", "stroke",
    "slurred speech", "one side", "severe bleeding", "blood in stool", "coughing blood",
    "vomiting blood", "suicid", "self harm", "crushing", "numbness in arm", "blue lips",
)
AMBER_FLAGS = (
    "high fever", "fever for", "persistent", "worsening", "getting worse", "vomiting",
    "dehydrated", "severe", "unable to sleep", "unable to eat", "weight loss",
    "swelling", "rash spreading", "dizzy", "infection", "pain for",
)


def _fallback_pre_visit(payload: dict[str, str]) -> dict[str, Any]:
    haystack = " ".join(
        str(payload.get(k, "")) for k in ("symptoms", "duration", "severity", "existing_conditions")
    ).lower()

    if any(flag in haystack for flag in RED_FLAGS) or "severe" == str(payload.get("severity", "")).lower():
        urgency = "High"
    elif any(flag in haystack for flag in AMBER_FLAGS):
        urgency = "Medium"
    else:
        urgency = "Low"

    symptoms = (payload.get("symptoms") or "").strip()
    first_sentence = re.split(r"[.\n]", symptoms)[0].strip() or "Symptoms reported by patient"
    duration = (payload.get("duration") or "").strip()
    complaint = f"{first_sentence[:200]}" + (f" (reported duration: {duration})" if duration else "")

    return {
        "urgency_level": urgency,
        "chief_complaint": complaint,
        "suggested_questions": [
            "When did the symptoms start and how have they changed since?",
            "Is anything making the symptoms better or worse?",
            "Are there any other symptoms, medications or conditions not mentioned in the form?",
        ],
    }


def _fallback_post_visit(payload: dict[str, Any]) -> dict[str, Any]:
    diagnosis = (payload.get("diagnosis") or "").strip()
    notes = (payload.get("clinical_notes") or "").strip()
    prescriptions: list[dict[str, Any]] = payload.get("prescriptions") or []
    follow_up_date = payload.get("follow_up_date")

    parts = []
    if diagnosis:
        parts.append(f"At your visit the doctor recorded a diagnosis of {diagnosis}.")
    parts.append("Here is a plain summary of what the doctor noted: " + (notes[:400] or "no additional notes."))
    if prescriptions:
        parts.append(f"You have been prescribed {len(prescriptions)} medicine(s); the schedule is listed below.")
    parts.append("Please follow the plan below and contact the clinic if anything gets worse.")

    schedule = [
        f"{p['medicine_name']} {p.get('dosage', '')}".strip()
        + f" - {p.get('times_per_day', 1)} time(s) a day for {p.get('duration_days', 5)} day(s)"
        + (f", {p['instructions']}" if p.get("instructions") else "")
        for p in prescriptions
    ]

    steps = ["Complete the full course of any medicine you were given."]
    if follow_up_date:
        steps.append(f"Attend your follow-up appointment on {follow_up_date}.")
    steps.append("Contact the clinic straight away if your symptoms get worse or new symptoms appear.")

    return {
        "patient_summary": " ".join(parts),
        "medication_schedule": schedule,
        "follow_up_steps": steps,
    }


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #
def generate_pre_visit_summary(payload: dict[str, str]) -> LLMResult:
    prompt = PRE_VISIT_PROMPT.format(
        symptoms=payload.get("symptoms", ""),
        duration=payload.get("duration") or "not stated",
        severity=payload.get("severity") or "not stated",
        existing_conditions=payload.get("existing_conditions") or "none reported",
        current_medications=payload.get("current_medications") or "none reported",
        allergies=payload.get("allergies") or "none reported",
    )
    try:
        data = _generate(prompt, _validate_pre_visit)
        return LLMResult(data=data, generated_by="model", model_name=settings.LLM_MODEL)
    except Exception as exc:
        logger.error("Pre-visit summary fell back to rule-based generation: %s", exc)
        return LLMResult(data=_fallback_pre_visit(payload), generated_by="fallback", error=str(exc)[:500])


def generate_post_visit_summary(payload: dict[str, Any]) -> LLMResult:
    prescriptions = payload.get("prescriptions") or []
    pretty = "; ".join(
        f"{p['medicine_name']} {p.get('dosage','')} - {p.get('times_per_day',1)}x/day for "
        f"{p.get('duration_days',5)} days {p.get('instructions','')}".strip()
        for p in prescriptions
    ) or "none"

    prompt = POST_VISIT_PROMPT.format(
        clinical_notes=payload.get("clinical_notes", ""),
        diagnosis=payload.get("diagnosis") or "not recorded",
        prescriptions=pretty,
        follow_up_date=payload.get("follow_up_date") or "not scheduled",
    )
    try:
        data = _generate(prompt, _validate_post_visit)
        return LLMResult(data=data, generated_by="model", model_name=settings.LLM_MODEL)
    except Exception as exc:
        logger.error("Post-visit summary fell back to rule-based generation: %s", exc)
        return LLMResult(data=_fallback_post_visit(payload), generated_by="fallback", error=str(exc)[:500])
