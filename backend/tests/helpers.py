"""Shared fixtures-as-functions. Only fictional +1202555010X numbers appear here."""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.app.db.models import Agency, Lead

HOT, WARM, COLD, NO_ANSWER, OPT_OUT, WRONG, NO_DISCLOSURE = (
    f"+1202555010{n}" for n in range(1, 8)
)
FAILED = "+12025550109"
AGENCY_ID = "agency-test-0001"

DEMO_LEAD = {
    "full_name": "Fictional Buyer",
    "phone_e164": HOT,
    "preferred_language": "en",
    "source_ref": "DEMO-LISTING-001",
    "listing_price_min": "420000",
    "listing_price_max": "480000",
    "currency": "USD",
    "consent_given": True,
}


def create_demo_lead(client: TestClient, phone: str = HOT, **overrides) -> str:
    response = client.post("/api/v1/demo/leads", json={**DEMO_LEAD, "phone_e164": phone, **overrides})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def start(client: TestClient, lead_id: str) -> dict:
    response = client.post(f"/api/v1/leads/{lead_id}/start-qualification")
    assert response.status_code == 200, response.text
    return response.json()


def add_agency(session, agency_id: str = AGENCY_ID, country: str = "US") -> Agency:
    agency = session.get(Agency, agency_id)
    if agency is None:
        agency = Agency(id=agency_id, name="Fictional Agency", default_language="en",
                        country_code=country)
        session.add(agency)
        session.flush()
    return agency


def make_lead(session, phone: str = HOT, **overrides) -> Lead:
    agency = add_agency(session, overrides.pop("agency_id", AGENCY_ID))
    values = dict(
        id=str(uuid4()), agency_id=agency.id, full_name="Fictional Buyer", phone_e164=phone,
        country_code="US", preferred_language="en", source="manual",
        source_ref="DEMO-LISTING-001", listing_price_min=Decimal("420000"),
        listing_price_max=Decimal("480000"), currency="USD", consent_given=True,
        consent_text_version="test-consent-v1",
        consent_captured_at=datetime(2026, 11, 1, tzinfo=timezone.utc),
        consent_source="test_form", status="lead_received", knowledge_chunk_ids=[],
    )
    values.update(overrides)
    lead = Lead(**values)
    session.add(lead)
    session.flush()
    return lead
