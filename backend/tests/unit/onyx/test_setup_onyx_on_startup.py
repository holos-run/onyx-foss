"""Tests for `setup_onyx_on_startup`, which the api server calls at start and
which SKIP_SETUP_ONYX_ON_STARTUP turns off."""

import importlib
import os
from collections.abc import Iterator
from unittest.mock import MagicMock, patch

import pytest

import onyx.configs.app_configs as app_configs
from onyx.setup import setup_onyx_on_startup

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
    ):
        setup_onyx_on_startup(db_session, "public")

    setup_onyx.assert_not_called()
    db_session.assert_not_called()
