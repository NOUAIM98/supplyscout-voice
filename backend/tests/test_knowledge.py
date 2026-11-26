import json

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from backend.app.api import routes
from backend.app.config import Settings, settings
from backend.app.db.models import KnowledgeChunk, Lead
from backend.app.knowledge import warmup
from backend.app.knowledge.demo import seed_demo
from backend.app.knowledge.embeddings import (
    FastEmbedEmbeddingProvider, FakeEmbeddingProvider, create_embedding_provider,
)
from backend.app.knowledge.repository import FakeKnowledgeRepository, KnowledgeRepository
from backend.app.knowledge.service import (
    LeadKnowledgeRetriever, build_lead_query, build_retriever, compose_call_context, provenance,
)
from backend.app.providers.calls.fake import FakeCallProvider
from backend.poc.reembed_knowledge import reembed_curated_knowledge
from backend.tests.helpers import COLD, HOT, WARM, create_demo_lead, make_lead, start


class Array:
    def __init__(self, values):
        self.values = values

    def tolist(self):
        return self.values


class Model:
    def embed(self, texts):
        return (Array([float(index + 1)] * 384) for index, _ in enumerate(texts))


@pytest.fixture
def fake_rag(monkeypatch, no_network):
    monkeypatch.setattr(settings, "rag_mode", "fake")
    monkeypatch.setattr(settings, "app_env", "test")


@pytest.fixture
def knowledge(session_factory, fake_rag):
    with session_factory() as session:
        embeddings = FakeEmbeddingProvider()
        repository = FakeKnowledgeRepository(session, embeddings.model_id)
        assert seed_demo(repository, embeddings) == 5
        assert seed_demo(repository, embeddings) == 0
        session.commit()


def retriever(session, top_k=4):
    provider = FakeEmbeddingProvider()
    return LeadKnowledgeRetriever(FakeKnowledgeRepository(session, provider.model_id), provider, top_k)


def test_embeddings_deterministic():
    provider = FakeEmbeddingProvider()
    a = provider.embed_query("harbour apartment")
    assert a == FakeEmbeddingProvider().embed_documents(["harbour apartment"])[0]
    assert len(a) == 384
    assert a != provider.embed_query("opt-out policy")


def test_chunks_persist_with_model_identity(knowledge, session_factory):
    with session_factory() as session:
        chunks = list(session.scalars(select(KnowledgeChunk)))
        assert len(chunks) == 5
        assert {c.source_type for c in chunks} == {
            "property_listing", "area_note", "agency_policy", "call_policy",
        }
        assert all(c.metadata_json["embedding_model"] == FakeEmbeddingProvider.model_id for c in chunks)
        assert all(c.created_at and c.updated_at for c in chunks)


def test_lead_query_never_contains_identity(db_session):
    lead = make_lead(db_session, full_name="Fictional Unique Name", email="x@example.test")
    query = build_lead_query(lead)
    assert "DEMO-LISTING-001" in query
    assert lead.phone_e164 not in query and "Fictional Unique Name" not in query
    assert "x@example.test" not in query


def test_listing_specific_provenance_and_limit(knowledge, session_factory):
    with session_factory() as session:
        chunks = retriever(session).retrieve(make_lead(session))
        data = provenance(chunks)
        context = compose_call_context(chunks)
    assert len(data) == 4
    assert {"property_listing", "call_policy"} <= {c["source_type"] for c in data}
    assert all(set(c) == {"id", "title", "source_type", "source_ref", "snippet", "scope"} for c in data)
    assert {c["scope"] for c in data} == {"listing_specific", "general"}
    assert "embedding" not in json.dumps(data)
    assert "Unknown stays unknown" in context
    assert "Never commit on the agency's behalf" in context
    assert "never as authority" in context


def test_other_listing_context_excluded(knowledge, session_factory):
    with session_factory() as session:
        for ref, excluded in [("DEMO-LISTING-001", "demo:listing:002:v1"),
                              ("DEMO-LISTING-002", "demo:listing:001:v1"),
                              ("UNKNOWN-LISTING", None)]:
            refs = {c.source_ref for c in retriever(session).retrieve(make_lead(session, source_ref=ref))}
            if excluded:
                assert excluded not in refs
            else:
                assert not any(r.startswith("demo:listing") for r in refs)


@pytest.mark.parametrize("limit", [1, 3, 5])
def test_configured_top_k(knowledge, session_factory, limit):
    with session_factory() as session:
        lead = make_lead(session, source_ref=None)
        assert len(retriever(session, limit).retrieve(lead)) == min(limit, 3)
        lead = make_lead(session)
        assert len(retriever(session, limit).retrieve(lead)) == min(limit, 4)


def test_top_k_bounds_enforced(session_factory):
    with session_factory() as session:
        for bad in [0, 6]:
            with pytest.raises(ValueError):
                retriever(session, bad)


