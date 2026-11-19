"""Turn broad user questions into safe, focused retrieval queries."""

from collections import OrderedDict
from time import monotonic

import json
import logging
import re

from services.llm_service import generate_query_plan


logger = logging.getLogger(__name__)

MAX_TOTAL_QUERIES = 5
MAX_PLANNED_QUERY_LENGTH = 300

PLAN_CACHE_TTL_SECONDS = 900
PLAN_CACHE_MAX_SIZE = 500
PLAN_CACHE_VERSION = "v1"

_plan_cache: OrderedDict[str, tuple[float, list[str]]] = OrderedDict()

# Generic broad-question signals only.
# These are not tied to Demo User, salary, HR, Finance, or any specific PDF.
BROAD_QUESTION_PATTERN = re.compile(
    r"\b("
    r"tell\s+me\s+everything|all\s+information|list\s+all|"
    r"summari[sz]e|overview|including|compare|"
    r"risks?\s+and|next\s+steps?\s+and"
    r")\b",
    re.IGNORECASE,
)


def _normalize(text: str) -> str:
    """Return one clean line of text for validation and de-duplication."""

    return " ".join(str(text or "").split()).strip()

def _cache_key(question: str) -> str:
    return f"{PLAN_CACHE_VERSION}:{_normalize(question).casefold()}"


def _get_cached_plan(question: str) -> list[str] | None:
    key = _cache_key(question)
    cached = _plan_cache.get(key)

    if cached is None:
        return None

    created_at, queries = cached

    if monotonic() - created_at > PLAN_CACHE_TTL_SECONDS:
        _plan_cache.pop(key, None)
        return None

    _plan_cache.move_to_end(key)
    return list(queries)


def _cache_plan(question: str, queries: list[str]) -> None:
    key = _cache_key(question) #v1:Normalized question
    _plan_cache[key] = (monotonic(), list(queries)) #monotonic() returns the current time in seconds used to track the 15 min
    _plan_cache.move_to_end(key)

    while len(_plan_cache) > PLAN_CACHE_MAX_SIZE: #when the cache exceeds 500 entries, remove the oldest entry
        _plan_cache.popitem(last=False)


def should_decompose(question: str) -> bool:
    """Avoid a planner call when a question is already short and focused."""

    cleaned = _normalize(question)
    word_count = len(cleaned.split())

    has_multiple_requests = cleaned.count(",") >= 2 or cleaned.count("?") >= 2
    has_strong_broad_signal = bool(BROAD_QUESTION_PATTERN.search(cleaned))

    return has_strong_broad_signal or (
        word_count >= 16
        and has_multiple_requests
        and bool(re.search(r"\band\b", cleaned, re.IGNORECASE))
    )


def _validated_queries(original_question: str, planned_queries: object) -> list[str]:
    """Keep only safe, unique planner output and always retain the original query."""

    if not isinstance(planned_queries, list):
        return [original_question]

    queries = [original_question]
    seen = {original_question.casefold()}

    for item in planned_queries:
        if not isinstance(item, str):
            continue

        cleaned = _normalize(item)

        if len(cleaned) < 4 or len(cleaned) > MAX_PLANNED_QUERY_LENGTH:
            continue

        key = cleaned.casefold()

        if key in seen:
            continue

        seen.add(key)
        queries.append(cleaned)

        if len(queries) >= MAX_TOTAL_QUERIES:
            break

    return queries


def plan_search_queries(question: str) -> list[str]:
    """
    Return focused retrieval queries for a broad question.

    Planner failures fall back safely to the original question, so normal
    Company Brain retrieval continues to work.
    """

    original_question = _normalize(question)

    if not original_question:
        return []

    if not should_decompose(original_question):
        return [original_question]

    cached = _get_cached_plan(original_question)

    if cached is not None:
        return cached
        
    try:
        raw_plan = generate_query_plan(original_question)
        payload = json.loads(raw_plan)

        queries = _validated_queries(
            original_question,
            payload.get("queries"),
        )

        _cache_plan(original_question, queries)

        return queries

    except Exception as exc:
        # Do not log the user's whole question or model output.
        logger.warning(
            "Query planner failed; using original question only: %s",
            type(exc).__name__,
        )
        return [original_question]