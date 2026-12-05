"""Says when a Holos persistence layer's docs are first indexed.

The layer's background runs this under supervisord, after
onyx.holos_layer_setup made the docs' web connector (HOLOS_LAYER_DOCS_URL).
It polls the database until the connector's pair has a successful index
attempt, logs one line that the layer workflow matches verbatim, and exits 0.
With HOLOS_LAYER_DOCS_URL unset it exits 0 and logs nothing.
"""

import os
import time
from enum import Enum

from pydantic import BaseModel

from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import IndexingStatus
from onyx.db.holos_layer import fetch_cc_pair_by_name
from onyx.db.index_attempt import (
    get_latest_index_attempt_for_cc_pair_id,
    get_latest_successful_index_attempt_for_cc_pair_id,
)
from onyx.db.models import IndexAttempt
from onyx.holos_layer_setup import DOCS_CONNECTOR_NAME
from onyx.utils.logger import setup_logger
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()

HOLOS_LAYER_DOCS_URL = os.environ.get("HOLOS_LAYER_DOCS_URL", "").strip() or None

POLL_SECONDS = 15


class AttemptState(BaseModel):
    """What the watch needs of an index attempt."""

    id: int
    status: IndexingStatus
    docs_indexed: int
    error_msg: str | None = None

    @classmethod
    def from_attempt(cls, attempt: IndexAttempt) -> "AttemptState":
        return cls(
            id=attempt.id,
            status=attempt.status,
            docs_indexed=attempt.total_docs_indexed or 0,
            error_msg=attempt.error_msg,
        )


class Outcome(str, Enum):
    WAIT = "wait"
    INDEXED = "indexed"
    FAILED = "failed"


class Decision(BaseModel):
    outcome: Outcome
    docs_indexed: int = 0
    reason: str | None = None
    attempt_id: int | None = None


def decide(
    latest_successful: AttemptState | None,
    latest_finished: AttemptState | None,
) -> Decision:
    """INDEXED once an attempt succeeded: SUCCESS, or COMPLETED_WITH_ERRORS
    with documents indexed. FAILED when the latest finished attempt failed,
    which Onyx retries. WAIT otherwise."""
    if latest_successful is not None and (
        latest_successful.status == IndexingStatus.SUCCESS
        or (
            latest_successful.status == IndexingStatus.COMPLETED_WITH_ERRORS
            and latest_successful.docs_indexed > 0
        )
    ):
        return Decision(
            outcome=Outcome.INDEXED,
            docs_indexed=latest_successful.docs_indexed,
            attempt_id=latest_successful.id,
        )
    if latest_finished is not None and latest_finished.status == IndexingStatus.FAILED:
        reason = (latest_finished.error_msg or "no error message").strip()
        # One line: the worker reads the log line by line.
        reason = " ".join(reason.split()).rstrip(".")
        return Decision(
            outcome=Outcome.FAILED, reason=reason, attempt_id=latest_finished.id
        )
    return Decision(outcome=Outcome.WAIT)


def check_once() -> Decision:
    with get_session_with_current_tenant() as db_session:
        pair = fetch_cc_pair_by_name(db_session, DOCS_CONNECTOR_NAME)
        if pair is None:
            return Decision(outcome=Outcome.WAIT)
        successful = get_latest_successful_index_attempt_for_cc_pair_id(
            db_session=db_session, connector_credential_pair_id=pair.id
        )
        finished = get_latest_index_attempt_for_cc_pair_id(
            db_session=db_session,
            connector_credential_pair_id=pair.id,
            secondary_index=False,
        )
        return decide(
            AttemptState.from_attempt(successful) if successful else None,
            AttemptState.from_attempt(finished) if finished else None,
        )


def watch() -> None:
    reported_failure: int | None = None
    while True:
        try:
            decision = check_once()
        except Exception:
            # The database may not answer yet; the next poll tries again.
            logger.exception("The layer's docs watch could not read the database.")
            decision = Decision(outcome=Outcome.WAIT)

        if decision.outcome == Outcome.INDEXED:
            logger.notice(
                "The layer's docs are indexed: %d documents.", decision.docs_indexed
            )
            return
        if (
            decision.outcome == Outcome.FAILED
            and decision.attempt_id != reported_failure
        ):
            logger.notice("The layer's docs failed to index: %s.", decision.reason)
            reported_failure = decision.attempt_id
        time.sleep(POLL_SECONDS)


def main() -> None:
    if HOLOS_LAYER_DOCS_URL is None:
        return
    SqlEngine.set_app_name("holos_layer_watch")
    SqlEngine.init_engine(pool_size=2, max_overflow=0)
    CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA)
    watch()


if __name__ == "__main__":
    main()
