"""The one-time setup of a Holos persistence layer (deployment/fly/README.md).

A persistence layer holds one schema version's data, which every preview that
joins it shares. Its previews set SKIP_SETUP_ONYX_ON_STARTUP and run no
migration, so the layer's background runs, before its workers start,
`alembic upgrade head` and then this module: setup_onyx for the default
schema, as the api server would at its start, and the file store's
initialization, which creates the bucket. Both are idempotent, so running
them at each start of the background is safe.
"""

from onyx.configs.app_configs import POSTGRES_API_SERVER_POOL_OVERFLOW
from onyx.configs.app_configs import POSTGRES_API_SERVER_POOL_SIZE
from onyx.configs.app_configs import POSTGRES_API_SERVER_READ_ONLY_POOL_OVERFLOW
from onyx.configs.app_configs import POSTGRES_API_SERVER_READ_ONLY_POOL_SIZE
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from onyx.db.engine.sql_engine import SqlEngine
from onyx.file_store.file_store import get_default_file_store
from onyx.setup import setup_onyx
from onyx.utils.logger import setup_logger
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()


def main() -> None:
    SqlEngine.set_app_name("holos_layer_setup")
    SqlEngine.init_engine(
        pool_size=POSTGRES_API_SERVER_POOL_SIZE,
        max_overflow=POSTGRES_API_SERVER_POOL_OVERFLOW,
    )
    SqlEngine.init_readonly_engine(
        pool_size=POSTGRES_API_SERVER_READ_ONLY_POOL_SIZE,
        max_overflow=POSTGRES_API_SERVER_READ_ONLY_POOL_OVERFLOW,
    )
    CURRENT_TENANT_ID_CONTEXTVAR.set(POSTGRES_DEFAULT_SCHEMA)
    with get_session_with_current_tenant() as db_session:
        setup_onyx(db_session, POSTGRES_DEFAULT_SCHEMA)
    get_default_file_store().initialize()
    logger.notice("The persistence layer's setup is done.")


if __name__ == "__main__":
    main()
