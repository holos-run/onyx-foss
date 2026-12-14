"""Tests for `setup_onyx_on_startup`, which the api server calls at start and
which SKIP_SETUP_ONYX_ON_STARTUP turns off, and for the background warm-up of
the embedding model that runs in its place."""

import importlib
import os
from collections.abc import Iterator
from contextlib import ExitStack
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
    warm.assert_called_once_with()
    db_session.assert_not_called()


_GATES = {
    "DISABLE_VECTOR_DB": False,
    "LOCAL_EMBEDDING_MODEL_STARTUP_TIMEOUT": 600,
    "MULTI_TENANT": False,
    "INTEGRATION_TESTS_MODE": False,
    "DISABLE_MODEL_SERVER": False,
}


def _warm(get_settings: MagicMock, wait: MagicMock, **gates: bool | int) -> MagicMock:
    """Run the warm-up with its thread's work run inline, and return the mock
    of the thread start."""
    with (
        ExitStack() as stack,
        patch("onyx.setup.get_session_with_current_tenant"),
        patch("onyx.setup.get_current_search_settings", get_settings),
        patch("onyx.setup.wait_for_local_embedding_model", wait),
        patch(
            "onyx.setup.start_thread_future",
            side_effect=lambda operation, name: operation(),  # noqa: ARG005
        ) as start,
    ):
        for name, value in {**_GATES, **gates}.items():
            stack.enter_context(patch(f"onyx.setup.{name}", value))
        warm_local_embedding_model_in_background()
    return start


def _settings(provider_type: str | None) -> MagicMock:
    return MagicMock(
        return_value=MagicMock(provider_type=provider_type, model_name="m")
    )


def test_warms_self_hosted_model_in_a_thread() -> None:
    get_settings = _settings(None)
    wait = MagicMock()
    start = _warm(get_settings, wait)

    start.assert_called_once()
    wait.assert_called_once_with(get_settings.return_value, timeout=300)


def test_warm_up_obeys_a_shorter_startup_timeout() -> None:
    wait = MagicMock()
    _warm(_settings(None), wait, LOCAL_EMBEDDING_MODEL_STARTUP_TIMEOUT=60)

    assert wait.call_args.kwargs["timeout"] == 60


def test_warm_up_failure_does_not_raise() -> None:
    wait = MagicMock(side_effect=RuntimeError("model server is down"))
    _warm(_settings(None), wait)

    wait.assert_called_once()


def test_search_settings_read_failure_does_not_raise() -> None:
    get_settings = MagicMock(side_effect=RuntimeError("database is down"))
    wait = MagicMock()
    _warm(get_settings, wait)

    get_settings.assert_called_once()
    wait.assert_not_called()


def test_does_not_warm_a_hosted_model() -> None:
    wait = MagicMock()
    _warm(_settings("openai"), wait)

    wait.assert_not_called()


@pytest.mark.parametrize(
    "gate",
    [
        {"DISABLE_VECTOR_DB": True},
        {"MULTI_TENANT": True},
        {"INTEGRATION_TESTS_MODE": True},
        {"DISABLE_MODEL_SERVER": True},
        {"LOCAL_EMBEDDING_MODEL_STARTUP_TIMEOUT": 0},
    ],
)
def test_does_not_warm_when_switched_off(gate: dict[str, bool | int]) -> None:
    get_settings = _settings(None)
    start = _warm(get_settings, MagicMock(), **gate)

    start.assert_not_called()
    get_settings.assert_not_called()
