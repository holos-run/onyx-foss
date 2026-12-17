"""Database operations of a Holos persistence layer's setup and watch
(onyx.holos_layer_setup, onyx.holos_layer_members, onyx.holos_layer_watch)."""

import base64
import hashlib
import hmac
import os
from urllib.parse import quote
from uuid import uuid4

from psycopg2.errors import LockNotAvailable
from sqlalchemy import create_engine, pool, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from onyx.configs.constants import DocumentSource
from onyx.connectors.credential_families import to_stored_credential_json
from onyx.db.engine.pg_ssl import pg_ssl_psycopg2_connect_args
from onyx.db.engine.sql_engine import (
    SYNC_DB_API,
    build_connection_string,
    psycopg2_keepalive_connect_args,
)
from onyx.db.enums import (
    AccessType,
    AccountType,
    ConnectorCredentialPairStatus,
    ProcessingMode,
)
from onyx.db.models import Connector, ConnectorCredentialPair, Credential, User


def fetch_cc_pair_by_name(
    db_session: Session, name: str
) -> ConnectorCredentialPair | None:
    """The first pair of that name, by id."""
    return db_session.scalars(
        select(ConnectorCredentialPair)
        .where(ConnectorCredentialPair.name == name)
        .order_by(ConnectorCredentialPair.id)
        .limit(1)
    ).first()


def fetch_connector_id_by_name_and_source(
    db_session: Session, name: str, source: DocumentSource
) -> int | None:
    return db_session.scalars(
        select(Connector.id)
        .where(Connector.name == name, Connector.source == source)
        .order_by(Connector.id)
        .limit(1)
    ).first()


def create_unowned_public_cc_pair(
    db_session: Session,
    connector_id: int,
    source: DocumentSource,
    name: str,
) -> int:
    """Pair the connector with a new empty credential, public and SCHEDULED,
    as POST /admin/connector-with-mock-credential does, but with no owner: a
    layer has no users when it is built. Onyx's own DefaultCCPair has no owner
    either. Returns the pair's id."""
    credential = Credential(
        credential_json=to_stored_credential_json(source, {}, None),
        user_id=None,
        admin_public=True,
        source=source,
    )
    db_session.add(credential)
    db_session.flush()

    pair = ConnectorCredentialPair(
        creator_id=None,
        connector_id=connector_id,
        credential_id=credential.id,
        name=name,
        status=ConnectorCredentialPairStatus.SCHEDULED,
        access_type=AccessType.PUBLIC,
        processing_mode=ProcessingMode.REGULAR,
    )
    db_session.add(pair)
    db_session.commit()
    return pair.id


def role_exists(db_session: Session, role: str) -> bool:
    return bool(
        db_session.execute(
            text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}
        ).scalar()
    )


def can_create_roles(db_session: Session) -> bool:
    """Whether the session's user may make roles: the owner of a Holos API
    layer's Postgres has CREATEROLE, so the layer's setup makes its members'
    role; a platform that makes the role itself gives the owner none."""
    return bool(
        db_session.execute(
            text("SELECT rolcreaterole FROM pg_roles WHERE rolname = current_user")
        ).scalar()
    )


def administers_role(db_session: Session, role: str) -> bool:
    """Whether the session's user holds ADMIN OPTION on role, as the user that
    made it does on PostgreSQL 16 and later."""
    return bool(
        db_session.execute(
            text("SELECT pg_has_role(current_user, :r, 'MEMBER WITH ADMIN OPTION')"),
            {"r": role},
        ).scalar()
    )


# The iterations of a SCRAM-SHA-256 verifier, PostgreSQL's default.
SCRAM_ITERATIONS = 4096


