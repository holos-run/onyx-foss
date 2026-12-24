"""Tests for the PostgreSQL step of a Holos persistence layer's members: the
no-auth migration's trigger function runs with the owner's rights while it
exists, and a member's sign-up is checked and rolled back."""

import base64
import hashlib
import hmac
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from psycopg2.errors import LockNotAvailable
from sqlalchemy import pool
from sqlalchemy.exc import DBAPIError

from onyx import holos_layer_members
from onyx.db import holos_layer
from onyx.db.models import User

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


def test_member_engine_connects_as_the_member() -> None:
    engine = holos_layer.member_engine(_ROLE, "p@ss:w/rd")
    try:
        assert engine.url.username == _ROLE
        assert engine.url.password == "p@ss:w/rd"
        assert engine.url.drivername == "postgresql+psycopg2"
    finally:
        engine.dispose()


def test_member_engine_uses_the_apps_tls_settings() -> None:
    ssl_args = {"sslmode": "verify-full", "sslrootcert": "/tmp/postgres-ca.crt"}
    with (
        patch(
            "onyx.db.holos_layer.pg_ssl_psycopg2_connect_args", return_value=ssl_args
        ),
        patch("onyx.db.holos_layer.create_engine") as create_engine,
    ):
        holos_layer.member_engine(_ROLE, "secret")

    kwargs = create_engine.call_args.kwargs
    assert kwargs["connect_args"].items() >= ssl_args.items()
    assert kwargs["poolclass"] is pool.NullPool


def test_sign_up_inserts_a_user_and_rolls_back() -> None:
    session = MagicMock()
    with patch("onyx.db.holos_layer.Session") as session_cls:
        session_cls.return_value.__enter__.return_value = session
        holos_layer.create_user_and_roll_back(MagicMock())

    user = session.add.call_args.args[0]
    assert isinstance(user, User)
    assert user.email == f"holos-layer-check-{user.id}@invalid"
    assert user.is_active is True
    assert user.is_superuser is False
    assert user.is_verified is False
    assert [name for name, _, _ in session.mock_calls] == [
        "execute",
        "execute",
        "add",
        "flush",
        "rollback",
    ]
    assert _statements(session) == [
        "SET LOCAL lock_timeout = '2s'",
        'LOCK TABLE public."user" IN SHARE ROW EXCLUSIVE MODE NOWAIT',
    ]
    session.commit.assert_not_called()


def test_sign_up_rolls_back_on_a_database_error() -> None:
    session = MagicMock()
    session.flush.side_effect = DBAPIError("INSERT", {}, Exception("denied"))
    with (
        patch("onyx.db.holos_layer.Session") as session_cls,
        pytest.raises(DBAPIError),
    ):
        session_cls.return_value.__enter__.return_value = session
        holos_layer.create_user_and_roll_back(MagicMock())

    session.rollback.assert_called_once()
    session.commit.assert_not_called()


def _patch_member_credentials() -> tuple[Any, Any, Any]:
    return (
        patch(f"{_MOD}.configured", return_value=True),
        patch(f"{_MOD}.HOLOS_MEMBER_POSTGRES_USER", _ROLE),
        patch(f"{_MOD}.HOLOS_MEMBER_POSTGRES_PASSWORD", "secret"),
    )


def test_member_sign_up_check_passes_and_logs() -> None:
    configured, user, password = _patch_member_credentials()
    with (
        configured,
        user,
        password,
        patch(f"{_MOD}.member_engine") as member_engine,
        patch(f"{_MOD}.create_user_and_roll_back") as create,
        patch(f"{_MOD}.logger") as logger,
    ):
        holos_layer_members.check_member_sign_up()

    member_engine.assert_called_once_with(_ROLE, "secret")
    create.assert_called_once_with(member_engine.return_value)
    member_engine.return_value.dispose.assert_called_once()
    logger.notice.assert_called_once()
    assert logger.notice.call_args.args[1] == _ROLE


