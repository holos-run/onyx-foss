"""Parse ``DATABASE_URL`` and ``REDIS_URL``, and write a service's CA to a file.

A platform that attaches a managed PostgreSQL or Redis to an app often gives it
one URL, such as ``postgresql://user:pw@host:5432/db?sslmode=verify-full``,
and the service's CA as PEM text in a second variable. ``app_configs`` reads
the URL in place of the split ``POSTGRES_*`` / ``REDIS_*`` settings, and uses
``write_ca_file`` to give the drivers the CA as the file they need.

This module imports no other Onyx module, so ``app_configs`` can use it at
import time. Its errors never include the URL, which holds a password.
"""

import hashlib
import os
import stat
import tempfile
import urllib.parse

from pydantic import BaseModel, ConfigDict

_POSTGRES_SCHEMES = frozenset({"postgres", "postgresql"})
_REDIS_SCHEMES = frozenset({"redis", "rediss"})

# libpq connection parameters that Onyx takes from a DATABASE_URL query.
POSTGRES_URL_TLS_PARAMS = (
    "sslmode",
    "sslrootcert",
    "sslnegotiation",
    "sslcert",
    "sslkey",
    "sslpassword",
)
VALID_POSTGRES_SSLNEGOTIATIONS = frozenset({"postgres", "direct"})

# redis-py URL options that Onyx takes from a REDIS_URL query.
REDIS_URL_TLS_PARAMS = ("ssl_cert_reqs", "ssl_ca_certs", "ssl_check_hostname")

_PEM_CERTIFICATE_HEADER = "-----BEGIN CERTIFICATE-----"


class PostgresURL(BaseModel):
    """The parts of a PostgreSQL URL. The user and password are decoded.
    A part the URL does not give is None."""

    model_config = ConfigDict(frozen=True)

    host: str | None
    port: str | None
    user: str | None
    password: str | None
    database: str | None
    sslmode: str | None
    sslrootcert: str | None
    sslnegotiation: str | None
    sslcert: str | None
    sslkey: str | None
    sslpassword: str | None
    # Query parameters that Onyx does not read. Names only, never values.
    ignored_params: tuple[str, ...]


class RedisURL(BaseModel):
    """The parts of a Redis URL. The user name and password are decoded.
    A part the URL does not give is None."""

    model_config = ConfigDict(frozen=True)

    ssl: bool
    host: str | None
    port: int | None
    username: str | None
    password: str | None
    db: int | None
    ssl_cert_reqs: str | None
    ssl_ca_certs: str | None
    ssl_check_hostname: bool | None
    ignored_params: tuple[str, ...]


def _split(url: str, name: str, schemes: frozenset[str]) -> urllib.parse.SplitResult:
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme.lower() not in schemes:
        raise ValueError(
            f"{name} must start with one of {sorted(s + '://' for s in schemes)}; "
            f"got scheme {parts.scheme!r}."
        )
    try:
        # Reading the port validates it.
        _ = parts.port
    except ValueError:
        raise ValueError(f"{name} has a port that is not a number from 0 to 65535.")
    return parts


def _query(parts: urllib.parse.SplitResult) -> dict[str, str]:
    # The last value wins when a parameter repeats, as in libpq.
    return dict(urllib.parse.parse_qsl(parts.query, keep_blank_values=True))


def _decode(value: str | None) -> str | None:
    # unquote, not unquote_plus: "+" is literal in the userinfo of a URL.
    return urllib.parse.unquote(value) if value is not None else None