def scram_sha256_verifier(
    password: str, salt: bytes | None = None, iterations: int = SCRAM_ITERATIONS
) -> str:
    """The SCRAM-SHA-256 verifier of password, as PostgreSQL stores it
    (RFC 5803), so that the password itself never reaches the server's
    statement, its log or pg_stat_activity. The layer's generated passwords
    are letters and digits, which SASLprep leaves as they are."""
    salt = salt if salt is not None else os.urandom(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    client_key = hmac.new(salted, b"Client Key", hashlib.sha256).digest()
    stored_key = hashlib.sha256(client_key).digest()
    server_key = hmac.new(salted, b"Server Key", hashlib.sha256).digest()

    def b64(b: bytes) -> str:
        return base64.b64encode(b).decode()

    return f"SCRAM-SHA-256${iterations}:{b64(salt)}${b64(stored_key)}:{b64(server_key)}"


def put_member_role_statement(role: str, password: str, create: bool) -> str:
    """CREATE the members' login role with no privilege of its own: no
    CREATEDB, CREATEROLE, REPLICATION or BYPASSRLS, and NOINHERIT. Or ALTER it
    to set its password again: PostgreSQL refuses an owner without CREATEDB
    that names CREATEDB or NOCREATEDB, so the ALTER names only LOGIN, NOINHERIT
    and the password, and member_role_privileged checks the rest. The grants
    of member_grant_statements follow. The verifier holds only base64's
    characters, '$' and ':', so it is a safe literal."""
    verifier = scram_sha256_verifier(password)
    if not create:
        return (
            f"ALTER ROLE {_quote_ident(role)} WITH LOGIN NOINHERIT "
            f"PASSWORD '{verifier}'"
        )
    return (
        f"CREATE ROLE {_quote_ident(role)} WITH LOGIN NOINHERIT NOCREATEDB "
        f"NOCREATEROLE NOREPLICATION NOBYPASSRLS "
        f"PASSWORD '{verifier}'"
    )


def member_role_privileged(db_session: Session, role: str) -> bool:
    """Whether role has a privilege a member's role must not have: CREATEDB,
    CREATEROLE, REPLICATION, BYPASSRLS or SUPERUSER."""
    return bool(
        db_session.execute(
            text(
                "SELECT rolcreatedb OR rolcreaterole OR rolreplication "
                "OR rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = :r"
            ),
            {"r": role},
        ).scalar()
    )


def put_member_role(
    db_session: Session, role: str, password: str, create: bool
) -> None:
    """Run put_member_role_statement as the session's user, the owner. The
    verifier's colons are escaped, since text() reads :name as a bind
    parameter."""
    statement = put_member_role_statement(role, password, create)
    db_session.execute(text(statement.replace(":", "\\:")))
    db_session.commit()


def connected_as(db_session: Session, role: str) -> bool:
    return bool(
        db_session.execute(text("SELECT current_user = :r"), {"r": role}).scalar()
    )


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


# The tables a member reads alone. alembic_version is the layer's schema
# revision. search_settings names the indexes the layer's background creates,
# swaps and reclaims: a member that wrote it could steer the background into
# dropping an index.
MEMBER_READ_ONLY_TABLES = ("alembic_version", "search_settings")

# The columns of MEMBER_READ_ONLY_TABLES a member may update, so that it may
# lock their rows: PostgreSQL takes SELECT ... FOR SHARE, which the indexing
# pipeline runs on search_settings (lock_search_settings_for_share), only
# from a role with UPDATE on a column of the table. id is the primary key,
# which the tables that name a search setting reference, so the grant moves
# no setting.
MEMBER_LOCK_COLUMNS = {"search_settings": "id"}


def _read_only_statements(r: str) -> list[str]:
    """Take back the writes to MEMBER_READ_ONLY_TABLES from the quoted role
    r, then give back UPDATE on their MEMBER_LOCK_COLUMNS: a table's REVOKE
    takes back its column grants too."""
    return [
        f"REVOKE INSERT, UPDATE, DELETE ON TABLE public.{_quote_ident(t)} FROM {r}"
        for t in MEMBER_READ_ONLY_TABLES
    ] + [
        f"GRANT UPDATE ({_quote_ident(c)}) ON TABLE public.{_quote_ident(t)} TO {r}"
        for t, c in MEMBER_LOCK_COLUMNS.items()
    ]


def member_grant_statements(role: str) -> list[str]:
    """The statements, run as the schema's owner, that give `role` DML on
    the tables of the public schema, now and for those the owner makes later,
    and nothing more: no CREATE on the schema; no TRUNCATE, REFERENCES or
    TRIGGER; no setval on a sequence; and only SELECT on
    MEMBER_READ_ONLY_TABLES, with UPDATE on their MEMBER_LOCK_COLUMNS alone."""
    r = _quote_ident(role)
    return [
        # PostgreSQL 15 and later already refuse PUBLIC this; say it anyway.
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
        f"GRANT USAGE ON SCHEMA public TO {r}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {r}",
        # USAGE gives nextval and currval; UPDATE, which gives setval, is
        # revoked in case an earlier version of this list granted it.
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {r}",
        f"REVOKE UPDATE ON ALL SEQUENCES IN SCHEMA public FROM {r}",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {r}",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT USAGE, SELECT ON SEQUENCES TO {r}",
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"REVOKE UPDATE ON SEQUENCES FROM {r}",
    ] + _read_only_statements(r)


def writer_restrict_statements(role: str) -> list[str]:
    """The statements, run as the tables' owner, that hold `role`, the writer
    group role of a managed Postgres, to what member_grant_statements gives:
    the platform's default privileges give it DML on every table the owner
    makes and UPDATE on its sequences, and these take back setval and the
    writes to MEMBER_READ_ONLY_TABLES, and CREATE on the schema from PUBLIC.
    A table a later migration makes gets the default privileges, so the
    background runs these at each start, after the migrations."""
    r = _quote_ident(role)
    return [
        # As member_grant_statements: PostgreSQL 15 and later already refuse
        # PUBLIC this; say it anyway.
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
        f"REVOKE UPDATE ON ALL SEQUENCES IN SCHEMA public FROM {r}",
    ] + _read_only_statements(r)


def restrict_writer_role(db_session: Session, role: str) -> None:
    """Run writer_restrict_statements as the session's user, the owner."""
    for statement in writer_restrict_statements(role):
        db_session.execute(text(statement))
    db_session.commit()


def grant_member_role(db_session: Session, role: str) -> None:
    """Run member_grant_statements as the session's user, the owner."""
    for statement in member_grant_statements(role):
        db_session.execute(text(statement))
    db_session.commit()


# The trigger function of Onyx's migration f7ca3e2f45d9. On the first sign-up
# it gives the no-auth placeholder user's data to the new user, makes that user
# an admin, and drops itself and its trigger on public."user". Only the table's
# owner may drop the trigger, and a member owns nothing.
NO_AUTH_MIGRATION_FUNCTION = "public.migrate_no_auth_data_to_user()"
# pg_temp last, so a member's temporary table cannot hide a table of public.
NO_AUTH_MIGRATION_SEARCH_PATH = "public, pg_temp"


def no_auth_migration_statements() -> list[str]:
    """The statements, run as the function's owner, that make the function run
    with its owner's rights. The function finds its trigger's schema with
    current_schema(), which the pinned search_path makes public. No role but
    the owner may execute it: CREATE TRIGGER checks EXECUTE, so a member
    cannot put the function on a table of its own, such as a temporary one,
    and run it as the owner. The trigger on public."user" still fires, since
    PostgreSQL checks EXECUTE only when it creates a trigger."""
    return [
        f"ALTER FUNCTION {NO_AUTH_MIGRATION_FUNCTION} "
        f"SECURITY DEFINER SET search_path = {NO_AUTH_MIGRATION_SEARCH_PATH}",
        f"REVOKE EXECUTE ON FUNCTION {NO_AUTH_MIGRATION_FUNCTION} FROM PUBLIC",
    ]


def run_no_auth_migration_as_owner(db_session: Session) -> bool:
    """Run no_auth_migration_statements as the session's user, the owner, if
    the function exists and they have not all taken effect. The function drops
    itself after the first sign-up. Returns whether it changed the function."""
    row = db_session.execute(
        text(
            "SELECT prosecdef, proconfig, "
            "has_function_privilege('public', oid, 'EXECUTE') AS public_execute "
            "FROM pg_proc WHERE oid = to_regprocedure(:f)"
        ),
        {"f": NO_AUTH_MIGRATION_FUNCTION},
    ).first()
    if row is None:
        return False
    if (
        row.prosecdef
        and row.proconfig == [f"search_path={NO_AUTH_MIGRATION_SEARCH_PATH}"]
        and not row.public_execute
    ):
        return False
    for statement in no_auth_migration_statements():
        db_session.execute(text(statement))
    db_session.commit()
    return True


def member_engine(user: str, password: str) -> Engine:
    """An engine, with no pool, that connects to the layer's PostgreSQL as
    `user`: the host, port, database and TLS settings the app's engine uses,
    with the member's credentials in place of the owner's."""
    url = build_connection_string(
        db_api=SYNC_DB_API,
        user=quote(user, safe=""),
        password=quote(password, safe=""),
        app_name="holos_layer_check",
        use_iam_auth=False,
    )
    return create_engine(
        url,
        poolclass=pool.NullPool,
        connect_args={
            **psycopg2_keepalive_connect_args(),
            **pg_ssl_psycopg2_connect_args(),
        },
    )


# How long the sign-up check waits for a lock. While the no-auth migration's
# trigger exists, the check's insert fires it, and it asks for an ACCESS
# EXCLUSIVE lock on public."user" to drop itself; until the check rolls back,
# every other query on the table waits behind that request.
SIGN_UP_CHECK_LOCK_TIMEOUT = "2s"


def sign_up_check_statements() -> list[str]:
    """The statements the sign-up check runs before its insert. The SHARE ROW
    EXCLUSIVE lock, which UPDATE on the table permits, makes a real sign-up
    wait for the check to roll back, instead of racing it for the no-auth
    placeholder. NOWAIT and lock_timeout bound how long the check, and the
    queries that queue behind it, wait."""
    return [
        f"SET LOCAL lock_timeout = '{SIGN_UP_CHECK_LOCK_TIMEOUT}'",
        'LOCK TABLE public."user" IN SHARE ROW EXCLUSIVE MODE NOWAIT',
    ]


def create_user_and_roll_back(engine: Engine) -> None:
    """Insert a user into public."user" as a sign-up does, then roll back.
    The insert goes through the User model, as fastapi-users' does, so the
    model's defaults and insert events and the table's triggers all run. The
    email's domain, .invalid, cannot be a person's. Runs
    sign_up_check_statements first. Raises the database's error; nothing is
    committed in either case."""
    user_id = uuid4()
    with Session(engine) as session:
        try:
            for statement in sign_up_check_statements():
                session.execute(text(statement))
            session.add(
                User(
                    id=user_id,
                    email=f"holos-layer-check-{user_id}@invalid",
                    hashed_password="",
                    is_active=True,
                    is_superuser=False,
                    is_verified=False,
                    account_type=AccountType.STANDARD,
                )
            )
            session.flush()
        finally:
            session.rollback()


def is_lock_not_available(error: DBAPIError) -> bool:
    """Whether the database refused a lock: NOWAIT, or lock_timeout (55P03)."""
    return isinstance(error.orig, LockNotAvailable)


def can_read_schema_revision(db_session: Session) -> bool:
    """Whether the session's user may read public.alembic_version. A layer's
    owner always may; its member role may once the background has run
    grant_member_role, which grants every privilege in one transaction."""
    return bool(
        db_session.execute(
            text(
                "SELECT to_regclass('public.alembic_version') IS NOT NULL "
                "AND has_table_privilege('public.alembic_version', 'SELECT')"
            )
        ).scalar()
    )
