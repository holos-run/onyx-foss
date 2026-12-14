"""Tests for `setup_onyx_on_startup`, which the api server calls at start and
which SKIP_SETUP_ONYX_ON_STARTUP turns off, and for the background warm-up of
the embedding model that runs in its place."""

import importlib
import os
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest

import onyx.configs.app_configs as app_configs
from onyx.setup import setup_onyx_on_startup, warm_local_embedding_model_in_background

_ENV = "SKIP_SETUP_ONYX_ON_STARTUP"


@pytest.fixture
def _reload_app_configs() -> Iterator[None]:
    """Reload app_configs after the test so its env-bound constants go back to
    the session's environment."""
    yield
    importlib.reload(app_configs)


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, False), ("", False), ("false", False), ("true", True), ("TRUE", True)],
)
def test_env_parses(
    value: str | None, expected: bool, _reload_app_configs: None
) -> None:
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop(_ENV, None)
        if value is not None:
            os.environ[_ENV] = value
        assert importlib.reload(app_configs).SKIP_SETUP_ONYX_ON_STARTUP is expected


def test_runs_setup_onyx_by_default() -> None:
    db_session = MagicMock()
    with (
        patch("onyx.setup.SKIP_SETUP_ONYX_ON_STARTUP", False),
        patch("onyx.setup.setup_onyx") as setup_onyx,
    ):
        setup_onyx_on_startup(db_session, "public")

    setup_onyx.assert_called_once_with(db_session, "public")


def test_skips_setup_onyx_when_set() -> None:
    db_session = MagicMock()
    with (
        patch("onyx.setup.SKIP_SETUP_ONYX_ON_STARTUP", True),
        patch("onyx.setup.setup_onyx") as setup_onyx,
        patch("onyx.setup.warm_local_embedding_model_in_background") as warm,
    ):
        setup_onyx_on_startup(db_session, "public")

    setup_onyx.assert_not_called()
    warm.assert_called_once_with(db_session)
    db_session.assert_not_called()


def _warm(provider_type: str | None, wait: MagicMock) -> MagicMock:
    """Run the warm-up for search settings with provider_type, with the start
    of its thread replaced by a call that runs the thread's work inline."""
    search_settings = MagicMock(provider_type=provider_type, model_name="m")
    with (
        patch("onyx.setup.DISABLE_VECTOR_DB", False),
        patch("onyx.setup.LOCAL_EMBEDDING_MODEL_STARTUP_TIMEOUT", 60),
        patch("onyx.setup.MULTI_TENANT", False),
        patch("onyx.setup.INTEGRATION_TESTS_MODE", False),
        patch("onyx.setup.DISABLE_MODEL_SERVER", False),
        patch("onyx.setup.get_current_search_settings", return_value=search_settings),
        patch("onyx.setup.wait_for_local_embedding_model", wait),
        patch(
            "onyx.setup.start_thread_future",
            side_effect=lambda operation, name: operation(),  # noqa: ARG005
        ) as start,
    ):
        warm_local_embedding_model_in_background(MagicMock())
    return start


def test_warms_self_hosted_model_in_a_thread() -> None:
    wait = MagicMock()
    start = _warm(None, wait)

    start.assert_called_once()
    wait.assert_called_once()


def test_warm_up_failure_does_not_raise() -> None:
    wait = MagicMock(side_effect=RuntimeError("model server is down"))
    _warm(None, wait)

    wait.assert_called_once()


def test_does_not_warm_a_hosted_model() -> None:
    wait = MagicMock()
    start = _warm("openai", wait)

    start.assert_not_called()
    wait.assert_not_called()


def test_does_not_warm_without_a_model_server() -> None:
    with (
        patch("onyx.setup.DISABLE_MODEL_SERVER", True),
        patch("onyx.setup.get_current_search_settings") as get_settings,
        patch("onyx.setup.start_thread_future") as start,
    ):
        warm_local_embedding_model_in_background(MagicMock())

    get_settings.assert_not_called()
    start.assert_not_called()
