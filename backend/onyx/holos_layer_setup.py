"""The one-time setup of a Holos persistence layer (deployment/holos/README.md).

A persistence layer holds one schema version's data, which every preview that
joins it shares. Its previews set SKIP_SETUP_ONYX_ON_STARTUP and run no
migration, so the layer's background runs, before its workers start,
`alembic upgrade head` and then this module: setup_onyx for the default
schema, as the api server would at its start, and the file store's
initialization, which creates the bucket.

It also does the two steps of the layer build that need the layer's Onyx,
which nothing outside the background can reach: the LLM provider and the
docs' web connector. Each is driven by environment variables and is off when
they are unset:

- HOLOS_LAYER_LLM_PROVIDER and HOLOS_LAYER_LLM_MODEL: one LLM provider with a
  placeholder key, since the egress gateway injects the real one, and the
  model as the default. With HOLOS_LAYER_LLM_API_BASE, the provider is at that
  address, such as a model gateway's, with HOLOS_LAYER_LLM_API_KEY as its key,
  and offers that model alone.
- HOLOS_LAYER_DOCS_URL: one web connector that scrapes the URL recursively,
  public, which the beat then indexes. onyx.holos_layer_watch says when the
  first index is done.

Last, onyx.holos_layer_members makes the users with credentials scoped to the
layer's data that the layer gives its previews, when the layer sets the
HOLOS_MEMBER_* secrets, and then checks that a member can create a user.

Everything here is idempotent, so running it at each start of the background
is safe. The layer workflow matches the log lines verbatim.
"""

import os

from sqlalchemy.orm import Session

from onyx.configs.app_configs import (
    DEFAULT_REFRESH_FREQ,
    POSTGRES_API_SERVER_POOL_OVERFLOW,
    POSTGRES_API_SERVER_POOL_SIZE,
    POSTGRES_API_SERVER_READ_ONLY_POOL_OVERFLOW,
    POSTGRES_API_SERVER_READ_ONLY_POOL_SIZE,
)
from onyx.configs.constants import DocumentSource
from onyx.connectors.factory import validate_connector_config
from onyx.connectors.models import InputType
from onyx.db.connector import create_connector
from onyx.db.engine.sql_engine import SqlEngine, get_session_with_current_tenant
from onyx.db.enums import LLMModelFlowType
from onyx.db.holos_layer import (
    create_unowned_public_cc_pair,
    fetch_cc_pair_by_name,
    fetch_connector_id_by_name_and_source,
)
from onyx.db.llm import (
    fetch_existing_llm_provider,
    insert_new_model_configuration__no_commit,
    update_default_model,
    upsert_llm_provider,
)
from onyx.file_store.file_store import get_default_file_store
from onyx.holos_layer_members import check_member_sign_up, ensure_layer_members
from onyx.llm.constants import AUTO_UPDATE_PROVIDERS
from onyx.llm.well_known_providers.llm_provider_options import (
    fetch_latest_models_for_provider,
    fetch_models_for_provider,
    get_recommendations,
)
from onyx.server.documents.models import ConnectorBase
from onyx.server.manage.llm.models import (
    LLMProviderUpsertRequest,
    ModelConfigurationUpsertRequest,
)
from onyx.server.manage.llm.provider_cache import invalidate_provider_listing_cache
from onyx.setup import setup_onyx
from onyx.utils.logger import setup_logger
from shared_configs.configs import POSTGRES_DEFAULT_SCHEMA
from shared_configs.contextvars import CURRENT_TENANT_ID_CONTEXTVAR

logger = setup_logger()


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


# Each step is off when its variables are unset.
HOLOS_LAYER_LLM_PROVIDER = _env("HOLOS_LAYER_LLM_PROVIDER")
HOLOS_LAYER_LLM_MODEL = _env("HOLOS_LAYER_LLM_MODEL")
HOLOS_LAYER_LLM_API_BASE = _env("HOLOS_LAYER_LLM_API_BASE")
HOLOS_LAYER_LLM_API_KEY = _env("HOLOS_LAYER_LLM_API_KEY")
HOLOS_LAYER_DOCS_URL = _env("HOLOS_LAYER_DOCS_URL")

