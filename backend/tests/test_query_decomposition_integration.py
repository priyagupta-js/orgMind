from services import company_brain_service as brain
from services.query_router import RetrievalPlan


class FakeContext:
    """Minimal authenticated user context for this no-database test."""

    user_uuid = "test-user"

    def has(self, permission: str) -> bool:
        return False


def test_broad_question_runs_all_subqueries_and_merges_evidence(monkeypatch):
    """Broad questions retrieve each sub-query with one user context."""

    original_question = (
        "Give me Project Atlas owner, status, risks, and next steps."
    )

    planned_queries = [
        original_question,
        "Who manages Project Atlas?",
        "What are the next steps for Project Atlas?",
    ]

    ctx = FakeContext()
    calls = []
    captured = {}
    audit_rows = []

    first_plan = RetrievalPlan(
        entity_keys=("project atlas",),
        relational=True,
    )
    second_plan = RetrievalPlan(
        entity_keys=("project atlas",),
        relational=True,
    )
    third_plan = RetrievalPlan(
        entity_keys=("project atlas",),
        relational=False,
    )

    chunk_owner = {
        "chunk_uuid": "chunk-owner",
        "document_uuid": "doc-atlas",
        "source": "atlas.pdf",
        "page": 1,
        "text": "Vikram Rao manages Project Atlas.",
    }

    chunk_next_steps = {
        "chunk_uuid": "chunk-next-steps",
        "document_uuid": "doc-atlas",
        "source": "atlas.pdf",
        "page": 2,
        "text": "Project Atlas next steps include production rollout.",
    }

    atlas_fact = {
        "subject": "Vikram Rao",
        "relation": "MANAGES",
        "object": "Project Atlas",
        "chunk_uuid": "chunk-owner",
        "document_uuid": "doc-atlas",
        "source": "atlas.pdf",
        "page": 1,
    }

    def fake_retrieve(search_query, received_ctx):
        calls.append((search_query, received_ctx))

        if search_query == original_question:
            return first_plan, [chunk_owner], [atlas_fact]

        if search_query == "Who manages Project Atlas?":
            # Deliberately return duplicates to prove merge de-duplicates them.
            return second_plan, [chunk_owner], [atlas_fact]

        return third_plan, [chunk_next_steps], []

    def fake_rerank(question, chunks):
        captured["rerank_question"] = question
        captured["rerank_chunks"] = chunks
        return chunks

    def fake_generate_answer(question, context):
        captured["answer_question"] = question
        captured["answer_context"] = context
        return (
            "Project Atlas is managed by Vikram Rao, and its next steps "
            "include production rollout (atlas.pdf, p.1)."
        )

    def fake_audit_record(actor, action, target, before=None, after=None):
        audit_rows.append({
            "actor": actor,
            "action": action,
            "target": target,
            "after": after,
        })

    monkeypatch.setattr(brain, "detect_intent", lambda question: ("question", None))
    monkeypatch.setattr(brain, "plan_search_queries", lambda question: planned_queries)
    monkeypatch.setattr(brain, "_retrieve", fake_retrieve)
    monkeypatch.setattr(brain, "_rerank_merged_chunks", fake_rerank)
    monkeypatch.setattr(brain, "generate_answer", fake_generate_answer)
    monkeypatch.setattr(brain.audit_service, "record", fake_audit_record)

    response = brain.answer_question(
        ctx=ctx,
        question=original_question,
        use_conversation_history=False,
        persist_chat=False,
    )

    # Every planned query is retrieved.
    assert [query for query, _ in calls] == planned_queries

    # Every retrieval uses the exact same authenticated user context.
    assert all(received_ctx is ctx for _, received_ctx in calls)

    # Duplicate chunk from the first two queries is removed.
    assert len(captured["rerank_chunks"]) == 2

    # Merged chunks are reranked against the original broad question.
    assert captured["rerank_question"] == original_question

    # The final answer also receives the original broad question.
    assert original_question in captured["answer_question"]
    assert "Who manages Project Atlas?" in captured["answer_question"]

    # A single duplicate fact should become one graph fact in the audit event.
    assert audit_rows[0]["after"]["graph_facts"] == 1
    assert audit_rows[0]["after"]["query_decomposition"] is True
    assert audit_rows[0]["after"]["subquery_count"] == 3

    assert "Vikram Rao" in response["answer"]
    assert len(response["sources"]) == 2