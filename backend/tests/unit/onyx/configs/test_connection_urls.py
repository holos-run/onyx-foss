"""DATABASE_URL / REDIS_URL parsing, the CA files written from DATABASE_CA_PEM
and REDIS_CA_PEM, and how app_configs, pg_ssl and the Celery config use them."""

import datetime as dt
import importlib
import os
import ssl
import stat
import tempfile
import urllib.parse
from collections.abc import Generator
from pathlib import Path
from types import ModuleType

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from onyx.configs.connection_urls import (
    parse_postgres_url,
    parse_redis_url,
    write_ca_file,
)

_CONNECTION_ENV_VARS = (
    "DATABASE_URL",
    "DATABASE_CA_PEM",
    "POSTGRES_CA_PEM",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "POSTGRES_SSLMODE",
    "POSTGRES_SSLROOTCERT",
    "POSTGRES_SSLCERT",
    "POSTGRES_SSLKEY",
    "POSTGRES_SSLKEY_PASSWORD",
    "PGSSLNEGOTIATION",
    "USE_IAM_AUTH",
    "REDIS_URL",
    "REDIS_CA_PEM",
    "REDIS_HOST",
    "REDIS_PORT",
    "REDIS_PASSWORD",
    "REDIS_DB_NUMBER",
    "REDIS_SSL",
    "REDIS_SSL_CERT_REQS",
    "REDIS_SSL_CA_CERTS",
    "REDIS_SSL_CHECK_HOSTNAME",
    "REDIS_SSL_CERTFILE",
    "REDIS_SSL_KEYFILE",
    "REDIS_SENTINEL_HOSTS",
    "USE_REDIS_IAM_AUTH",
)


# A password with URL-escaped characters, "p/w=".
_ESCAPED_PASSWORD = "p%2Fw%3D"


def _ca_pem(common_name: str) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(dt.datetime(2020, 1, 1, tzinfo=dt.timezone.utc))
        .not_valid_after(dt.datetime(2040, 1, 1, tzinfo=dt.timezone.utc))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    return cert.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture(scope="module")
def database_ca() -> str:
    return _ca_pem("test database CA")


@pytest.fixture(scope="module")
def redis_ca() -> str:
    return _ca_pem("test redis CA")


@pytest.fixture
def ca_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The directory write_ca_file uses when it is given none."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return tmp_path


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> Generator[pytest.MonkeyPatch]:
    """Clears the connection env vars for the test, then reloads the modules
    with the original env, so their constants do not leak into other tests."""
    for var in _CONNECTION_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
    yield monkeypatch
    monkeypatch.undo()
    _reload_all()


def _reload_all() -> tuple[ModuleType, ModuleType, ModuleType]:
    import onyx.background.celery.configs.base as celery_base
    import onyx.configs.app_configs as app_configs
    import onyx.db.engine.pg_ssl as pg_ssl

    return (
        importlib.reload(app_configs),
        importlib.reload(pg_ssl),
        importlib.reload(celery_base),
    )


# --- parse_postgres_url ----------------------------------------------------


@pytest.mark.parametrize("scheme", ["postgresql", "postgres", "PostgreSQL"])
def test_postgres_url_without_query(scheme: str) -> None:
    """The URL that flyctl builds on fly mpg create and fly launch --db=mpg."""
    url = parse_postgres_url(
        f"{scheme}://fly-user:s3cret@postgres-rw.abc.svc.cluster.local:5432/fly-db"
    )
    assert url.host == "postgres-rw.abc.svc.cluster.local"
    assert url.port == "5432"
    assert url.user == "fly-user"
    assert url.password == "s3cret"
    assert url.database == "fly-db"
    assert url.sslmode is None
    assert url.sslrootcert is None
    assert url.sslnegotiation is None
    assert url.ignored_params == ()


def test_postgres_url_from_attach() -> None:
    """The URL of fly mpg attach: TLS settings, no port and no sslrootcert."""
    url = parse_postgres_url(
        "postgresql://writer:pw@postgres-rw.abc.svc.cluster.local/fly-db"
        "?sslmode=verify-full&sslnegotiation=direct"
    )
    assert url.port is None
    assert url.user == "writer"
    assert url.sslmode == "verify-full"
    assert url.sslnegotiation == "direct"
    assert url.sslrootcert is None


