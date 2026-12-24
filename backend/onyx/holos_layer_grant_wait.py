"""Wait, at a preview's start, until the persistence layer's database lets
the preview's user read it (deployment/holos/README.md).

A preview of a layer logs in as the layer's member role. The role exists as
soon as the platform makes it, but has no privilege until the layer's
background grants them at its start (onyx.holos_layer_members). A preview
that boots between the two would fail every query, so its api and mcp
containers run this first. It returns at once for a user with the
privileges, such as the layer's owner or a standalone preview's user.
"""

import os
import sys
import time

from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.holos_layer import can_read_schema_revision
from onyx.utils.logger import setup_logger
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()

POLL_SECONDS = 5
_DEFAULT_WAIT_SECONDS = 900


def _wait_seconds() -> int:
    raw = os.environ.get("HOLOS_LAYER_GRANT_WAIT_SECONDS", "")
    if not raw:
        return _DEFAULT_WAIT_SECONDS
    try:
        return int(raw)
    except ValueError:
        logger.error(
            "HOLOS_LAYER_GRANT_WAIT_SECONDS=%r is no number; waiting %ds.",
            raw,
            _DEFAULT_WAIT_SECONDS,
        )
        return _DEFAULT_WAIT_SECONDS


WAIT_SECONDS = _wait_seconds()


def granted() -> bool:
    try:
        with get_session_with_current_tenant() as db_session:
            return can_read_schema_revision(db_session)
    except Exception:
        # The database may not answer yet; the next poll tries again.
        logger.exception("The preview could not read the layer's database.")
        return False


def main() -> int:
    SqlEngine.set_app_name("holos_layer_grant_wait")
    SqlEngine.init_engine(pool_size=1, max_overflow=0)
    CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA)
    deadline = time.monotonic() + WAIT_SECONDS
    waited = False
    while not granted():
        if time.monotonic() >= deadline:
            logger.error(
                "The layer's database gave this preview's user no privileges "
                "within %ds.",
                WAIT_SECONDS,
            )
            return 1
        if not waited:
            logger.notice(
                "Waiting for the layer's background to grant this preview's user."
            )
            waited = True
        time.sleep(POLL_SECONDS)
    if waited:
        logger.notice("The layer's database grants this preview's user.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
