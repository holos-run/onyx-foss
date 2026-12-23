"""Tests for the steps of a Holos persistence layer's setup that the
environment turns on: the LLM provider and the docs' web connector, and the
order of the setup's steps."""

from unittest.mock import MagicMock, patch

import pytest

from onyx import holos_layer_setup
from onyx.configs.constants import DocumentSource
from onyx.connectors.models import InputType
from onyx.db.enums import LLMModelFlowType
from onyx.server.manage.llm.models import LLMProviderUpsertRequest

_MOD = "onyx.holos_layer_setup"
_MODEL = "claude-haiku-5-5"
_URL = "https://holos.run/docs/"


def _existing_provider(provider: str, models: list[str]) -> MagicMock:
    existing = MagicMock()
    existing.id = 7
    existing.provider = provider
    configs = []
    for name in models:
        config = MagicMock()
        config.name = name
        configs.append(config)
    existing.model_configurations = configs
    return existing


def test_provider_name() -> None:
    assert holos_layer_setup.llm_provider_name("anthropic") == "Anthropic"


def test_creates_provider_with_placeholder_key_and_default() -> None:
    db_session = MagicMock()
    with (
        patch(f"{_MOD}.fetch_existing_llm_provider", return_value=None),
        patch(f"{_MOD}.upsert_llm_provider") as upsert,
        patch(f"{_MOD}.update_default_model") as update_default,
        patch(f"{_MOD}.invalidate_provider_listing_cache") as invalidate,
        patch(
            f"{_MOD}.fetch_latest_models_for_provider",
            return_value=["claude-opus-5-5", _MODEL],
        ),
    ):
        upsert.return_value.id = 3
        holos_layer_setup.ensure_llm_provider(db_session, "anthropic", _MODEL)

    request: LLMProviderUpsertRequest = upsert.call_args.kwargs[
        "llm_provider_upsert_request"
    ]
    assert request.id is None
    assert request.name == "Anthropic"
    assert request.provider == "anthropic"
    assert request.api_key == "placeholder"
    assert request.api_key_changed is True
    assert request.is_public is True
    assert request.is_auto_mode is True
    visible = {mc.name for mc in request.model_configurations if mc.is_visible}
    assert _MODEL in visible
    assert request.api_base is None
    update_default.assert_called_once_with(
        db_session=db_session,
        provider_id=3,
        model=_MODEL,
        flow_type=LLMModelFlowType.CHAT,
    )
    invalidate.assert_called_once()


def test_existing_provider_keeps_its_key_and_gets_the_default() -> None:
    db_session = MagicMock()
    existing = _existing_provider("anthropic", [_MODEL])
    with (
        patch(f"{_MOD}.fetch_existing_llm_provider", return_value=existing),
        patch(f"{_MOD}.upsert_llm_provider") as upsert,
        patch(f"{_MOD}.insert_new_model_configuration__no_commit") as insert,
        patch(f"{_MOD}.update_default_model") as update_default,
        patch(f"{_MOD}.invalidate_provider_listing_cache"),
    ):
        holos_layer_setup.ensure_llm_provider(db_session, "anthropic", _MODEL)

    upsert.assert_not_called()
    insert.assert_not_called()
    update_default.assert_called_once_with(
        db_session=db_session,
        provider_id=7,
        model=_MODEL,
        flow_type=LLMModelFlowType.CHAT,
    )


def test_existing_provider_without_the_model_gets_it() -> None:
    db_session = MagicMock()
    existing = _existing_provider("anthropic", ["claude-opus-5-5"])
    with (
        patch(f"{_MOD}.fetch_existing_llm_provider", return_value=existing),
        patch(f"{_MOD}.upsert_llm_provider") as upsert,
        patch(f"{_MOD}.insert_new_model_configuration__no_commit") as insert,
        patch(f"{_MOD}.update_default_model") as update_default,
        patch(f"{_MOD}.invalidate_provider_listing_cache"),
    ):
        holos_layer_setup.ensure_llm_provider(db_session, "anthropic", _MODEL)

    upsert.assert_not_called()
    insert.assert_called_once()
    assert insert.call_args.kwargs["model_name"] == _MODEL
    assert insert.call_args.kwargs["is_visible"] is True
    update_default.assert_called_once()


