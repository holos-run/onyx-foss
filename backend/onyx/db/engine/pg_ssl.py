"""Single source of truth for PostgreSQL TLS configuration.

Two drivers, two mechanisms:

- psycopg2 (sync) speaks libpq directly, so it takes ``sslmode`` / ``sslrootcert``
  as ``connect_args`` keys.
- asyncpg (async) does NOT accept libpq ``sslmode`` keys. Verifying against a
  custom CA requires an ``ssl.SSLContext`` passed as ``connect_args["ssl"]``;
  passing the bare mode string would only use the system CA store and ignore our
  bundle.

Mutual TLS (``POSTGRES_SSLCERT`` / ``POSTGRES_SSLKEY``) presents a client
certificate via libpq keys for psycopg2 and ``SSLContext.load_cert_chain`` for
asyncpg.

Direct TLS (``sslnegotiation=direct`` in ``DATABASE_URL``, or
``PGSSLNEGOTIATION=direct``, which both libpq 17 and asyncpg read from the
environment) needs ALPN ``postgresql``, which the asyncpg context sets for
``require`` / ``verify-ca`` / ``verify-full``. ``POSTGRES_SSLNEGOTIATION`` goes
to libpq as ``sslnegotiation`` and to asyncpg as ``direct_tls``. The ``allow`` / ``prefer``
mode strings and the IAM context carry no ALPN, so asyncpg cannot use direct TLS
with them.

IAM auth (when enabled) always takes precedence — it enforces its own TLS — so
the explicit ``POSTGRES_SSL*`` settings only apply when IAM is off.
"""

import functools
import ssl
from typing import Any

from onyx.configs.app_configs import (
    POSTGRES_SSLCERT,
    POSTGRES_SSLKEY,
    POSTGRES_SSLKEY_PASSWORD,
    POSTGRES_SSLMODE,
    POSTGRES_SSLNEGOTIATION,
    POSTGRES_SSLROOTCERT,
    USE_IAM_AUTH,
)
from onyx.db.engine.iam_auth import create_ssl_context_if_iam
from onyx.utils.tls import build_ssl_context

# Modes that require an encrypted connection and therefore an explicit
# SSLContext on the asyncpg side.
_ENFORCED_SSL_MODES = frozenset({"require", "verify-ca", "verify-full"})

# The ALPN protocol PostgreSQL 17 and later expect from a client.
_POSTGRES_ALPN_PROTOCOL = "postgresql"


def pg_ssl_psycopg2_connect_args() -> dict[str, str]:
    """libpq SSL params for the sync psycopg2 engine.

    Empty when IAM auth is enabled (the IAM ``do_connect`` listener sets
    ``sslmode`` / ``sslrootcert`` itself) or when no explicit SSL is configured.
    """
    if USE_IAM_AUTH or not POSTGRES_SSLMODE:
        return {}
    args = {"sslmode": POSTGRES_SSLMODE}
    if POSTGRES_SSLROOTCERT:
        args["sslrootcert"] = POSTGRES_SSLROOTCERT
    # Client certificate for mutual TLS — libpq consumes these natively.
    if POSTGRES_SSLCERT:
        args["sslcert"] = POSTGRES_SSLCERT
    if POSTGRES_SSLKEY:
        args["sslkey"] = POSTGRES_SSLKEY
    if POSTGRES_SSLKEY_PASSWORD:
        args["sslpassword"] = POSTGRES_SSLKEY_PASSWORD
    if POSTGRES_SSLNEGOTIATION:
        args["sslnegotiation"] = POSTGRES_SSLNEGOTIATION
    return args


def pg_ssl_asyncpg_connect_args() -> dict[str, Any]:
    """TLS ``connect_args`` for the asyncpg engine and async Alembic: ``ssl``
    from ``create_pg_ssl_context``, and ``direct_tls`` when
    ``POSTGRES_SSLNEGOTIATION`` is set. Without it asyncpg reads
    PGSSLNEGOTIATION."""
    args: dict[str, Any] = {"ssl": create_pg_ssl_context()}
    if not USE_IAM_AUTH and POSTGRES_SSLNEGOTIATION:
        args["direct_tls"] = POSTGRES_SSLNEGOTIATION == "direct"
    return args


@functools.cache
def create_pg_ssl_context() -> ssl.SSLContext | str | None:
    """SSL config for the asyncpg engine (and async Alembic), assigned to
    ``connect_args["ssl"]``.

    Returns:
      - an ``ssl.SSLContext`` for IAM auth and for ``require`` / ``verify-ca`` /
        ``verify-full`` (the latter two verifying against ``POSTGRES_SSLROOTCERT``;
        all three present ``POSTGRES_SSLCERT`` / ``POSTGRES_SSLKEY`` for mutual TLS
        when configured)
      - the raw mode string for ``allow`` / ``prefer`` so asyncpg performs its
        native opportunistic-TLS-with-plaintext-fallback
      - ``None`` for ``disable`` / unset (no SSL)
    """
    if USE_IAM_AUTH:
        return create_ssl_context_if_iam()

    if not POSTGRES_SSLMODE or POSTGRES_SSLMODE == "disable":
        return None

    if POSTGRES_SSLMODE not in _ENFORCED_SSL_MODES:
        # allow / prefer — let asyncpg decide, with plaintext fallback.
        return POSTGRES_SSLMODE

    if POSTGRES_SSLMODE == "require":
        # Encrypt without verifying the server identity. The system CA bundle is
        # still loaded by create_default_context but is never consulted because
        # verify_mode is CERT_NONE; we pass no custom CA.
        verify_mode, check_hostname, ca_certs = ssl.CERT_NONE, False, None
    else:
        # verify-ca / verify-full — verify the server cert against the CA bundle.
        # POSTGRES_SSLROOTCERT is guaranteed set for these modes by the config
        # validation in app_configs.
        verify_mode = ssl.CERT_REQUIRED
        check_hostname = POSTGRES_SSLMODE == "verify-full"
        ca_certs = POSTGRES_SSLROOTCERT

    context = build_ssl_context(
        verify_mode=verify_mode,
        check_hostname=check_hostname,
        ca_certs=ca_certs,
        certfile=POSTGRES_SSLCERT,
        keyfile=POSTGRES_SSLKEY,
        key_password=POSTGRES_SSLKEY_PASSWORD,
    )
    # Verify like libpq (the sync engine) does. Python 3.13 turns on
    # VERIFY_X509_STRICT, which rejects server certificates that libpq accepts,
    # e.g. Cloud SQL GOOGLE_MANAGED_INTERNAL_CA certs without an Authority Key
    # Identifier. The chain and CA checks are unchanged.
    context.verify_flags &= ~ssl.VERIFY_X509_STRICT
    # libpq 17 sends ALPN "postgresql" on every TLS connection, and PostgreSQL 17
    # refuses direct TLS (PGSSLNEGOTIATION=direct) without it. asyncpg sends no
    # ALPN of its own on a caller's context, so set it here.
    context.set_alpn_protocols([_POSTGRES_ALPN_PROTOCOL])
    return context
