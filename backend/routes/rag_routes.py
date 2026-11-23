from fastapi import APIRouter, Depends, HTTPException

from models.rag_model import AskQuestionRequest
from services.access.policy import UserContext
from services.company_brain_service import answer_question
from utils.auth import get_current_user

router = APIRouter(prefix="/api/rag", tags=["Company Brain RAG"])

NO_ANSWER = "I could not find this information in the accessible documents."

# Follow-up fallback: how many earlier questions of the same conversation are added to a weak follow-up.
HISTORY_QUESTIONS = 2


def _retrieve(search_text: str, ctx: UserContext):
    """One retrieval pass (unchanged logic): plan, permission-filtered chunks, graph facts."""

    plan = plan_retrieval(search_text)

    # At most 3 chunks per document, so multi-document questions (impact, dependencies) get a wider mix of sources.
    chunks = retrieve_relevant_chunks(question=search_text, ctx=ctx, limit=10, max_per_document=5, plan=plan)
    facts = retrieve_graph_facts(plan, ctx)
    return plan, chunks, facts


def _name_key(text) -> str:
    """Lowercase, letters/digits only, padded with spaces so file names match as whole words."""
    return " " + re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip() + " "


def _cited_in_answer(sources: list, answer: str) -> list:
    """Keep only the sources whose document name appears in the answer.

    If the answer names none of them (the model cited nothing explicitly), every source is kept,
    so a real answer never loses all of its citations.
    """

    answer_key = _name_key(answer)
    cited = []

    for s in sources:
        name = str(s.get("source") or "")
        stem = name[:-4] if name.lower().endswith(".pdf") else name
        if _name_key(stem).strip() and _name_key(stem) in answer_key:
            cited.append(s)

    return cited or sources


def _is_weak(chunks: list, facts: list) -> bool:
    """True when this pass would end in a refusal: nothing found, or only low-relevance chunks."""

    if not chunks and not facts:
        return True
    return not facts and rerank_service.is_low_confidence(chunks)


def _no_answer(ctx: UserContext, request: AskQuestionRequest, question: str, audit_after: dict) -> dict:
    """Refuse without calling the LLM, but keep the turn in chat history like any other answer."""

    audit_service.record(ctx, "rag.ask", question, after=audit_after)

    # Saved so a new chat gets a real conversation_id; otherwise the next question in that
    # chat would be sent with the browser's temporary id and fail.
    conv_id, num = chat_service.save_chat_turn(
        user_uuid=ctx.user_uuid,
        conversation_id=request.conversation_id,
        question=question,
        answer=NO_ANSWER,
        sources=[],
    )
    return {"answer": NO_ANSWER, "sources": [], "conversation_id": conv_id, "num": num}


@router.post("/ask")
def ask_question(
    request: AskQuestionRequest,
    ctx: UserContext = Depends(get_current_user),
):
    """Answer from documents the authenticated user may access."""

    try:
        return answer_question(
            ctx=ctx,
            question=request.question,
            conversation_id=request.conversation_id,
            use_conversation_history=True,
            persist_chat=True,
            audit_action="rag.ask",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc