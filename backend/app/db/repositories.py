"""Repositories take agency_id where it applies so auth can be layered on later."""
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Agency, AuditEvent, CallArtifact, CallAttempt, Lead, QualificationResult
from .models import SuppressionEntry, Viewing


class AlreadyRecorded(RuntimeError):
    """A decision already written once cannot be overwritten."""


class AgencyRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, agency_id: str) -> Agency | None:
        return self.session.get(Agency, agency_id)

    def add(self, agency: Agency) -> Agency:
        self.session.add(agency)
        return agency


class LeadRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, lead: Lead) -> Lead:
        self.session.add(lead)
        return lead

    def get(self, lead_id: str, agency_id: str | None = None) -> Lead | None:
        lead = self.session.get(Lead, lead_id)
        if lead is None or (agency_id is not None and lead.agency_id != agency_id):
            return None
        return lead


class SuppressionRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def suppress(self, agency_id: str, phone_e164: str, reason: str) -> SuppressionEntry:
        existing = self.session.scalar(select(SuppressionEntry).where(
            SuppressionEntry.agency_id == agency_id,
            SuppressionEntry.phone_e164 == phone_e164,
        ))
        if existing:
            return existing
        entry = SuppressionEntry(
            id=str(uuid4()), agency_id=agency_id, phone_e164=phone_e164, reason=reason
        )
        self.session.add(entry)
        return entry

    def list_for_agency(self, agency_id: str) -> list[SuppressionEntry]:
        return list(self.session.scalars(
            select(SuppressionEntry).where(SuppressionEntry.agency_id == agency_id)
        ))


class QualificationRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def for_lead(self, lead_id: str) -> QualificationResult | None:
        return self.session.scalar(
            select(QualificationResult).where(QualificationResult.lead_id == lead_id)
        )

    def add(self, result: QualificationResult) -> QualificationResult:
        if self.for_lead(result.lead_id) is not None:
            raise AlreadyRecorded("Qualification result already recorded for this lead")
        self.session.add(result)
        return result


class ViewingRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def for_lead(self, lead_id: str) -> Viewing | None:
        return self.session.scalar(select(Viewing).where(Viewing.lead_id == lead_id))

    def add(self, viewing: Viewing) -> Viewing:
        if self.for_lead(viewing.lead_id) is not None:
            raise AlreadyRecorded("Viewing already recorded for this lead")
        self.session.add(viewing)
        return viewing


class AuditRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def record(self, lead_id: str, event_type: str, payload: dict | None = None) -> AuditEvent:
        # Autoflush makes earlier pending events of this session visible to the max().
        current = self.session.scalar(
            select(func.max(AuditEvent.sequence)).where(AuditEvent.lead_id == lead_id)
        )
        event = AuditEvent(
            id=str(uuid4()), lead_id=lead_id, sequence=(current or 0) + 1,
            event_type=event_type, safe_payload=payload or {},
        )
        self.session.add(event)
        return event

    def list_for_lead(self, lead_id: str) -> list[AuditEvent]:
        return list(self.session.scalars(
            select(AuditEvent).where(AuditEvent.lead_id == lead_id)
            .order_by(AuditEvent.sequence)
        ))

    def exists(self, lead_id: str, event_type: str) -> bool:
        self.session.flush()
        return self.session.scalar(
            select(AuditEvent.id).where(
                AuditEvent.lead_id == lead_id, AuditEvent.event_type == event_type,
            ).limit(1)
        ) is not None


class CallAttemptRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, attempt: CallAttempt) -> CallAttempt:
        self.session.add(attempt)
        return attempt

    def list_for_lead(self, lead_id: str) -> list[CallAttempt]:
        return list(self.session.scalars(
            select(CallAttempt).where(CallAttempt.lead_id == lead_id)
            .order_by(CallAttempt.created_at, CallAttempt.id)
        ))

    def for_operation(self, logical_key: str) -> CallAttempt | None:
        return self.session.scalar(
            select(CallAttempt).where(
                CallAttempt.logical_idempotency_key == logical_key,
                CallAttempt.attempt_number == 1,
            )
        )

    def for_provider_call(self, provider_call_id: str) -> CallAttempt | None:
        return self.session.scalar(
            select(CallAttempt).where(CallAttempt.provider_call_id == provider_call_id).limit(1)
        )


class CallArtifactRepository:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, artifact: CallArtifact) -> CallArtifact:
        if self.for_attempt(artifact.call_attempt_id) is not None:
            raise AlreadyRecorded("Call artifact already recorded for this attempt")
        self.session.add(artifact)
        return artifact

    def for_attempt(self, call_attempt_id: str) -> CallArtifact | None:
        return self.session.scalar(
            select(CallArtifact).where(CallArtifact.call_attempt_id == call_attempt_id)
        )

    def for_lead(self, lead_id: str) -> CallArtifact | None:
        return self.session.scalar(
            select(CallArtifact).join(CallAttempt, CallAttempt.id == CallArtifact.call_attempt_id)
            .where(CallAttempt.lead_id == lead_id).order_by(CallArtifact.created_at.desc()).limit(1)
        )
