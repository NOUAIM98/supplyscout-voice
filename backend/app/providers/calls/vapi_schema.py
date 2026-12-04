"""The structured output the Vapi assistant must produce, and its JSON schema.

One model drives both sides: the webhook parser validates
``artifact.structuredOutputs[VAPI_STRUCTURED_OUTPUT_ID].result`` with it, and
``docs/vapi/structured_output_schema.json`` is generated from it (a test keeps the two
identical). Regenerate after any change:

    python -m backend.app.providers.calls.vapi_schema

AI-disclosure and recording-notice fields are deliberately absent: they are computed
from the transcript (``disclosure.py``), never taken from model output. Unknown keys are
ignored, so a model that still reports them cannot influence the result.
"""
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_PATH = Path(__file__).resolve().parents[4] / "docs" / "vapi" / "structured_output_schema.json"
STRUCTURED_OUTPUT_NAME = "lead_qualification"

YesNoUnknown = Literal["yes", "no", "unknown"]


class QualificationExtraction(BaseModel):
    """Every field optional; anything not clearly said is omitted or "unknown"."""

    model_config = ConfigDict(strict=True, extra="ignore", title=STRUCTURED_OUTPUT_NAME)

    reached: YesNoUnknown = Field("unknown", description="Did the intended person take the call?")
    opt_out_requested: bool = Field(False, description="Asked not to be called again.")
    wrong_number: bool = Field(False, description="The person says this is the wrong number.")
    budget_min: float | None = Field(None, ge=0)
    budget_max: float | None = Field(None, ge=0)
    budget_currency: str | None = Field(None, pattern=r"^[A-Z]{3}$", description="ISO 4217")
    budget_confirmed: YesNoUnknown = "unknown"
    areas: list[str] = Field(default_factory=list, max_length=10)
    property_type: Literal[
        "apartment", "villa", "house", "land", "commercial", "other", "unknown"
    ] = "unknown"
    bedrooms_min: int | None = Field(None, ge=0, le=50)
    timeline: Literal[
        "0_3_months", "3_6_months", "6_12_months", "12_plus_months", "unknown"
    ] = "unknown"
    financing: Literal["cash", "pre_approved", "needs_mortgage", "unknown"] = "unknown"
    purpose: Literal["live", "invest", "unknown"] = "unknown"
    is_decision_maker: YesNoUnknown = "unknown"
    viewing_requested: YesNoUnknown = "unknown"
    preferred_slot_text: str | None = Field(None, max_length=200)
    call_language: Literal["en", "fr", "ar"] | None = None
    summary: str | None = Field(
        None, max_length=1000,
        description="2-3 sentences for the agent. No phone numbers or email addresses.",
    )


def schema_json() -> str:
    return json.dumps(QualificationExtraction.model_json_schema(), indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    SCHEMA_PATH.parent.mkdir(parents=True, exist_ok=True)
    SCHEMA_PATH.write_text(schema_json(), encoding="utf-8")
    print(f"wrote {SCHEMA_PATH}")
