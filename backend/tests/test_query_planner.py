import pytest

from services import query_planner_service as planner


def test_focused_question_skips_planner(monkeypatch):
    """A focused question should remain one retrieval query."""

    def should_not_run(question: str) -> str:
        raise AssertionError("Planner LLM should not be called.")

    monkeypatch.setattr(planner, "generate_query_plan", should_not_run)

    question = "What is Demo User's salary?"

    assert planner.plan_search_queries(question) == [question]


def test_broad_question_returns_original_and_focused_queries(monkeypatch):
    """A broad question can produce up to four total retrieval queries."""

    monkeypatch.setattr(
        planner,
        "generate_query_plan",
        lambda question: """
        {
            "queries": [
                "Who manages Project Atlas?",
                "What risks are reported for Project Atlas?",
                "What are the next steps for Project Atlas?"
            ]
        }
        """,
    )

    result = planner.plan_search_queries(
        "Give me an overview of Project Atlas, including owner, risks, and next steps."
    )

    assert result == [
        "Give me an overview of Project Atlas, including owner, risks, and next steps.",
        "Who manages Project Atlas?",
        "What risks are reported for Project Atlas?",
        "What are the next steps for Project Atlas?",
    ]


def test_invalid_json_falls_back_to_original_question(monkeypatch):
    """Bad planner output must not break normal retrieval."""

    monkeypatch.setattr(
        planner,
        "generate_query_plan",
        lambda question: "This is not JSON",
    )

    question = "List all information about Project Atlas."

    assert planner.plan_search_queries(question) == [question]


def test_duplicate_queries_are_removed(monkeypatch):
    """The original question and duplicate sub-queries appear once only."""

    monkeypatch.setattr(
        planner,
        "generate_query_plan",
        lambda question: """
        {
            "queries": [
                "Who manages Project Atlas?",
                "Who manages Project Atlas?",
                "What is the current status of Project Atlas?"
            ]
        }
        """,
    )

    result = planner.plan_search_queries(
        "Tell me everything about Project Atlas, including owner and status."
    )

    assert result == [
        "Tell me everything about Project Atlas, including owner and status.",
        "Who manages Project Atlas?",
        "What is the current status of Project Atlas?",
    ]


def test_planner_error_falls_back_to_original_question(monkeypatch):
    """Provider failures must fall back safely."""

    def raise_error(question: str) -> str:
        raise RuntimeError("Provider unavailable")

    monkeypatch.setattr(planner, "generate_query_plan", raise_error)

    question = "Summarize Project Atlas, including risks and next steps."

    assert planner.plan_search_queries(question) == [question]