def parse_postgres_url(url: str) -> PostgresURL:
    """Parse a ``postgres://`` or ``postgresql://`` URL, as libpq reads it.

    The user and password are percent-decoded. The query's TLS parameters are
    returned as given; other parameters are listed by name in
    ``ignored_params``.
    """
    parts = _split(url, "DATABASE_URL", _POSTGRES_SCHEMES)
    query = _query(parts)
    tls = {key: query.pop(key, None) or None for key in POSTGRES_URL_TLS_PARAMS}
    sslnegotiation = tls["sslnegotiation"]
    if (
        sslnegotiation is not None
        and sslnegotiation not in VALID_POSTGRES_SSLNEGOTIATIONS
    ):
        raise ValueError(
            f"DATABASE_URL has sslnegotiation={sslnegotiation!r}; it must be one "
            f"of {sorted(VALID_POSTGRES_SSLNEGOTIATIONS)}."
        )
    database = _decode(parts.path.lstrip("/")) or None
    return PostgresURL(
        host=parts.hostname or None,
        port=str(parts.port) if parts.port is not None else None,
        user=_decode(parts.username) or None,
        password=_decode(parts.password),
        database=database,
        sslmode=tls["sslmode"],
        sslrootcert=tls["sslrootcert"],
        sslnegotiation=sslnegotiation,
        sslcert=tls["sslcert"],
        sslkey=tls["sslkey"],
        sslpassword=tls["sslpassword"],
        ignored_params=tuple(sorted(query)),
    )


def _parse_bool(name: str, value: str) -> bool:
    lowered = value.lower()
    if lowered in ("true", "1", "yes", "on"):
        return True
    if lowered in ("false", "0", "no", "off"):
        return False
    raise ValueError(f"REDIS_URL has {name}={value!r}; it must be true or false.")


def parse_redis_url(url: str) -> RedisURL:
    """Parse a ``redis://`` or ``rediss://`` URL, as redis-py reads it.

    ``rediss`` turns on TLS. The user name and password are percent-decoded.
    The path, if any, is the database number. The query's ``ssl_cert_reqs``,
    ``ssl_ca_certs`` and ``ssl_check_hostname`` are returned as given; other
    parameters are listed by name in ``ignored_params``.
    """
    parts = _split(url, "REDIS_URL", _REDIS_SCHEMES)
    query = _query(parts)
    tls = {key: query.pop(key, None) or None for key in REDIS_URL_TLS_PARAMS}
    path = parts.path.strip("/")
    db: int | None = None
    if path:
        if not path.isdigit():
            raise ValueError(
                "REDIS_URL has a path that is not a database number, such as /0."
            )
        db = int(path)
    check_hostname = tls["ssl_check_hostname"]
    return RedisURL(
        ssl=parts.scheme.lower() == "rediss",
        host=parts.hostname or None,
        port=parts.port,
        username=_decode(parts.username) or None,
        password=_decode(parts.password),
        db=db,
        ssl_cert_reqs=tls["ssl_cert_reqs"],
        ssl_ca_certs=tls["ssl_ca_certs"],
        ssl_check_hostname=(
            _parse_bool("ssl_check_hostname", check_hostname)
            if check_hostname is not None
            else None
        ),
        ignored_params=tuple(sorted(query)),
    )


def _is_our_file(path: str, content: bytes) -> bool:
    """True when ``path`` is a regular file, not a link, that this process's
    user owns, that only that user can read or write, and that holds
    ``content``."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        return False
    with open(path, "rb") as f:
        return f.read() == content


def write_ca_file(pem: str, name: str, directory: str | None = None) -> str:
    """Write the CA certificates in ``pem`` to a file, and return its path.

    The file name holds a hash of the content, so every process of a container
    that reads the same PEM uses one file. A file that already holds it, as
    this user's own file with mode 0600, is used as it is. Otherwise the file
    is written to a new temporary file of mode 0600 and renamed into place, so
    no process reads a partial file.
    """
    text = pem.strip().replace("\r\n", "\n")
    if _PEM_CERTIFICATE_HEADER not in text:
        raise ValueError(f"The {name} CA is not a PEM certificate.")
    content = (text + "\n").encode()
    digest = hashlib.sha256(content).hexdigest()[:16]
    directory = directory or tempfile.gettempdir()
    path = os.path.join(directory, f"onyx-{name}-ca-{digest}.pem")
    if _is_our_file(path, content):
        return path
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=f".onyx-{name}-ca-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except FileNotFoundError:
            pass
        raise
    return path
