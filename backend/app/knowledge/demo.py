"""Fictional agency demo corpus. Curated context only — the lead owns all facts."""
from sqlalchemy import select

from ..db.models import KnowledgeChunk
from .embeddings import EmbeddingProvider
from .repository import KnowledgeRepository

DEMO_LISTING = "DEMO-LISTING-001"
DEMO_LISTING_2 = "DEMO-LISTING-002"

# (source_type, source_ref, title, content, listing_ref)
DEMO_KNOWLEDGE = [
    ("property_listing", "demo:listing:001:v1", "Fictional harbour apartment",
     "DEMO-LISTING-001 is a fictional 2-bedroom harbour apartment listed between 420000 "
     "and 480000 USD in the fictional Demo Harbour area. Not a real property.",
     DEMO_LISTING),
    ("property_listing", "demo:listing:002:v1", "Fictional old town villa",
     "DEMO-LISTING-002 is a fictional 4-bedroom villa listed between 900000 and 1100000 "
     "USD in the fictional Demo Old Town area. Not a real property.",
     DEMO_LISTING_2),
    ("area_note", "demo:area:harbour:v1", "Demo Harbour area note",
     "Demo Harbour is a fictional waterfront area used only for demos. Do not describe "
     "schools, safety or prices as facts; offer to have an agent follow up.", None),
    ("agency_policy", "demo:agency:policy:v1", "Agency commitment policy",
     "The assistant never states prices beyond the listing range, never offers discounts, "
     "and never confirms a viewing time. It records a preferred slot for an agent to "
     "confirm.", None),
    ("call_policy", "demo:call:policy:v1", "AI disclosure and opt-out policy",
     "Open every call by stating that the caller is an AI assistant for the agency and "
     "that the call may be recorded. If the person asks for no further calls, confirm "
     "the opt-out and end the call. Unknown answers stay unknown.", None),
]


def seed_demo(repository: KnowledgeRepository, embeddings: EmbeddingProvider) -> int:
    """Explicit, idempotent seed. Never imports real call artifacts or lead data."""
    added = 0
    for kind, ref, title, content, listing in DEMO_KNOWLEDGE:
        existing = repository.session.scalar(
            select(KnowledgeChunk).where(KnowledgeChunk.source_ref == ref)
        )
        if existing:
            continue
        repository.add_chunk(
            source_type=kind, source_ref=ref, title=title, content=content,
            embedding=embeddings.embed_documents([content])[0],
            metadata_json={
                "curated": True, "demo": True,
                **({"listing_ref": listing} if listing else {}),
            },
        )
        added += 1
    return added
