from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

Language = Literal["en", "fr", "ar"]
LeadSource = Literal["web_form", "facebook_lead_ads", "manual", "demo"]
YesNoUnknown = Literal["yes", "no", "unknown"]
PropertyType = Literal["apartment", "villa", "house", "land", "commercial", "other", "unknown"]
Timeline = Literal["0_3_months", "3_6_months", "6_12_months", "12_plus_months", "unknown"]
Financing = Literal["cash", "pre_approved", "needs_mortgage", "unknown"]
Purpose = Literal["live", "invest", "unknown"]
ScoreBand = Literal["hot", "warm", "cold", "do_not_contact", "invalid", "unreached"]
ViewingStatus = Literal["requested", "confirmed", "cancelled", "no_show"]
LeadStatus = Literal[
    "lead_received", "call_queued", "call_in_progress", "qualified", "unreached",
    "call_failed", "viewing_requested", "completed", "blocked", "opted_out", "needs_review",
]
SuppressionReason = Literal["opt_out_on_call", "opt_out_request", "manual"]

E164 = r"^\+[1-9]\d{7,14}$"
FICTIONAL_DEMO_PHONE = r"^\+1202555010\d$"
COUNTRY = r"^[A-Z]{2}$"
CURRENCY = r"^[A-Z]{3}$"


class _ListingFields(BaseModel):
    source_ref: str | None = Field(default=None, max_length=200)
    listing_price_min: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    listing_price_max: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    currency: str | None = Field(default=None, pattern=CURRENCY)
    message: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _check_range(self):
        low, high = self.listing_price_min, self.listing_price_max
        if low is not None and high is not None and low > high:
            raise ValueError("listing_price_min must not exceed listing_price_max")
        return self


class LeadCreate(_ListingFields):
    agency_id: str = Field(min_length=1, max_length=36)
    full_name: str = Field(min_length=1, max_length=200)
    phone_e164: str = Field(pattern=E164)
    email: str | None = Field(default=None, max_length=254)
    country_code: str = Field(pattern=COUNTRY)
    preferred_language: Language
    source: LeadSource = "manual"
    consent_given: bool
    consent_text_version: str | None = Field(default=None, max_length=50)
    consent_captured_at: datetime | None = None
    consent_source: str | None = Field(default=None, max_length=100)


class DemoLeadCreate(_ListingFields):
    full_name: str = Field(min_length=1, max_length=200)
    phone_e164: str = Field(pattern=FICTIONAL_DEMO_PHONE)
    preferred_language: Language = "en"
    consent_given: bool = True


class LeadRead(BaseModel):
    id: str
    agency_id: str
    full_name: str
    phone_masked: str
    country_code: str
    preferred_language: Language
    source: LeadSource
    source_ref: str | None
    listing_price_min: Decimal | None
    listing_price_max: Decimal | None
    currency: str | None
    consent_given: bool
    consent_text_version: str | None
    consent_captured_at: datetime | None
    opted_out_at: datetime | None
    status: LeadStatus
    received_at: datetime
    created_at: datetime
    updated_at: datetime


class QualificationRead(BaseModel):
    id: str
    lead_id: str
    call_attempt_id: str | None
    reached: YesNoUnknown
    ai_disclosure_delivered: bool
    recording_notice_delivered: bool
    opt_out_requested: bool
    wrong_number: bool
    budget_min: Decimal | None
    budget_max: Decimal | None
    budget_currency: str | None
    budget_confirmed: YesNoUnknown
    areas: list[str]
    property_type: PropertyType
    bedrooms_min: int | None
    timeline: Timeline
    financing: Financing
    purpose: Purpose
    is_decision_maker: YesNoUnknown
    viewing_requested: YesNoUnknown
    call_language: Language | None
    summary: str | None
    score: int | None
    score_band: ScoreBand | None
    score_reasons: list[str]
    scoring_version: str | None
    created_at: datetime


class ViewingRead(BaseModel):
    id: str
    lead_id: str
    status: ViewingStatus
    preferred_slot_text: str | None
    scheduled_at: datetime | None
    source_ref: str | None
    created_at: datetime
    updated_at: datetime