def test_member_sign_up_check_names_the_role_and_the_error() -> None:
    error = DBAPIError(
        "INSERT",
        {},
        Exception(
            'must be owner of table user\nCONTEXT:  SQL statement "DROP TRIGGER"'
        ),
    )
    configured, user, password = _patch_member_credentials()
    with (
        configured,
        user,
        password,
        patch(f"{_MOD}.member_engine") as member_engine,
        patch(f"{_MOD}.create_user_and_roll_back", side_effect=error),
        patch(f"{_MOD}.logger") as logger,
        pytest.raises(holos_layer_members.LayerMembersError) as raised,
    ):
        holos_layer_members.check_member_sign_up()

    assert str(raised.value) == (
        "A member of the layer (onyx_member) cannot create a user: "
        'must be owner of table user CONTEXT: SQL statement "DROP TRIGGER"'
    )
    member_engine.return_value.dispose.assert_called_once()
    logger.notice.assert_not_called()


def _lock_not_available() -> DBAPIError:
    return DBAPIError(
        "LOCK", {}, LockNotAvailable("canceling statement due to lock timeout")
    )


def test_member_sign_up_check_retries_a_busy_table() -> None:
    configured, user, password = _patch_member_credentials()
    with (
        configured,
        user,
        password,
        patch(f"{_MOD}.member_engine"),
        patch(
            f"{_MOD}.create_user_and_roll_back",
            side_effect=[_lock_not_available(), None],
        ) as create,
        patch(f"{_MOD}.time.sleep") as sleep,
        patch(f"{_MOD}.logger") as logger,
    ):
        holos_layer_members.check_member_sign_up()

    assert create.call_count == 2
    sleep.assert_called_once()
    logger.notice.assert_called_once()
    logger.warning.assert_not_called()


def test_member_sign_up_check_is_skipped_while_the_table_stays_busy() -> None:
    configured, user, password = _patch_member_credentials()
    with (
        configured,
        user,
        password,
        patch(f"{_MOD}.member_engine") as member_engine,
        patch(
            f"{_MOD}.create_user_and_roll_back",
            side_effect=_lock_not_available(),
        ) as create,
        patch(f"{_MOD}.time.sleep") as sleep,
        patch(f"{_MOD}.logger") as logger,
    ):
        holos_layer_members.check_member_sign_up()

    assert create.call_count == holos_layer_members.SIGN_UP_CHECK_ATTEMPTS
    assert sleep.call_count == holos_layer_members.SIGN_UP_CHECK_ATTEMPTS - 1
    member_engine.return_value.dispose.assert_called_once()
    logger.notice.assert_not_called()
    logger.warning.assert_called_once()
    assert "lock timeout" in logger.warning.call_args.args[1]


def test_member_sign_up_check_does_not_retry_other_errors() -> None:
    configured, user, password = _patch_member_credentials()
    with (
        configured,
        user,
        password,
        patch(f"{_MOD}.member_engine"),
        patch(
            f"{_MOD}.create_user_and_roll_back",
            side_effect=DBAPIError("INSERT", {}, Exception("permission denied")),
        ) as create,
        patch(f"{_MOD}.time.sleep") as sleep,
        pytest.raises(holos_layer_members.LayerMembersError),
    ):
        holos_layer_members.check_member_sign_up()

    create.assert_called_once()
    sleep.assert_not_called()


def test_member_sign_up_check_is_off_without_members() -> None:
    with (
        patch(f"{_MOD}.configured", return_value=False),
        patch(f"{_MOD}.member_engine") as member_engine,
        patch(f"{_MOD}.create_user_and_roll_back") as create,
    ):
        holos_layer_members.check_member_sign_up()

    member_engine.assert_not_called()
    create.assert_not_called()


_MEMBER_URL = "postgresql://member:m%40mber-secret@db.svc:5432/fly-db"