# The egress gateway puts the real key in the request (x-api-key for
# Anthropic), so Onyx stores this placeholder and never holds a real key.
PLACEHOLDER_API_KEY = "placeholder"

# The name of the docs' connector and of its pair. onyx.holos_layer_watch
# finds the pair by it.
DOCS_CONNECTOR_NAME = "holos.run docs"


def llm_provider_name(provider: str) -> str:
    """The provider's display name in Onyx, e.g. "Anthropic" for anthropic."""
    return provider.replace("_", " ").title()


def _initial_models(provider: str, model: str) -> list[ModelConfigurationUpsertRequest]:
    """The models that PUT /admin/llm/provider gives a new provider that sends
    none (_initial_auto_update_models): the catalog, with the recommended
    models visible. The layer's model is in the list and visible too."""
    recommended = {
        m.name for m in get_recommendations().get_visible_models(provider)
    } | {model}
    catalog = fetch_latest_models_for_provider(provider)
    if catalog is None:
        catalog = fetch_models_for_provider(provider)
    names = list(dict.fromkeys([*catalog, *sorted(recommended)]))
    return [
        ModelConfigurationUpsertRequest(name=name, is_visible=name in recommended)
        for name in names
    ]


def ensure_llm_provider(
    db_session: Session,
    provider: str,
    model: str,
    api_base: str | None = None,
    api_key: str | None = None,
) -> None:
    """Ensure one LLM provider of type `provider` with the placeholder key,
    and `model` visible and the default chat model.

    A new provider is made as the admin page makes one (auto-update on for the
    providers that offer it). One that exists keeps its key and its models;
    only the model is added if it is missing, and the default set again.

    With `api_base`, the provider is at that address with `api_key`, also one
    that exists, since the platform may move its gateway. A gateway may serve
    few models, so a new provider offers `model` alone, and auto-update, which
    would add the provider's others, is off.
    """
    provider = provider.strip().lower()
    name = llm_provider_name(provider)
    changed = False

    existing = fetch_existing_llm_provider(name=name, db_session=db_session)
    if existing is None:
        view = upsert_llm_provider(
            llm_provider_upsert_request=LLMProviderUpsertRequest(
                name=name,
                provider=provider,
                api_key=api_key or PLACEHOLDER_API_KEY,
                api_key_changed=True,
                api_base=api_base,
                is_public=True,
                is_auto_mode=api_base is None and provider in AUTO_UPDATE_PROVIDERS,
                model_configurations=(
                    _initial_models(provider, model)
                    if api_base is None
                    else [ModelConfigurationUpsertRequest(name=model, is_visible=True)]
                ),
            ),
            db_session=db_session,
        )
        provider_id = view.id
        changed = True
    else:
        if existing.provider != provider:
            raise ValueError(
                f"The LLM provider {name!r} exists with the type "
                f"{existing.provider!r}, not {provider!r}."
            )
        provider_id = existing.id
        if api_base is not None:
            # update_default_model, below, commits them.
            existing.api_base = api_base
            existing.api_key = (  # ty: ignore[invalid-assignment]
                api_key or PLACEHOLDER_API_KEY
            )
            existing.is_auto_mode = False
        if model not in {mc.name for mc in existing.model_configurations}:
            insert_new_model_configuration__no_commit(
                db_session=db_session,
                llm_provider_id=provider_id,
                model_name=model,
                supported_flows=[LLMModelFlowType.CHAT],
                is_visible=True,
                max_input_tokens=None,
                display_name=None,
            )
            changed = True

    # Makes the model visible too. It raises if the model is not a chat model
    # of the provider, which stops the background's start: a wrong model must
    # not leave a layer with no default.
    update_default_model(
        db_session=db_session,
        provider_id=provider_id,
        model=model,
        flow_type=LLMModelFlowType.CHAT,
    )
    if changed:
        logger.notice("Created the layer's LLM provider %s.", name)
    # The previews of the layer cache the provider listing in Valkey.
    invalidate_provider_listing_cache()
    logger.notice("The layer's LLM provider is set: %s %s.", provider, model)