def test_postgres_url_decodes_userinfo() -> None:
    url = parse_postgres_url("postgresql://us%40er:p%40ss%3Aw%2Fo+rd%25@h/d")
    assert url.user == "us@er"
    # "+" is literal in userinfo, not a space.
    assert url.password == "p@ss:w/o+rd%"


def test_postgres_url_keeps_explicit_tls_and_lists_other_params() -> None:
    url = parse_postgres_url(
        "postgresql://u:p@h:6543/d?sslmode=require&sslrootcert=/etc/ca.pem"
        "&application_name=x&connect_timeout=5"
    )
    assert url.port == "6543"
    assert url.sslmode == "require"
    assert url.sslrootcert == "/etc/ca.pem"
    assert url.ignored_params == ("application_name", "connect_timeout")


@pytest.mark.parametrize(
    "bad",
    [
        "mysql://u:p@h/d",
        "postgresql://u:p@h:notaport/d",
        "postgresql://u:p@h/d?sslnegotiation=bogus",
    ],
)
def test_postgres_url_rejects_bad_urls(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_postgres_url(bad)


_SECRET = "S3cr3tPw"


@pytest.mark.parametrize(
    "bad",
    [
        # An unencoded / ends the host part, and the password becomes the port.
        f"postgresql://u:{_SECRET}/x",
        f"postgres://u:{_SECRET}/x@h:5432/d",
        f"postgresql://u:{_SECRET}#x@h/d",
        f"postgresql://u:12?{_SECRET}@h/d",
        f"postgresql://u:[{_SECRET}@h/d",
        f"postgresql://u:p@h/d?sslnegotiation={_SECRET}",
        f"{_SECRET}:x@h/d",
        f"rediss://:{_SECRET}/x",
        f"rediss://:a?{_SECRET}@h",
        f"redis://:p@h?ssl_check_hostname={_SECRET}",
    ],
)
def test_url_errors_do_not_hold_the_password(bad: str) -> None:
    parse = parse_redis_url if bad.startswith("redis") else parse_postgres_url
    with pytest.raises(ValueError) as exc_info:
        parse(bad)
    exc = exc_info.value
    assert _SECRET not in str(exc)
    assert _SECRET not in repr(exc)
    assert exc.__cause__ is None
    assert exc.__context__ is None


def test_ignored_params_hide_names_that_are_not_identifiers() -> None:
    url = parse_postgres_url("postgresql://u:p@h/d?application_name=x&a%2Fb=1")
    assert url.ignored_params == ("application_name", "1 other")


# --- parse_redis_url ---------------------------------------------------------


def test_rediss_url() -> None:
    url = parse_redis_url(
        f"rediss://default:{_ESCAPED_PASSWORD}%3D@valkey.abc.svc.cluster.local:6379"
    )
    assert url.ssl is True
    assert url.host == "valkey.abc.svc.cluster.local"
    assert url.port == 6379
    assert url.username == "default"
    assert url.password == "p/w=="
    assert url.db is None


def test_redis_url_with_db_and_options() -> None:
    url = parse_redis_url(
        "redis://:pw@h/3?ssl_cert_reqs=none&ssl_check_hostname=false&x=1"
    )
    assert url.ssl is False
    assert url.port is None
    assert url.password == "pw"
    assert url.db == 3
    assert url.ssl_cert_reqs == "none"
    assert url.ssl_check_hostname is False
    assert url.ignored_params == ("x",)


@pytest.mark.parametrize(
    "bad", ["http://h", "redis://h/notadb", "redis://h?ssl_check_hostname=maybe"]
)
def test_redis_url_rejects_bad_urls(bad: str) -> None:
    with pytest.raises(ValueError):
        parse_redis_url(bad)


# --- write_ca_file -----------------------------------------------------------


def test_ca_file_written_once_with_mode_0600(tmp_path: Path, database_ca: str) -> None:
    path = write_ca_file(database_ca, "database", str(tmp_path))
    assert Path(path).parent == tmp_path
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert Path(path).read_text() == database_ca.strip() + "\n"
    ssl.create_default_context(cafile=path)

    mtime = os.stat(path).st_mtime_ns
    assert write_ca_file(database_ca, "database", str(tmp_path)) == path
    assert os.stat(path).st_mtime_ns == mtime
    # No temporary files remain.
    assert [p.name for p in tmp_path.iterdir()] == [Path(path).name]


def test_ca_file_replaces_a_file_that_is_not_ours(
    tmp_path: Path, database_ca: str
) -> None:
    path = write_ca_file(database_ca, "database", str(tmp_path))
    os.chmod(path, 0o644)
    assert write_ca_file(database_ca, "database", str(tmp_path)) == path
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600

    os.unlink(path)
    other = tmp_path / "other.pem"
    other.write_text("not the CA")
    os.symlink(other, path)
    assert write_ca_file(database_ca, "database", str(tmp_path)) == path
    assert not os.path.islink(path)
    assert other.read_text() == "not the CA"


def test_ca_file_holds_a_bundle(
    tmp_path: Path, database_ca: str, redis_ca: str
) -> None:
    path = write_ca_file(database_ca + redis_ca, "database", str(tmp_path))
    ctx = ssl.create_default_context(cafile=path)
    assert len(ctx.get_ca_certs()) == 2


def test_ca_file_rejects_text_that_is_not_pem(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        write_ca_file("not a certificate", "database", str(tmp_path))


# --- app_configs, pg_ssl and Celery -----------------------------------------


def test_split_settings_when_urls_are_unset(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("POSTGRES_HOST", "db.example")
    clean_env.setenv("POSTGRES_USER", "onyx")
    clean_env.setenv("POSTGRES_PASSWORD", "p@ss")
    clean_env.setenv("REDIS_HOST", "cache.example")
    clean_env.setenv("REDIS_PASSWORD", "rpw")
    app_configs, pg_ssl, celery_base = _reload_all()
    assert app_configs.POSTGRES_HOST == "db.example"
    assert app_configs.POSTGRES_PORT == "5432"
    assert app_configs.POSTGRES_USER == "onyx"
    assert app_configs.POSTGRES_PASSWORD == "p%40ss"
    assert app_configs.POSTGRES_DB == "postgres"
    assert app_configs.POSTGRES_SSLMODE is None
    assert app_configs.POSTGRES_SSLNEGOTIATION is None
    assert pg_ssl.pg_ssl_psycopg2_connect_args() == {}
    assert pg_ssl.pg_ssl_asyncpg_connect_args() == {"ssl": None}
    assert app_configs.REDIS_HOST == "cache.example"
    assert app_configs.REDIS_PORT == 6379
    assert app_configs.REDIS_PASSWORD == "rpw"
    assert app_configs.REDIS_SSL is False
    assert app_configs.REDIS_SSL_CERT_REQS == "none"
    assert app_configs.REDIS_SSL_CA_CERTS is None
    assert app_configs.REDIS_SSL_CHECK_HOSTNAME is False
    assert celery_base.broker_url == "redis://:rpw@cache.example:6379/15"


def test_database_url_without_tls_uses_the_ca_pem(
    clean_env: pytest.MonkeyPatch, ca_dir: Path, database_ca: str
) -> None:
    clean_env.setenv(
        "DATABASE_URL",
        "postgres://fly-user:p%40ss@postgres-rw.abc.svc.cluster.local:5432/fly-db",
    )
    clean_env.setenv("DATABASE_CA_PEM", database_ca)
    # The URL wins over the split settings.
    clean_env.setenv("POSTGRES_HOST", "ignored")
    clean_env.setenv("POSTGRES_USER", "ignored")
    app_configs, pg_ssl, _ = _reload_all()
    assert app_configs.POSTGRES_HOST == "postgres-rw.abc.svc.cluster.local"
    assert app_configs.POSTGRES_PORT == "5432"
    assert app_configs.POSTGRES_USER == "fly-user"
    assert app_configs.POSTGRES_PASSWORD == "p%40ss"
    assert app_configs.POSTGRES_DB == "fly-db"
    assert app_configs.POSTGRES_SSLMODE == "verify-full"
    assert app_configs.POSTGRES_SSLNEGOTIATION == "direct"
    rootcert = app_configs.POSTGRES_SSLROOTCERT
    assert rootcert is not None
    assert Path(rootcert).parent == ca_dir
    assert Path(rootcert).read_text() == database_ca.strip() + "\n"

    assert pg_ssl.pg_ssl_psycopg2_connect_args() == {
        "sslmode": "verify-full",
        "sslrootcert": rootcert,
        "sslnegotiation": "direct",
    }
    args = pg_ssl.pg_ssl_asyncpg_connect_args()
    assert args["direct_tls"] is True
    ctx = args["ssl"]
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert len(ctx.get_ca_certs()) == 1


def test_database_url_from_attach_gets_the_ca_pem(
    clean_env: pytest.MonkeyPatch, ca_dir: Path, database_ca: str
) -> None:
    clean_env.setenv(
        "DATABASE_URL",
        "postgresql://writer:pw@postgres-rw.abc.svc.cluster.local/fly-db"
        "?sslmode=verify-full&sslnegotiation=direct",
    )
    clean_env.setenv("DATABASE_CA_PEM", database_ca)
    app_configs, pg_ssl, _ = _reload_all()
    assert app_configs.POSTGRES_PORT == "5432"
    assert app_configs.POSTGRES_USER == "writer"
    assert app_configs.POSTGRES_SSLMODE == "verify-full"
    assert app_configs.POSTGRES_SSLNEGOTIATION == "direct"
    assert app_configs.POSTGRES_SSLROOTCERT is not None
    assert Path(app_configs.POSTGRES_SSLROOTCERT).parent == ca_dir


def test_database_url_explicit_tls_is_honoured(
    clean_env: pytest.MonkeyPatch, ca_dir: Path, database_ca: str, tmp_path: Path
) -> None:
    own_ca = tmp_path / "own-ca.pem"
    own_ca.write_text(database_ca)
    clean_env.setenv(
        "DATABASE_URL", f"postgresql://u:p@h/d?sslmode=verify-ca&sslrootcert={own_ca}"
    )
    clean_env.setenv("DATABASE_CA_PEM", database_ca)
    app_configs, pg_ssl, _ = _reload_all()
    assert app_configs.POSTGRES_SSLMODE == "verify-ca"
    assert app_configs.POSTGRES_SSLROOTCERT == str(own_ca)
    assert app_configs.POSTGRES_SSLNEGOTIATION is None
    assert pg_ssl.pg_ssl_psycopg2_connect_args() == {
        "sslmode": "verify-ca",
        "sslrootcert": str(own_ca),
    }
    assert "direct_tls" not in pg_ssl.pg_ssl_asyncpg_connect_args()
    # The CA PEM was not needed, so no file was written.
    assert not list(ca_dir.glob("onyx-database-ca-*.pem"))


def test_database_url_sslmode_disable_is_honoured(
    clean_env: pytest.MonkeyPatch, database_ca: str
) -> None:
    clean_env.setenv("DATABASE_URL", "postgresql://u:p@h/d?sslmode=disable")
    clean_env.setenv("DATABASE_CA_PEM", database_ca)
    app_configs, pg_ssl, _ = _reload_all()
    assert app_configs.POSTGRES_SSLMODE == "disable"
    assert app_configs.POSTGRES_SSLROOTCERT is None
    assert pg_ssl.pg_ssl_psycopg2_connect_args() == {"sslmode": "disable"}


def test_direct_negotiation_needs_an_ssl_mode(clean_env: pytest.MonkeyPatch) -> None:
    clean_env.setenv("DATABASE_URL", "postgresql://u:p@h/d?sslnegotiation=direct")
    with pytest.raises(ValueError, match="sslnegotiation=direct"):
        _reload_all()


def test_layer_split_settings_with_the_old_ca_name(
    clean_env: pytest.MonkeyPatch, ca_dir: Path, database_ca: str, redis_ca: str
) -> None:
    """A Holos persistence layer that is not remade yet: split settings and
    POSTGRES_CA_PEM / REDIS_CA_PEM, with no TLS env vars."""
    clean_env.setenv("POSTGRES_HOST", "layer-rw.ns.svc.cluster.local")
    clean_env.setenv("POSTGRES_CA_PEM", database_ca)
    clean_env.setenv("REDIS_HOST", "valkey.ns.svc.cluster.local")
    clean_env.setenv("REDIS_PASSWORD", "rpw")
    clean_env.setenv("REDIS_CA_PEM", redis_ca)
    app_configs, pg_ssl, celery_base = _reload_all()
    assert app_configs.POSTGRES_HOST == "layer-rw.ns.svc.cluster.local"
    assert app_configs.POSTGRES_SSLMODE == "verify-full"
    assert app_configs.POSTGRES_SSLNEGOTIATION == "direct"
    assert app_configs.POSTGRES_SSLROOTCERT is not None
    assert app_configs.REDIS_SSL is True
    assert app_configs.REDIS_SSL_CERT_REQS == "required"
    assert app_configs.REDIS_SSL_CHECK_HOSTNAME is True
    ca_certs = app_configs.REDIS_SSL_CA_CERTS
    assert ca_certs is not None
    assert Path(ca_certs).parent == ca_dir
    assert celery_base.broker_url == (
        "rediss://:rpw@valkey.ns.svc.cluster.local:6379/15"
        "?ssl_cert_reqs=required&ssl_check_hostname=true"
        f"&ssl_ca_certs={urllib.parse.quote(ca_certs, safe='')}"
    )


def test_layer_split_settings_with_explicit_tls_env_are_unchanged(
    clean_env: pytest.MonkeyPatch, ca_dir: Path, database_ca: str, tmp_path: Path
) -> None:
    """The fly files of before this change: TLS env vars and a CA file the
    container's command wrote."""
    written = tmp_path / "postgres-ca.crt"
    written.write_text(database_ca)
    clean_env.setenv("POSTGRES_CA_PEM", database_ca)
    clean_env.setenv("POSTGRES_SSLMODE", "verify-full")
    clean_env.setenv("POSTGRES_SSLROOTCERT", str(written))
    clean_env.setenv("PGSSLNEGOTIATION", "direct")
    app_configs, pg_ssl, _ = _reload_all()
    assert app_configs.POSTGRES_SSLROOTCERT == str(written)
    # The drivers read PGSSLNEGOTIATION themselves.
    assert app_configs.POSTGRES_SSLNEGOTIATION is None
    assert pg_ssl.pg_ssl_psycopg2_connect_args() == {
        "sslmode": "verify-full",
        "sslrootcert": str(written),
    }
    assert not list(ca_dir.glob("onyx-database-ca-*.pem"))


def test_rediss_url_with_ca_pem(
    clean_env: pytest.MonkeyPatch, ca_dir: Path, redis_ca: str
) -> None:
    clean_env.setenv(
        "REDIS_URL",
        f"rediss://default:{_ESCAPED_PASSWORD}@valkey.abc.svc.cluster.local:6379",
    )
    clean_env.setenv("REDIS_CA_PEM", redis_ca)
    clean_env.setenv("REDIS_HOST", "ignored")
    app_configs, _, celery_base = _reload_all()
    assert app_configs.REDIS_HOST == "valkey.abc.svc.cluster.local"
    assert app_configs.REDIS_PORT == 6379
    assert app_configs.REDIS_PASSWORD == "p/w="
    assert app_configs.REDIS_SSL is True
    assert app_configs.REDIS_SSL_CERT_REQS == "required"
    assert app_configs.REDIS_SSL_CHECK_HOSTNAME is True
    ca_certs = app_configs.REDIS_SSL_CA_CERTS
    assert ca_certs is not None
    assert Path(ca_certs).parent == ca_dir
    assert stat.S_IMODE(os.stat(ca_certs).st_mode) == 0o600
    assert celery_base.broker_url.startswith(
        "rediss://:p%2Fw%3D@valkey.abc.svc.cluster.local:6379/15?"
    )
    assert celery_base.result_backend.startswith(
        "rediss://:p%2Fw%3D@valkey.abc.svc.cluster.local:6379/14?"
    )


def test_redis_url_without_tls_ignores_the_ca_pem(
    clean_env: pytest.MonkeyPatch, ca_dir: Path, redis_ca: str
) -> None:
    clean_env.setenv("REDIS_URL", "redis://:pw@cache:6380/2")
    clean_env.setenv("REDIS_CA_PEM", redis_ca)
    app_configs, _, _ = _reload_all()
    assert app_configs.REDIS_SSL is False
    assert app_configs.REDIS_PORT == 6380
    assert app_configs.REDIS_DB_NUMBER == 2
    assert app_configs.REDIS_SSL_CA_CERTS is None
    assert not list(ca_dir.glob("onyx-redis-ca-*.pem"))


def test_redis_url_tls_options_are_honoured(
    clean_env: pytest.MonkeyPatch, redis_ca: str
) -> None:
    clean_env.setenv(
        "REDIS_URL",
        "rediss://:pw@cache?ssl_cert_reqs=optional&ssl_check_hostname=false",
    )
    clean_env.setenv("REDIS_CA_PEM", redis_ca)
    app_configs, _, _ = _reload_all()
    assert app_configs.REDIS_SSL_CERT_REQS == "optional"
    assert app_configs.REDIS_SSL_CHECK_HOSTNAME is False


def test_redis_url_user_reaches_redis_and_celery(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("REDIS_URL", f"redis://us%40er:{_ESCAPED_PASSWORD}@cache:6379")
    app_configs, _, celery_base = _reload_all()
    assert app_configs.REDIS_USERNAME == "us@er"
    assert (
        celery_base.broker_url == f"redis://us%40er:{_ESCAPED_PASSWORD}@cache:6379/15"
    )

    from onyx.redis.redis_pool import RedisPool

    pool = RedisPool.create_pool(
        username=app_configs.REDIS_USERNAME, password=app_configs.REDIS_PASSWORD
    )
    assert pool.connection_kwargs["username"] == "us@er"
    assert pool.connection_kwargs["password"] == "p/w="


def test_redis_url_default_user_sends_only_the_password(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv("REDIS_URL", "redis://default:pw@cache")
    app_configs, _, celery_base = _reload_all()
    assert app_configs.REDIS_USERNAME is None
    assert celery_base.broker_url == "redis://:pw@cache:6379/15"


def test_celery_url_quotes_tls_values_from_the_redis_url(
    clean_env: pytest.MonkeyPatch,
) -> None:
    clean_env.setenv(
        "REDIS_URL", "rediss://:pw@cache?ssl_ca_certs=%2Fca%20dir%2Fa%26b%3Dc.pem"
    )
    app_configs, _, celery_base = _reload_all()
    assert app_configs.REDIS_SSL_CA_CERTS == "/ca dir/a&b=c.pem"
    query = urllib.parse.urlsplit(celery_base.broker_url).query
    assert dict(urllib.parse.parse_qsl(query))["ssl_ca_certs"] == "/ca dir/a&b=c.pem"


@pytest.mark.parametrize("db", ["14", "15"])
def test_redis_url_db_of_celery_warns(
    clean_env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, db: str
) -> None:
    clean_env.setenv("REDIS_URL", f"redis://cache/{db}")
    app_configs, _, _ = _reload_all()
    assert app_configs.REDIS_DB_NUMBER == int(db)
    assert "which Celery also uses" in caplog.text


@pytest.mark.usefixtures("ca_dir")
def test_verify_mode_without_negotiation_warns(
    clean_env: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    database_ca: str,
) -> None:
    clean_env.setenv("DATABASE_URL", "postgresql://u:p@h/d?sslmode=verify-full")
    clean_env.setenv("DATABASE_CA_PEM", database_ca)
    app_configs, _, _ = _reload_all()
    assert app_configs.POSTGRES_SSLNEGOTIATION is None
    assert "sslnegotiation=direct" in caplog.text
    assert caplog.text.count("TLS passthrough") == 1


def test_ca_file_name_holds_the_uid(tmp_path: Path, database_ca: str) -> None:
    path = write_ca_file(database_ca, "database", str(tmp_path))
    assert Path(path).name.startswith(f"onyx-database-ca-{os.getuid()}-")