def test_member_sign_up_check_on_a_managed_postgres_uses_the_member_url() -> None:
    with (
        patch(f"{_MOD}.configured", return_value=True),
        patch(f"{_MOD}.managed_postgres", return_value=True),
        patch(f"{_MOD}.HOLOS_MEMBER_DATABASE_URL", _MEMBER_URL),
        patch(f"{_MOD}.member_engine") as member_engine,
        patch(f"{_MOD}.create_user_and_roll_back") as create,
        patch(f"{_MOD}.logger") as logger,
    ):
        holos_layer_members.check_member_sign_up()

    member_engine.assert_called_once_with("member", "m@mber-secret")
    create.assert_called_once_with(member_engine.return_value)
    assert logger.notice.call_args.args[1] == "member"


def test_member_sign_up_check_is_off_when_members_connect_as_the_owner() -> None:
    with (
        patch(f"{_MOD}.configured", return_value=True),
        patch(f"{_MOD}.managed_postgres", return_value=True),
        patch(f"{_MOD}.HOLOS_MEMBER_DATABASE_URL", None),
        patch(f"{_MOD}.member_engine") as member_engine,
        patch(f"{_MOD}.logger"),
    ):
        holos_layer_members.check_member_sign_up()

    member_engine.assert_not_called()


def test_member_sign_up_check_never_shows_the_member_url() -> None:
    url = "postgresql://member:m%40mber-secret@db.svc:5432/fly-db?sslnegotiation=x"
    with (
        patch(f"{_MOD}.configured", return_value=True),
        patch(f"{_MOD}.managed_postgres", return_value=True),
        patch(f"{_MOD}.HOLOS_MEMBER_DATABASE_URL", url),
        patch(f"{_MOD}.member_engine") as member_engine,
        pytest.raises(holos_layer_members.LayerMembersError) as raised,
    ):
        holos_layer_members.check_member_sign_up()

    assert "secret" not in str(raised.value)
    member_engine.assert_not_called()


# --- A layer on a managed Postgres (onyx-root-v2) ----------------------------


def test_writer_statements_take_back_setval_and_the_read_only_tables() -> None:
    assert holos_layer.writer_restrict_statements("writer") == [
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
        'REVOKE UPDATE ON ALL SEQUENCES IN SCHEMA public FROM "writer"',
        'REVOKE INSERT, UPDATE, DELETE ON TABLE public."alembic_version" FROM "writer"',
        'REVOKE INSERT, UPDATE, DELETE ON TABLE public."search_settings" FROM "writer"',
        'GRANT UPDATE ("id") ON TABLE public."search_settings" TO "writer"',
    ]


def test_restrict_writer_role_runs_the_statements_and_commits() -> None:
    db_session = MagicMock()

    holos_layer.restrict_writer_role(db_session, "writer")

    assert _statements(db_session) == holos_layer.writer_restrict_statements("writer")
    db_session.commit.assert_called_once()


def test_managed_postgres_step_runs_the_function_as_owner_then_restricts() -> None:
    db_session = MagicMock()
    calls = MagicMock()
    calls.as_owner.return_value = True
    with (
        patch(f"{_MOD}.run_no_auth_migration_as_owner", calls.as_owner),
        patch(f"{_MOD}.restrict_writer_role", calls.restrict),
        patch(f"{_MOD}.role_exists") as role_exists,
        patch(f"{_MOD}.grant_member_role") as grant,
    ):
        holos_layer_members.ensure_managed_postgres_member(db_session, "writer")

    assert [name for name, _, _ in calls.mock_calls if "." not in name] == [
        "as_owner",
        "restrict",
    ]
    calls.restrict.assert_called_once_with(db_session, "writer")
    role_exists.assert_not_called()
    grant.assert_not_called()


_OTHER_MEMBERS = {
    "HOLOS_MEMBER_S3_ACCESS_KEY_ID": "onyx-member",
    "HOLOS_MEMBER_S3_SECRET_ACCESS_KEY": "s3-secret",
    "HOLOS_MEMBER_OPENSEARCH_USERNAME": "onyx_member",
    "HOLOS_MEMBER_OPENSEARCH_PASSWORD": "os-secret",
}