def web_connector_config(url: str) -> ConnectorBase:
    """The connector the admin page's web form makes for a recursive scrape
    of `url`, with the default refresh."""
    return ConnectorBase(
        name=DOCS_CONNECTOR_NAME,
        source=DocumentSource.WEB,
        input_type=InputType.LOAD_STATE,
        connector_specific_config={
            "base_url": url,
            "web_connector_type": "recursive",
        },
        refresh_freq=DEFAULT_REFRESH_FREQ,
    )


def ensure_web_connector(db_session: Session, url: str) -> None:
    """Ensure exactly one web connector named DOCS_CONNECTOR_NAME, with its
    credential and its pair, public, as POST
    /admin/connector-with-mock-credential makes one. It is found by name: one
    that exists is left as it is.

    The layer has no users when it is built, so the credential and the pair
    have no owner, like Onyx's own DefaultCCPair. The pair starts SCHEDULED,
    and the beat's check for indexing starts its first attempt.
    """
    pair = fetch_cc_pair_by_name(db_session, DOCS_CONNECTOR_NAME)
    if pair is not None:
        stored_url = (pair.connector.connector_specific_config or {}).get("base_url")
        if stored_url != url:
            logger.warning(
                "The connector %r scrapes %s, not %s; it is left as it is.",
                DOCS_CONNECTOR_NAME,
                stored_url,
                url,
            )
        logger.notice("The layer's web connector is set: %s.", url)
        return

    connector_data = web_connector_config(url)
    validate_connector_config(
        connector_data.source, connector_data.connector_specific_config
    )

    # A start that stopped after the connector was made reuses it.
    connector_id = fetch_connector_id_by_name_and_source(
        db_session, DOCS_CONNECTOR_NAME, DocumentSource.WEB
    )
    if connector_id is None:
        connector_id = create_connector(
            db_session=db_session, connector_data=connector_data
        ).id
    create_unowned_public_cc_pair(
        db_session, connector_id, DocumentSource.WEB, DOCS_CONNECTOR_NAME
    )
    logger.notice("Created the layer's web connector %r.", DOCS_CONNECTOR_NAME)
    logger.notice("The layer's web connector is set: %s.", url)


def run_layer_setup(db_session: Session) -> None:
    """The steps that the environment turns on, after setup_onyx."""
    if HOLOS_LAYER_LLM_PROVIDER and HOLOS_LAYER_LLM_MODEL:
        ensure_llm_provider(
            db_session,
            HOLOS_LAYER_LLM_PROVIDER,
            HOLOS_LAYER_LLM_MODEL,
            HOLOS_LAYER_LLM_API_BASE,
            HOLOS_LAYER_LLM_API_KEY,
        )
    elif HOLOS_LAYER_LLM_PROVIDER or HOLOS_LAYER_LLM_MODEL:
        raise ValueError(
            "Set both HOLOS_LAYER_LLM_PROVIDER and HOLOS_LAYER_LLM_MODEL, or neither."
        )
    if HOLOS_LAYER_DOCS_URL:
        ensure_web_connector(db_session, HOLOS_LAYER_DOCS_URL)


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
    with get_session_with_current_tenant() as db_session:
        run_layer_setup(db_session)
    # The members' scoped users, once the schema and the bucket exist
    # (onyx.holos_layer_members). Off when the layer gives none.
    with get_session_with_current_tenant() as db_session:
        ensure_layer_members(db_session)
    # A member's sign-up, rolled back: if it fails, the layer build stops here.
    check_member_sign_up()
    # Last: the layer workflow deploys previews once it sees this line.
    logger.notice("The persistence layer's setup is done.")


if __name__ == "__main__":
    main()
