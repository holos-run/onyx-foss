"""Tests for the watch that says when a Holos persistence layer's docs are
first indexed."""

import logging
from unittest.mock import patch

import pytest

from onyx import holos_layer_watch
from onyx.db.enums import IndexingStatus
from onyx.holos_layer_watch import AttemptState, Decision, Outcome, decide

_MOD = "onyx.holos_layer_watch"


def _attempt(
    status: IndexingStatus, docs: int = 0, error: str | None = None, id: int = 1
) -> AttemptState:
    return AttemptState(id=id, status=status, docs_indexed=docs, error_msg=error)


def test_waits_with_no_attempt() -> None:
    assert decide(None, None).outcome == Outcome.WAIT


def test_indexed_on_success() -> None:
    attempt = _attempt(IndexingStatus.SUCCESS, docs=42)
    decision = decide(attempt, attempt)
    assert decision.outcome == Outcome.INDEXED
    assert decision.docs_indexed == 42


def test_indexed_on_success_with_no_documents() -> None:
    attempt = _attempt(IndexingStatus.SUCCESS, docs=0)
    assert decide(attempt, attempt).outcome == Outcome.INDEXED


def test_completed_with_errors_counts_only_with_documents() -> None:
    with_docs = _attempt(IndexingStatus.COMPLETED_WITH_ERRORS, docs=3)
    assert decide(with_docs, with_docs).outcome == Outcome.INDEXED
    without = _attempt(IndexingStatus.COMPLETED_WITH_ERRORS, docs=0)
    assert decide(without, without).outcome == Outcome.WAIT


def test_failed_attempt_reports_one_line_reason() -> None:
    failed = _attempt(IndexingStatus.FAILED, error="Fetch refused.\nby the guard.")
    decision = decide(None, failed)
    assert decision.outcome == Outcome.FAILED
    assert decision.reason == "Fetch refused. by the guard"


def test_success_wins_over_a_later_failure() -> None:
    success = _attempt(IndexingStatus.SUCCESS, docs=5, id=1)
    failed = _attempt(IndexingStatus.FAILED, error="boom", id=2)
    assert decide(success, failed).outcome == Outcome.INDEXED


@pytest.mark.parametrize(
    "status", [IndexingStatus.CANCELED, IndexingStatus.INTERRUPTED]
)
def test_other_terminal_states_wait(status: IndexingStatus) -> None:
    assert decide(None, _attempt(status)).outcome == Outcome.WAIT


def test_main_does_nothing_without_docs_url() -> None:
    with (
        patch(f"{_MOD}.HOLOS_LAYER_DOCS_URL", None),
        patch(f"{_MOD}.SqlEngine") as engine,
        patch(f"{_MOD}.watch") as watch,
    ):
        holos_layer_watch.main()
    engine.init_engine.assert_not_called()
    watch.assert_not_called()


def test_watch_logs_failure_once_then_indexed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    decisions = [
        Decision(outcome=Outcome.FAILED, reason="boom", attempt_id=1),
        Decision(outcome=Outcome.FAILED, reason="boom", attempt_id=1),
        Decision(outcome=Outcome.WAIT),
        Decision(outcome=Outcome.INDEXED, docs_indexed=9, attempt_id=2),
    ]
    with (
        caplog.at_level(logging.INFO),
        patch(f"{_MOD}.check_once", side_effect=decisions),
        patch(f"{_MOD}.time.sleep"),
    ):
        holos_layer_watch.watch()

    messages = [r.getMessage() for r in caplog.records]
    assert messages.count("The layer's docs failed to index: boom.") == 1
    assert messages.count("The layer's docs are indexed: 9 documents.") == 1