def _patch_layer(
    database_url: str | None,
    postgres_user: str | None,
    postgres_password: str | None,
    **others: str | None,
) -> list[Any]:
    values = {
        "DATABASE_URL": database_url,
        "HOLOS_MEMBER_POSTGRES_USER": postgres_user,
        "HOLOS_MEMBER_POSTGRES_PASSWORD": postgres_password,
        "HOLOS_MEMBER_DATABASE_URL": _MEMBER_URL if database_url else None,
        **_OTHER_MEMBERS,
        **others,
    }
    return [patch(f"{_MOD}.{name}", value) for name, value in values.items()]


def _run_ensure_layer_members(patches: list[Any]) -> MagicMock:
    steps = MagicMock()
    with (
        patch(f"{_MOD}.ensure_postgres_member", steps.postgres),
        patch(f"{_MOD}.ensure_managed_postgres_member", steps.managed),
        patch(f"{_MOD}.ensure_s3_member", steps.s3),
        patch(f"{_MOD}.ensure_opensearch_member", steps.opensearch),
        patch(f"{_MOD}.logger"),
    ):
        for p in patches:
            p.start()
        try:
            holos_layer_members.ensure_layer_members(MagicMock())
        finally:
            for p in reversed(patches):
                p.stop()
    return steps


def _step_names(steps: MagicMock) -> list[str]:
    return [name for name, _, _ in steps.mock_calls if "." not in name]


def test_a_managed_postgres_layer_makes_no_postgres_user() -> None:
    steps = _run_ensure_layer_members(
        _patch_layer("postgresql://fly-user:pw@db:5432/fly-db", None, None)
    )

    assert _step_names(steps) == ["managed", "s3", "opensearch"]
    assert steps.managed.call_args.args[1] == "writer"
    steps.postgres.assert_not_called()
    steps.s3.assert_called_once_with("onyx-member", "s3-secret")
    steps.opensearch.assert_called_once_with("onyx_member", "os-secret")


def test_a_layer_of_the_first_kind_still_makes_the_postgres_user() -> None:
    steps = _run_ensure_layer_members(_patch_layer(None, _ROLE, "pg-secret"))

    assert _step_names(steps) == ["postgres", "s3", "opensearch"]
    assert steps.postgres.call_args.args[1] == _ROLE
    steps.managed.assert_not_called()


def test_a_layer_of_the_first_kind_needs_the_postgres_password() -> None:
    with pytest.raises(holos_layer_members.LayerMembersError) as raised:
        _run_ensure_layer_members(_patch_layer(None, _ROLE, None))

    assert "HOLOS_MEMBER_POSTGRES_PASSWORD" in str(raised.value)


def test_a_managed_postgres_layer_still_needs_the_other_members() -> None:
    with pytest.raises(holos_layer_members.LayerMembersError) as raised:
        _run_ensure_layer_members(
            _patch_layer(
                "postgresql://fly-user:pw@db:5432/fly-db",
                None,
                None,
                HOLOS_MEMBER_OPENSEARCH_PASSWORD=None,
            )
        )

    assert str(raised.value) == (
        "The layer sets some of its members' credentials but not "
        "HOLOS_MEMBER_OPENSEARCH_PASSWORD."
    )


def test_database_url_and_a_members_postgres_user_are_refused() -> None:
    with pytest.raises(holos_layer_members.LayerMembersError) as raised:
        _run_ensure_layer_members(
            _patch_layer("postgresql://fly-user:pw@db:5432/fly-db", _ROLE, "pg-secret")
        )

    assert "DATABASE_URL" in str(raised.value)


def test_a_managed_postgres_layer_without_a_member_url_scopes_s3_and_opensearch() -> (
    None
):
    steps = _run_ensure_layer_members(
        _patch_layer(
            "postgresql://fly-user:pw@db:5432/fly-db",
            None,
            None,
            HOLOS_MEMBER_DATABASE_URL=None,
        )
    )

    assert _step_names(steps) == ["managed", "s3", "opensearch"]