def test_existing_provider_of_another_type_is_refused() -> None:
    existing = _existing_provider("openai", [_MODEL])
    with (
        patch(f"{_MOD}.fetch_existing_llm_provider", return_value=existing),
        patch(f"{_MOD}.update_default_model") as update_default,
        pytest.raises(ValueError),
    ):
        holos_layer_setup.ensure_llm_provider(MagicMock(), "anthropic", _MODEL)
    update_default.assert_not_called()


def test_a_provider_at_a_gateway_offers_the_one_model() -> None:
    with (
        patch(f"{_MOD}.fetch_existing_llm_provider", return_value=None),
        patch(f"{_MOD}.upsert_llm_provider") as upsert,
        patch(f"{_MOD}.update_default_model"),
        patch(f"{_MOD}.invalidate_provider_listing_cache"),
        patch(f"{_MOD}.fetch_latest_models_for_provider") as fetch_models,
    ):
        holos_layer_setup.ensure_llm_provider(
            MagicMock(), "anthropic", _MODEL, "http://models.example.com", "the-key"
        )

    request: LLMProviderUpsertRequest = upsert.call_args.kwargs[
        "llm_provider_upsert_request"
    ]
    assert request.api_base == "http://models.example.com"
    assert request.api_key == "the-key"
    assert request.is_auto_mode is False
    assert [(mc.name, mc.is_visible) for mc in request.model_configurations] == [
        (_MODEL, True)
    ]
    fetch_models.assert_not_called()


def test_an_existing_provider_moves_to_the_gateways_address() -> None:
    existing = _existing_provider("anthropic", [_MODEL])
    existing.api_base = "http://old.example.com"
    existing.is_auto_mode = True
    with (
        patch(f"{_MOD}.fetch_existing_llm_provider", return_value=existing),
        patch(f"{_MOD}.upsert_llm_provider") as upsert,
        patch(f"{_MOD}.update_default_model"),
        patch(f"{_MOD}.invalidate_provider_listing_cache"),
    ):
        holos_layer_setup.ensure_llm_provider(
            MagicMock(), "anthropic", _MODEL, "http://models.example.com", "the-key"
        )

    upsert.assert_not_called()
    assert existing.api_base == "http://models.example.com"
    assert existing.api_key == "the-key"
    assert existing.is_auto_mode is False


def test_web_connector_config_is_a_recursive_scrape() -> None:
    config = holos_layer_setup.web_connector_config(_URL)
    assert config.name == "holos.run docs"
    assert config.source == DocumentSource.WEB
    assert config.input_type == InputType.LOAD_STATE
    assert config.connector_specific_config == {
        "base_url": _URL,
        "web_connector_type": "recursive",
    }


def test_creates_web_connector_and_pair() -> None:
    db_session = MagicMock()
    with (
        patch(f"{_MOD}.fetch_cc_pair_by_name", return_value=None),
        patch(f"{_MOD}.fetch_connector_id_by_name_and_source", return_value=None),
        patch(f"{_MOD}.create_connector") as create_connector,
        patch(f"{_MOD}.create_unowned_public_cc_pair") as create_pair,
    ):
        create_connector.return_value.id = 11
        holos_layer_setup.ensure_web_connector(db_session, _URL)

    create_connector.assert_called_once()
    create_pair.assert_called_once_with(
        db_session, 11, DocumentSource.WEB, "holos.run docs"
    )


def test_reuses_a_connector_left_without_a_pair() -> None:
    db_session = MagicMock()
    with (
        patch(f"{_MOD}.fetch_cc_pair_by_name", return_value=None),
        patch(f"{_MOD}.fetch_connector_id_by_name_and_source", return_value=12),
        patch(f"{_MOD}.create_connector") as create_connector,
        patch(f"{_MOD}.create_unowned_public_cc_pair") as create_pair,
    ):
        holos_layer_setup.ensure_web_connector(db_session, _URL)

    create_connector.assert_not_called()
    create_pair.assert_called_once_with(
        db_session, 12, DocumentSource.WEB, "holos.run docs"
    )