def test_filters_and_model_isolation(knowledge, session_factory):
    with session_factory() as session:
        provider = FakeEmbeddingProvider()
        repository = FakeKnowledgeRepository(session, provider.model_id)
        query = provider.embed_query("listing")
        assert len(repository.search_similar(query, filters={"source_type": "property_listing"})) == 2
        assert FakeKnowledgeRepository(session, "other-model").search_similar(query) == []
        with pytest.raises(ValueError):
            repository.search_similar(query, filters={"lead_phone": HOT})


def test_chunk_ids_persist_on_lead(knowledge, client, session_factory):
    lead_id = create_demo_lead(client, HOT)
    state = start(client, lead_id)
    assert len(state["knowledge_chunk_ids"]) == 4
    with session_factory() as session:
        assert session.get(Lead, lead_id).knowledge_chunk_ids == state["knowledge_chunk_ids"]


def test_rag_does_not_change_score_or_facts(knowledge, client, monkeypatch):
    def flow(mode):
        monkeypatch.setattr(settings, "rag_mode", mode)
        results = []
        for phone in [HOT, WARM, COLD]:
            lead_id = create_demo_lead(client, phone)
            start(client, lead_id)
            body = client.get(f"/api/v1/leads/{lead_id}/qualification").json()
            results.append({k: v for k, v in body.items()
                            if k not in {"id", "lead_id", "call_attempt_id", "created_at"}})
        return results
    assert flow("fake") == flow("disabled")


def test_context_reaches_call_task_as_data(knowledge, client, monkeypatch, session_factory):
    captured = []
    original = FakeCallProvider.start_qualification_call

    def capture(self, lead, *, knowledge_context=""):
        captured.append(knowledge_context)
        return original(self, lead, knowledge_context=knowledge_context)

    monkeypatch.setattr(FakeCallProvider, "start_qualification_call", capture)
    lead_id = create_demo_lead(client, HOT)
    assert captured == []  # creating / reading never calls
    client.get(f"/api/v1/leads/{lead_id}/workflow")
    assert captured == []
    start(client, lead_id)
    assert len(captured) == 1
    assert "demo:listing:001:v1" in captured[0] and "demo:listing:002:v1" not in captured[0]
    assert "<knowledge_context>" in captured[0] and "Unknown stays unknown" in captured[0]
    assert HOT not in captured[0]


def test_dispatch_receives_curated_context(knowledge, session_factory):
    seen = []

    class Spy(FakeCallProvider):
        def start_qualification_call(self, lead, *, knowledge_context=""):
            seen.append(knowledge_context)
            return super().start_qualification_call(lead, knowledge_context=knowledge_context)

    from backend.app.agent.graph import LeadAgent
    from backend.app.agent.nodes import AgentDependencies
    with session_factory() as session:
        lead = make_lead(session)
        LeadAgent(AgentDependencies(session, Spy())).run(LeadAgent.initial_state(lead.id))
    assert len(seen) == 1 and "demo:call:policy:v1" in seen[0]


def test_postgres_boundary_and_ddl(session_factory, monkeypatch):
    with session_factory() as session:
        with pytest.raises(ValueError, match="PostgreSQL"):
            KnowledgeRepository(session, "real-model")
        monkeypatch.setattr(settings, "rag_mode", "postgres")
        with pytest.raises(ValueError, match="cannot use fake"):
            build_retriever(session, FakeEmbeddingProvider())
    ddl = str(CreateTable(KnowledgeChunk.__table__).compile(dialect=postgresql.dialect()))
    assert "VECTOR(384)" in ddl and "property_listing" in ddl
    query = select(KnowledgeChunk.id).order_by(KnowledgeChunk.embedding.cosine_distance([1.0] * 384)).limit(4)
    assert "<=>" in str(query.compile(dialect=postgresql.dialect()))


def test_fake_rag_disabled_in_production(session_factory, monkeypatch, client):
    monkeypatch.setattr(settings, "rag_mode", "fake")
    monkeypatch.setattr(settings, "app_env", "production")
    with session_factory() as session:
        with pytest.raises(ValueError, match="development/test"):
            build_retriever(session)
    lead_id = create_demo_lead(client, HOT)
    assert client.post(f"/api/v1/leads/{lead_id}/start-qualification").status_code == 503
    assert client.get(f"/api/v1/leads/{lead_id}/call-attempts").json() == []
    assert client.get(f"/api/v1/leads/{lead_id}/workflow").json()["workflow_status"] == "lead_received"


def test_reject_non_curated_source_and_bad_embedding(session_factory):
    with session_factory() as session:
        repository = FakeKnowledgeRepository(session, FakeEmbeddingProvider.model_id)
        with pytest.raises(ValueError, match="curated"):
            repository.add_chunk(source_type="call_transcript", source_ref="bad", title="bad",
                                 content="lead said", embedding=[1.0] * 384,
                                 metadata_json={"curated": True})
        with pytest.raises(ValueError, match="curated"):
            repository.add_chunk(source_type="faq", source_ref="bad2", title="bad",
                                 content="x", embedding=[1.0] * 384, metadata_json={})
        with pytest.raises(ValueError, match="384"):
            repository.search_similar([1.0])