def test_members_may_lock_search_settings_rows_but_not_write_them() -> None:
    # SELECT ... FOR SHARE needs UPDATE on a column, and a table's REVOKE takes
    # its column grants back, so the grant on id comes after the REVOKE.
    for role, statements in (
        ("onyx_member", holos_layer.member_grant_statements("onyx_member")),
        ("writer", holos_layer.writer_restrict_statements("writer")),
    ):
        revoke = statements.index(
            f'REVOKE INSERT, UPDATE, DELETE ON TABLE public."search_settings" FROM "{role}"'
        )
        grant = statements.index(
            f'GRANT UPDATE ("id") ON TABLE public."search_settings" TO "{role}"'
        )
        assert revoke < grant


# --- The members' role that the owner makes (Holos API) ---------------------


def test_scram_verifier_answers_the_rfc_7677_exchange() -> None:
    # RFC 7677, section 3: the user's password is "pencil". The server checks
    # the client's proof with StoredKey alone, and signs with ServerKey.
    salt = base64.b64decode("W22ZaJ0SNY7soEsUEjb6gQ==")
    verifier = holos_layer.scram_sha256_verifier("pencil", salt=salt)
    method, rest = verifier.split("$", 1)
    params, keys = rest.split("$")
    iterations, salt_b64 = params.split(":")
    stored_key, server_key = (base64.b64decode(k) for k in keys.split(":"))
    assert (method, iterations, salt_b64) == (
        "SCRAM-SHA-256",
        "4096",
        "W22ZaJ0SNY7soEsUEjb6gQ==",
    )
    nonce = "rOprNGfwEbeRWgbNEkqO%hvYDpWUa2RaTCAfuxFIlj)hNlF$k0"
    auth_message = ",".join(
        (
            "n=user,r=rOprNGfwEbeRWgbNEkqO",
            f"r={nonce},s=W22ZaJ0SNY7soEsUEjb6gQ==,i=4096",
            f"c=biws,r={nonce}",
        )
    ).encode()
    proof = base64.b64decode("dHzbZapWIk4jUhN+Ute9ytag9zjfMHgsqmmiz7AndVQ=")
    signature = hmac.new(stored_key, auth_message, hashlib.sha256).digest()
    client_key = bytes(a ^ b for a, b in zip(proof, signature, strict=True))
    assert hashlib.sha256(client_key).digest() == stored_key
    assert (
        base64.b64encode(hmac.new(server_key, auth_message, hashlib.sha256).digest())
        == b"6rriTRBi23WpRR/wtup+mMhUZUn/dB5nLTJRsjl95G4="
    )


def test_member_role_statement_has_no_privilege_and_no_password() -> None:
    privileges = ("CREATEDB", "CREATEROLE", "REPLICATION", "BYPASSRLS")
    for create, verb in ((True, "CREATE ROLE"), (False, "ALTER ROLE")):
        statement = holos_layer.put_member_role_statement(_ROLE, "pw0123", create)
        assert statement.startswith(f'{verb} "onyx_member" WITH LOGIN NOINHERIT ')
        for word in privileges:
            if create:
                assert f"NO{word}" in statement
            else:
                # PostgreSQL refuses an owner without CREATEDB that names
                # CREATEDB or NOCREATEDB, so the ALTER names none of them.
                assert word not in statement
        assert "PASSWORD 'SCRAM-SHA-256$4096:" in statement
        assert "pw0123" not in statement


def test_put_member_role_binds_no_parameter_and_commits() -> None:
    db_session = MagicMock()
    holos_layer.put_member_role(db_session, _ROLE, "pw0123", create=True)

    clause = db_session.execute.call_args.args[0]
    assert clause._bindparams == {}
    assert "PASSWORD 'SCRAM-SHA-256$4096:" in clause.text.replace("\\:", ":")
    db_session.commit.assert_called_once()