def test_existing_pair_is_left_alone() -> None:
    pair = MagicMock()
    pair.connector.connector_specific_config = {"base_url": _URL}
    with (
        patch(f"{_MOD}.fetch_cc_pair_by_name", return_value=pair),
        patch(f"{_MOD}.create_connector") as create_connector,
        patch(f"{_MOD}.create_unowned_public_cc_pair") as create_pair,
    ):
        holos_layer_setup.ensure_web_connector(MagicMock(), _URL)

    create_connector.assert_not_called()
    create_pair.assert_not_called()


@pytest.mark.parametrize(
    ("provider", "model", "docs_url", "llm_calls", "docs_calls"),
    [
        (None, None, None, 0, 0),
        ("anthropic", _MODEL, None, 1, 0),
        (None, None, _URL, 0, 1),
        ("anthropic", _MODEL, _URL, 1, 1),
    ],
)
def test_each_step_is_off_when_unset(
    provider: str | None,
    model: str | None,
    docs_url: str | None,
    llm_calls: int,
    docs_calls: int,
) -> None:
    with (
        patch(f"{_MOD}.HOLOS_LAYER_LLM_PROVIDER", provider),
        patch(f"{_MOD}.HOLOS_LAYER_LLM_MODEL", model),
        patch(f"{_MOD}.HOLOS_LAYER_DOCS_URL", docs_url),
        patch(f"{_MOD}.ensure_llm_provider") as ensure_llm,
        patch(f"{_MOD}.ensure_web_connector") as ensure_web,
    ):
        holos_layer_setup.run_layer_setup(MagicMock())

    assert ensure_llm.call_count == llm_calls
    assert ensure_web.call_count == docs_calls


def test_half_an_llm_config_is_refused() -> None:
    with (
        patch(f"{_MOD}.HOLOS_LAYER_LLM_PROVIDER", "anthropic"),
        patch(f"{_MOD}.HOLOS_LAYER_LLM_MODEL", None),
        patch(f"{_MOD}.HOLOS_LAYER_DOCS_URL", None),
        pytest.raises(ValueError),
    ):
        holos_layer_setup.run_layer_setup(MagicMock())


def test_main_checks_a_members_sign_up_after_the_members_step() -> None:
    calls = MagicMock()
    with (
        patch(f"{_MOD}.SqlEngine"),
        patch(f"{_MOD}.get_session_with_current_tenant"),
        patch(f"{_MOD}.setup_onyx"),
        patch(f"{_MOD}.get_default_file_store"),
        patch(f"{_MOD}.run_layer_setup"),
        patch(f"{_MOD}.ensure_layer_members", calls.members),
        patch(f"{_MOD}.check_member_sign_up", calls.sign_up),
        patch(f"{_MOD}.logger", calls.logger),
    ):
        holos_layer_setup.main()

    assert [name for name, _, _ in calls.mock_calls] == [
        "members",
        "sign_up",
        "logger.notice",
    ]
    assert calls.logger.notice.call_args.args[0] == (
        "The persistence layer's setup is done."
    )


def test_a_failed_sign_up_check_stops_the_setup() -> None:
    with (
        patch(f"{_MOD}.SqlEngine"),
        patch(f"{_MOD}.get_session_with_current_tenant"),
        patch(f"{_MOD}.setup_onyx"),
        patch(f"{_MOD}.get_default_file_store"),
        patch(f"{_MOD}.run_layer_setup"),
        patch(f"{_MOD}.ensure_layer_members"),
        patch(
            f"{_MOD}.check_member_sign_up",
            side_effect=RuntimeError("A member of the layer cannot create a user"),
        ),
        patch(f"{_MOD}.logger") as logger,
        pytest.raises(RuntimeError),
    ):
        holos_layer_setup.main()

    logger.notice.assert_not_called()
