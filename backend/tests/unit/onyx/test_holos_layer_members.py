"""Tests for the PostgreSQL step of a Holos persistence layer's members: the
no-auth migration's trigger function runs with the owner's rights while it
exists."""

from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from onyx import holos_layer_members
from onyx.db import holos_layer

_MOD = "onyx.holos_layer_members"
_ROLE = "onyx_member"


def _session_with_function(row: Any) -> MagicMock:
    db_session = MagicMock()
    db_session.execute.return_value.first.return_value = row
    return db_session


_PINNED = ["search_path=public, pg_temp"]


def _function_row(
    prosecdef: bool, proconfig: list[str] | None, public_execute: bool
) -> MagicMock:
    row = MagicMock()
    row.prosecdef = prosecdef
    row.proconfig = proconfig
    row.public_execute = public_execute
    return row


def _statements(db_session: MagicMock) -> list[str]:
    return [str(call.args[0]) for call in db_session.execute.call_args_list]


def test_statements_run_the_function_as_owner_and_revoke_execute() -> None:
    assert holos_layer.no_auth_migration_statements() == [
        "ALTER FUNCTION public.migrate_no_auth_data_to_user() "
        "SECURITY DEFINER SET search_path = public, pg_temp",
        "REVOKE EXECUTE ON FUNCTION public.migrate_no_auth_data_to_user() FROM PUBLIC",
    ]


@pytest.mark.parametrize(
    ("prosecdef", "proconfig", "public_execute"),
    [
        # As the migration makes it.
        (False, None, True),
        # SECURITY DEFINER, but another search_path.
        (True, ["search_path=public"], False),
        # The ALTER has taken effect, the REVOKE has not.
        (True, _PINNED, True),
        # The REVOKE has taken effect, the ALTER has not.
        (False, None, False),
    ],
)
def test_function_not_yet_as_owner_is_changed(
    prosecdef: bool, proconfig: list[str] | None, public_execute: bool
) -> None:
    db_session = _session_with_function(
        _function_row(prosecdef, proconfig, public_execute)
    )

    assert holos_layer.run_no_auth_migration_as_owner(db_session) is True

    statements = _statements(db_session)
    assert "to_regprocedure" in statements[0]
    assert statements[1:] == holos_layer.no_auth_migration_statements()
    db_session.commit.assert_called_once()


def test_absent_function_is_left_alone() -> None:
    db_session = _session_with_function(None)

    assert holos_layer.run_no_auth_migration_as_owner(db_session) is False

    statements = _statements(db_session)
    assert len(statements) == 1
    assert "to_regprocedure" in statements[0]
    db_session.commit.assert_not_called()


def test_function_already_as_owner_is_left_alone() -> None:
    db_session = _session_with_function(_function_row(True, _PINNED, False))

    assert holos_layer.run_no_auth_migration_as_owner(db_session) is False

    assert len(_statements(db_session)) == 1
    db_session.commit.assert_not_called()


def test_postgres_member_step_changes_the_function_before_the_grants() -> None:
    db_session = MagicMock()
    calls = MagicMock()
    calls.as_owner.return_value = True
    with (
        patch(f"{_MOD}.role_exists", return_value=True),
        patch(f"{_MOD}.connected_as", return_value=False),
        patch(f"{_MOD}.grant_member_role", calls.grant),
        patch(f"{_MOD}.run_no_auth_migration_as_owner", calls.as_owner),
    ):
        holos_layer_members.ensure_postgres_member(db_session, _ROLE)

    assert [name for name, _, _ in calls.mock_calls if "." not in name] == [
        "as_owner",
        "grant",
    ]


def test_postgres_member_step_runs_the_function_as_owner() -> None:
    db_session = MagicMock()
    with (
        patch(f"{_MOD}.role_exists", return_value=True),
        patch(f"{_MOD}.connected_as", return_value=False),
        patch(f"{_MOD}.grant_member_role") as grant,
        patch(f"{_MOD}.run_no_auth_migration_as_owner", return_value=True) as as_owner,
        patch(f"{_MOD}.logger") as logger,
    ):
        holos_layer_members.ensure_postgres_member(db_session, _ROLE)

    grant.assert_called_once_with(db_session, _ROLE)
    as_owner.assert_called_once_with(db_session)
    assert logger.notice.call_count == 2


def test_postgres_member_step_logs_nothing_when_unchanged() -> None:
    db_session = MagicMock()
    with (
        patch(f"{_MOD}.role_exists", return_value=True),
        patch(f"{_MOD}.connected_as", return_value=False),
        patch(f"{_MOD}.grant_member_role"),
        patch(f"{_MOD}.run_no_auth_migration_as_owner", return_value=False) as as_owner,
        patch(f"{_MOD}.logger") as logger,
    ):
        holos_layer_members.ensure_postgres_member(db_session, _ROLE)

    as_owner.assert_called_once_with(db_session)
    assert logger.notice.call_count == 1