@pytest.mark.parametrize(
    "createrole,exists,admin,expected",
    [
        # The Holos API: the owner makes the role, then sets its password.
        (True, False, False, "create"),
        (True, True, True, "alter"),
        # A role the owner did not make, or a platform that makes the role.
        (True, True, False, None),
        (False, False, False, None),
        (False, True, True, None),
    ],
)
def test_put_postgres_member_role(
    createrole: bool, exists: bool, admin: bool, expected: str | None
) -> None:
    db_session = MagicMock()
    with (
        patch(f"{_MOD}.can_create_roles", return_value=createrole),
        patch(f"{_MOD}.role_exists", return_value=exists),
        patch(f"{_MOD}.administers_role", return_value=admin),
        patch(f"{_MOD}.member_role_privileged", return_value=False),
        patch(f"{_MOD}.put_member_role") as put,
        patch(f"{_MOD}.logger"),
    ):
        done = holos_layer_members.put_postgres_member_role(db_session, _ROLE, "pw")

    assert done is (expected is not None)
    if expected is None:
        put.assert_not_called()
    else:
        put.assert_called_once_with(
            db_session, _ROLE, "pw", create=expected == "create"
        )


def test_put_postgres_member_role_refuses_a_privileged_role() -> None:
    db_session = MagicMock()
    with (
        patch(f"{_MOD}.can_create_roles", return_value=True),
        patch(f"{_MOD}.role_exists", return_value=True),
        patch(f"{_MOD}.administers_role", return_value=True),
        patch(f"{_MOD}.member_role_privileged", return_value=True),
        patch(f"{_MOD}.put_member_role") as put,
        pytest.raises(holos_layer_members.LayerMembersError, match="privilege"),
    ):
        holos_layer_members.put_postgres_member_role(db_session, _ROLE, "pw")
    put.assert_not_called()


def test_postgres_member_step_makes_the_role_before_the_grants() -> None:
    db_session = MagicMock()
    calls = MagicMock()
    calls.as_owner.return_value = False
    with (
        patch(f"{_MOD}.role_exists", return_value=True),
        patch(f"{_MOD}.connected_as", return_value=False),
        patch(f"{_MOD}.put_postgres_member_role", calls.put),
        patch(f"{_MOD}.grant_member_role", calls.grant),
        patch(f"{_MOD}.run_no_auth_migration_as_owner", calls.as_owner),
        patch(f"{_MOD}.logger"),
    ):
        holos_layer_members.ensure_postgres_member(db_session, _ROLE, "pw")

    assert [name for name, _, _ in calls.mock_calls if "." not in name] == [
        "put",
        "as_owner",
        "grant",
    ]
    calls.put.assert_called_once_with(db_session, _ROLE, "pw")


def test_postgres_member_step_refuses_the_members_own_connection() -> None:
    with (
        patch(f"{_MOD}.connected_as", return_value=True),
        patch(f"{_MOD}.put_postgres_member_role") as put,
        pytest.raises(holos_layer_members.LayerMembersError),
    ):
        holos_layer_members.ensure_postgres_member(MagicMock(), _ROLE, "pw")
    put.assert_not_called()


def test_a_holos_api_layer_gives_no_s3_member() -> None:
    steps = _run_ensure_layer_members(
        _patch_layer(
            None,
            _ROLE,
            "pg-secret",
            HOLOS_MEMBER_S3_ACCESS_KEY_ID=None,
            HOLOS_MEMBER_S3_SECRET_ACCESS_KEY=None,
        )
    )

    assert _step_names(steps) == ["postgres", "opensearch"]
    assert steps.postgres.call_args.args[1:] == (_ROLE, "pg-secret")


def test_half_an_s3_member_is_refused() -> None:
    with pytest.raises(holos_layer_members.LayerMembersError) as raised:
        _run_ensure_layer_members(
            _patch_layer(
                None, _ROLE, "pg-secret", HOLOS_MEMBER_S3_SECRET_ACCESS_KEY=None
            )
        )

    assert "HOLOS_MEMBER_S3_SECRET_ACCESS_KEY" in str(raised.value)


def test_a_managed_opensearch_user_is_not_made() -> None:
    steps = _run_ensure_layer_members(
        _patch_layer(
            None,
            _ROLE,
            "pg-secret",
            HOLOS_MEMBER_S3_ACCESS_KEY_ID=None,
            HOLOS_MEMBER_S3_SECRET_ACCESS_KEY=None,
        )
        + [patch(f"{_MOD}.HOLOS_MEMBER_OPENSEARCH_MANAGED", True)]
    )

    assert _step_names(steps) == ["postgres"]