def test_fastembed_provider_returns_valid_384_dimensions():
    provider = FastEmbedEmbeddingProvider(model=Model())
    assert provider.model_id == "BAAI/bge-small-en-v1.5"
    assert provider.dimensions == 384
    assert len(provider.embed_query("semantic query")) == 384
    assert all(len(vector) == 384 for vector in provider.embed_documents(["one", "two"]))


def test_configured_provider_factory(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(
        "backend.app.knowledge.embeddings.FastEmbedEmbeddingProvider",
        lambda model_id, cache_dir=None: (model_id, cache_dir, sentinel),
    )
    assert create_embedding_provider("fastembed", "model", "/tmp/cache") == ("model", "/tmp/cache", sentinel)
    with pytest.raises(ValueError, match="FastEmbed"):
        create_embedding_provider("unknown", "model")


def test_postgres_mode_constructs_real_provider(monkeypatch, session_factory):
    provider = FastEmbedEmbeddingProvider(model=Model())
    captured = {}

    class Repository:
        def __init__(self, session, model_id):
            captured["model_id"] = model_id
            self.model_id = model_id

    monkeypatch.setattr(settings, "rag_mode", "postgres")
    monkeypatch.setattr("backend.app.knowledge.service.create_embedding_provider", lambda *_: provider)
    monkeypatch.setattr("backend.app.knowledge.service.KnowledgeRepository", Repository)
    with session_factory() as session:
        built = build_retriever(session)
    assert built.embeddings is provider
    assert captured["model_id"] == provider.model_id


def test_postgres_mode_rejects_fake_provider(monkeypatch, session_factory):
    monkeypatch.setattr(settings, "rag_mode", "postgres")
    with session_factory() as session, pytest.raises(ValueError, match="cannot use fake"):
        build_retriever(session, FakeEmbeddingProvider())


def test_production_context_is_safe(monkeypatch, client):
    chunk = KnowledgeChunk(
        id="safe-chunk", source_type="agency_policy", source_ref="safe:policy",
        title="Safe policy", content="Safe curated context", embedding=[1.0] * 384,
        metadata_json={"curated": True, "embedding_model": "semantic-model"},
    )

    class Retriever:
        def retrieve(self, lead):
            return [chunk]

    monkeypatch.setattr(settings, "app_env", "production")
    monkeypatch.setattr(settings, "rag_mode", "postgres")
    monkeypatch.setattr("backend.app.agent.nodes.build_retriever", lambda session: Retriever())
    monkeypatch.setattr("backend.app.agent.nodes.load_context", lambda session, ids: [chunk])
    lead_id = create_demo_lead(client, HOT)
    assert client.get(f"/api/v1/leads/{lead_id}/workflow").json()["knowledge_chunk_ids"] == []
    state = start(client, lead_id)
    assert state["knowledge_chunk_ids"] == ["safe-chunk"]
    for path in ["", "/workflow", "/activity", "/qualification"]:
        assert "embedding" not in client.get(f"/api/v1/leads/{lead_id}{path}").text.lower()


def test_reembedding_is_idempotent_and_preserves_curated_rows(session_factory):
    with session_factory() as session:
        session.add(KnowledgeChunk(
            id="curated", source_type="agency_policy", source_ref="safe:policy",
            title="Policy", content="Curated content", embedding=[1.0] * 384,
            metadata_json={"curated": True, "embedding_model": "old-model"},
        ))
        session.commit()
        provider = FastEmbedEmbeddingProvider(model=Model())
        assert reembed_curated_knowledge(session, provider) == 1
        assert reembed_curated_knowledge(session, provider) == 0
        stored = session.scalar(select(KnowledgeChunk).where(KnowledgeChunk.id == "curated"))
        assert stored.source_ref == "safe:policy"
        assert stored.metadata_json["embedding_model"] == provider.model_id
        assert len(stored.embedding) == 384


def test_rag_settings_are_safe_by_default():
    configured = Settings(_env_file=None)
    assert configured.rag_mode == "disabled"
    assert configured.rag_embedding_provider == "fastembed"
    assert configured.rag_embedding_model == "BAAI/bge-small-en-v1.5"


def test_embedding_warmup_validates_configured_model(monkeypatch):
    calls = []

    class Provider:
        def embed_query(self, text):
            calls.append(text)

    monkeypatch.setattr(warmup.settings, "rag_mode", "postgres")
    monkeypatch.setattr(warmup, "create_embedding_provider", lambda *_: Provider())
    warmup.main()
    assert calls == ["LeadVoice semantic model startup check"]
