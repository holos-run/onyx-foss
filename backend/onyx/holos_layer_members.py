"""The scoped users of a Holos persistence layer's members (deployment/holos/README.md).

A persistence layer gives two sets of credentials. Its own apps, the
background among them, get the owner-level ones: the database's owner,
RustFS's root keys and OpenSearch's admin. Every other member, each preview,
gets credentials scoped to the layer's data, so the branch code a preview runs
can read and change the shared data but cannot drop the schema, delete the
bucket or an index, or change who may reach them.

The platform generates every member password. On fly the platform makes the
PostgreSQL role too (a CloudNativePG managed role). On the Holos API the
database's owner has CREATEROLE, and the background makes the role itself,
with a SCRAM verifier of the password, and sets the password again at each
start. The background, which holds the owner-level credentials and the
members' passwords (the HOLOS_MEMBER_* secrets), makes the rest at each start,
after `alembic upgrade head` and setup_onyx:

- PostgreSQL: DML on Onyx's tables and sequences in the public schema, also
  for those a later migration makes, and no DDL: no CREATE on the schema, and
  no TRUNCATE, REFERENCES or TRIGGER on a table, which only the owner holds.
  alembic_version is read only. One function runs with the owner's rights:
  the trigger function of Onyx's no-auth migration. The first sign-up runs it,
  and it drops itself and its trigger on public."user", which only the owner
  may do. With the member's rights, that sign-up fails. Only the owner may
  execute the function, so a member cannot put it on a table of its own.
- RustFS: a user whose one policy allows the objects of Onyx's bucket and
  nothing else, and denies every admin and STS action, so it cannot change
  its own key or mint another. Off when the layer gives no
  HOLOS_MEMBER_S3_*: on the Holos API the bucket's own user is scoped so
  already, and the layer has no root key.
- OpenSearch: an internal user whose one role reads and writes the documents
  of Onyx's indexes and reads the cluster's state, with no index, cluster or
  security admin. The layer's nginx refuses the security plugin's REST API to
  every user but admin, since the plugin lets any user change its own
  password. With HOLOS_MEMBER_OPENSEARCH_MANAGED=true the platform makes that
  user, and serves the security API to nobody, so the step is off.

A layer of the kind onyx-root-v2 runs on a managed Postgres, whose service
makes the members' user, of the group role writer, from the record's spec.
Its background gets DATABASE_URL as the database's owner, the members' URL as
HOLOS_MEMBER_DATABASE_URL, and no HOLOS_MEMBER_POSTGRES_*, so the PostgreSQL
step makes no role and grants none: it runs the no-auth migration's function
with the owner's rights, as above, and holds the writer role to what a member
of the first kind may do, with no CREATE on the schema, alembic_version and
search_settings read only, and no setval on a sequence. The RustFS and
OpenSearch steps, and the sign-up check, are the same for both kinds.

Each step is off when its variables are unset, and idempotent: a start puts
each user and grant as this module says, a changed password among them.

Then check_member_sign_up connects as the members' PostgreSQL role and
creates a user, as a sign-up does, in a transaction that it always rolls
back. If the member cannot, the setup fails, so a layer whose members cannot
sign up stops at its build, not with a 500 in a preview. This catches, for
example, an upstream change to the no-auth migration that the step above no
longer matches. While the migration's trigger exists, the check's insert
fires it; once the first sign-up has dropped the trigger, the check is a
plain insert. The check first locks the users table, so a real sign-up waits
for it. If previews keep the table busy past a few tries, as they can at a
restart of the background, the check is skipped with a warning: a busy table
says nothing about what a member may do, and a failure would stop the
background at each start. At a layer build no preview runs yet.
"""

import hashlib
import json
import os
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlsplit

import requests
from argon2.low_level import Type, hash_secret_raw
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from Crypto.Cipher import AES
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from onyx.configs.app_configs import (
    AWS_REGION_NAME,
    DATABASE_URL,
    OPENSEARCH_ADMIN_PASSWORD,
    OPENSEARCH_ADMIN_USERNAME,
    OPENSEARCH_HOST,
    OPENSEARCH_REST_API_PORT,
    S3_AWS_ACCESS_KEY_ID,
    S3_AWS_SECRET_ACCESS_KEY,
    S3_ENDPOINT_URL,
    S3_FILE_STORE_BUCKET_NAME,
)
from onyx.configs.connection_urls import parse_postgres_url
from onyx.db.holos_layer import (
    NO_AUTH_MIGRATION_FUNCTION,
    administers_role,
    can_create_roles,
    connected_as,
    create_user_and_roll_back,
    grant_member_role,
    is_lock_not_available,
    member_engine,
    member_role_privileged,
    put_member_role,
    restrict_writer_role,
    role_exists,
    run_no_auth_migration_as_owner,
)
from onyx.utils.logger import setup_logger

logger = setup_logger()


def _env(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


# The members' users. The layer writes the same names, and the passwords, into
# its scoped set secrets as POSTGRES_USER, S3_AWS_ACCESS_KEY_ID and
# OPENSEARCH_ADMIN_USERNAME.
HOLOS_MEMBER_POSTGRES_USER = _env("HOLOS_MEMBER_POSTGRES_USER")
# CloudNativePG sets the role's password; the setup checks only that the layer
# gives it, since the background's workers log in with it after the setup.
HOLOS_MEMBER_POSTGRES_PASSWORD = _env("HOLOS_MEMBER_POSTGRES_PASSWORD")
# On a managed Postgres (managed_postgres): the members' user's URL, which the
# background's workers run with after the setup, and the sign-up check reads.
HOLOS_MEMBER_DATABASE_URL = _env("HOLOS_MEMBER_DATABASE_URL")
HOLOS_MEMBER_S3_ACCESS_KEY_ID = _env("HOLOS_MEMBER_S3_ACCESS_KEY_ID")
HOLOS_MEMBER_S3_SECRET_ACCESS_KEY = _env("HOLOS_MEMBER_S3_SECRET_ACCESS_KEY")
HOLOS_MEMBER_OPENSEARCH_USERNAME = _env("HOLOS_MEMBER_OPENSEARCH_USERNAME")
HOLOS_MEMBER_OPENSEARCH_PASSWORD = _env("HOLOS_MEMBER_OPENSEARCH_PASSWORD")
# "true" where the platform makes the members' OpenSearch user itself, as the
# capability search-indexes does (.holos/preview.yaml).
HOLOS_MEMBER_OPENSEARCH_MANAGED = (
    _env("HOLOS_MEMBER_OPENSEARCH_MANAGED") or ""
).lower() == "true"

# The group role of a managed Postgres whose members the layer's users are, as
# the platform's definition names it: writer, of fly mpg users create --role.
MANAGED_WRITER_ROLE = "writer"

# The RustFS policy and the OpenSearch role the members' users hold.
MEMBER_POLICY_NAME = "onyx-layer-member"
MEMBER_ROLE_NAME = "onyx_layer_member"

# Onyx's indexes: danswer_chunk_<model>, and their alternates during a swap.
ONYX_INDEX_PATTERN = "danswer_chunk*"

# How long to wait for the platform to make the member's PostgreSQL role.
ROLE_WAIT_SECONDS = 300
# How often the sign-up check tries to lock the users table, and the wait
# before the second try, doubled before each later one.
SIGN_UP_CHECK_ATTEMPTS = 3
SIGN_UP_CHECK_BACKOFF_SECONDS = 1.0
REQUEST_TIMEOUT_SECONDS = 30


class LayerMembersError(RuntimeError):
    pass


# --- PostgreSQL -------------------------------------------------------------


def put_postgres_member_role(db_session: Session, role: str, password: str) -> bool:
    """Make `role` with `password`, or set its password again, when the owner
    may: it has CREATEROLE, and holds ADMIN OPTION on a role that exists, as
    the user that made it does. Returns whether it did. A role the platform
    made is left as it is."""
    if not can_create_roles(db_session):
        return False
    if not role_exists(db_session, role):
        put_member_role(db_session, role, password, create=True)
        logger.notice("The layer's members' PostgreSQL role is made: %s.", role)
        return True
    if administers_role(db_session, role):
        if member_role_privileged(db_session, role):
            raise LayerMembersError(
                f"The members' PostgreSQL role {role} has a privilege it must not "
                "have (CREATEDB, CREATEROLE, REPLICATION, BYPASSRLS or SUPERUSER)."
            )
        put_member_role(db_session, role, password, create=False)
        return True
    logger.warning(
        "The members' PostgreSQL role %s exists and the owner did not make "
        "it; its password is left as it is.",
        role,
    )
    return False


def ensure_postgres_member(
    db_session: Session, role: str, password: str | None = None
) -> None:
    """Make `role` with `password` when the owner may (put_postgres_member_role),
    or wait for the platform to make it; then grant it DML on Onyx's tables,
    and make the no-auth migration's trigger function run with the owner's
    rights, so that a member's first sign-up completes."""
    if connected_as(db_session, role):
        raise LayerMembersError(
            "The background connects as the members' role; it needs the owner's."
        )
    if password:
        put_postgres_member_role(db_session, role, password)
    deadline = time.monotonic() + ROLE_WAIT_SECONDS
    while not role_exists(db_session, role):
        if time.monotonic() > deadline:
            raise LayerMembersError(
                f"The members' PostgreSQL role {role} does not exist; the layer makes it."
            )
        db_session.rollback()
        time.sleep(5)
    # Before the grants: a preview waits for them (onyx.holos_layer_grant_wait),
    # so none starts while the function still runs with the member's rights.
    if run_no_auth_migration_as_owner(db_session):
        logger.notice(
            "The no-auth migration runs with the owner's rights: %s.",
            NO_AUTH_MIGRATION_FUNCTION,
        )
    grant_member_role(db_session, role)
    logger.notice("The layer's members' PostgreSQL role is granted: %s.", role)


def ensure_managed_postgres_member(db_session: Session, role: str) -> None:
    """On a managed Postgres, which makes the members' user itself: run the
    no-auth migration's function with the owner's rights, so that a member's
    first sign-up completes, and hold `role`, the members' group role, to
    what a member of the first kind may do."""
    if run_no_auth_migration_as_owner(db_session):
        logger.notice(
            "The no-auth migration runs with the owner's rights: %s.",
            NO_AUTH_MIGRATION_FUNCTION,
        )
    restrict_writer_role(db_session, role)
    logger.notice("The layer's members' PostgreSQL role is restricted: %s.", role)


def _db_error(error: DBAPIError) -> str:
    return " ".join(str(error.orig if error.orig is not None else error).split())


def _member_postgres_credentials() -> tuple[str, str]:
    """The members' PostgreSQL user and password: on a managed Postgres, those
    of HOLOS_MEMBER_DATABASE_URL, whose host and database are the owner's
    DATABASE_URL's; otherwise HOLOS_MEMBER_POSTGRES_USER and _PASSWORD. The
    errors never hold the URL."""
    if managed_postgres():
        if not HOLOS_MEMBER_DATABASE_URL:
            raise LayerMembersError(
                "The sign-up check needs HOLOS_MEMBER_DATABASE_URL on a layer "
                "on a managed Postgres."
            )
        try:
            url = parse_postgres_url(HOLOS_MEMBER_DATABASE_URL)
        except ValueError as e:
            raise LayerMembersError(
                f"HOLOS_MEMBER_DATABASE_URL does not parse: {e}"
            ) from None
        if not (url.user and url.password):
            raise LayerMembersError(
                "HOLOS_MEMBER_DATABASE_URL gives no user and password."
            )
        return url.user, url.password
    role = HOLOS_MEMBER_POSTGRES_USER
    password = HOLOS_MEMBER_POSTGRES_PASSWORD
    if not (role and password):
        raise LayerMembersError(
            "The sign-up check needs HOLOS_MEMBER_POSTGRES_USER and "
            "HOLOS_MEMBER_POSTGRES_PASSWORD."
        )
    return role, password


def check_member_sign_up() -> None:
    """Create a user as the members' PostgreSQL role, as a sign-up does, and
    roll it back. Raises LayerMembersError, with the database's error, if the
    member cannot. Logs a warning and returns if the users table stays busy
    for SIGN_UP_CHECK_ATTEMPTS tries. Off when the layer gives no members."""
    if not configured():
        return
    if managed_postgres() and not HOLOS_MEMBER_DATABASE_URL:
        # Every app of the layer connects as the owner, as one fly mpg attach
        # gives a Fly app, so no member's sign-up differs from the owner's.
        logger.notice(
            "The sign-up check is off: the layer's members connect as the owner."
        )
        return
    role, password = _member_postgres_credentials()
    engine = member_engine(role, password)
    busy = ""
    try:
        for attempt in range(SIGN_UP_CHECK_ATTEMPTS):
            if attempt:
                time.sleep(SIGN_UP_CHECK_BACKOFF_SECONDS * 2 ** (attempt - 1))
            try:
                create_user_and_roll_back(engine)
            except DBAPIError as e:
                if not is_lock_not_available(e):
                    raise LayerMembersError(
                        f"A member of the layer ({role}) cannot create a user: "
                        f"{_db_error(e)}"
                    ) from e
                busy = _db_error(e)
                continue
            logger.notice("The layer's members can create a user: %s.", role)
            return
    finally:
        engine.dispose()
    logger.warning(
        "The sign-up check of the layer's members is skipped at this start: "
        "the users table is busy (%s).",
        busy,
    )


# --- RustFS -----------------------------------------------------------------

# The MinIO admin API's encrypted payload, which RustFS reads as MinIO does:
# a 32-byte salt, the AEAD's ID (0 for AES-256-GCM), an 8-byte nonce, then
# the payload in 16 KiB chunks, each sealed with an Argon2id key of the
# caller's secret key.
_SALT_LEN = 32
_NONCE_LEN = 8
_CHUNK_SIZE = 16 * 1024


def _admin_key(secret: str, salt: bytes) -> bytes:
    return hash_secret_raw(
        secret=secret.encode(),
        salt=salt,
        time_cost=1,
        memory_cost=65536,
        parallelism=4,
        hash_len=32,
        type=Type.ID,
        version=19,
    )


def encrypt_admin_payload(payload: bytes, secret: str) -> bytes:
    salt = os.urandom(_SALT_LEN)
    nonce = os.urandom(_NONCE_LEN)
    key = _admin_key(secret, salt)
    # The additional data: a zero byte, then the GCM tag of nothing under
    # the nonce padded with a zero counter; its first byte is 0x80 for the
    # last chunk.
    additional = b"\x00" + AES.new(key, AES.MODE_GCM, nonce + b"\x00" * 4).digest()
    chunks = range(0, len(payload), _CHUNK_SIZE) if payload else range(1)
    out = salt + b"\x00" + nonce
    for seq, start in enumerate(chunks, start=1):
        if start == chunks[-1]:
            additional = b"\x80" + additional[1:]
        cipher = AES.new(key, AES.MODE_GCM, nonce + seq.to_bytes(4, "little"))
        cipher.update(additional)
        sealed, tag = cipher.encrypt_and_digest(payload[start : start + _CHUNK_SIZE])
        out += sealed + tag
    return out


def member_s3_policy(bucket: str) -> dict[str, Any]:
    """The members' RustFS policy: Onyx's objects in `bucket`, and the bucket
    check Onyx makes at start; no bucket creation, deletion or policy, no
    other bucket, no bucket list, and no admin or STS action. A Deny wins
    over any Allow."""
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": [
                    "s3:ListBucket",
                    "s3:GetBucketLocation",
                    "s3:ListBucketMultipartUploads",
                ],
                "Resource": [f"arn:aws:s3:::{bucket}"],
            },
            {
                "Effect": "Allow",
                "Action": [
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:DeleteObject",
                    "s3:AbortMultipartUpload",
                    "s3:ListMultipartUploadParts",
                ],
                "Resource": [f"arn:aws:s3:::{bucket}/*"],
            },
            # Nothing above allows these, but say so: a member never lists
            # the layer's buckets or makes, drops or reconfigures one.
            {
                "Effect": "Deny",
                "Action": [
                    "s3:ListAllMyBuckets",
                    "s3:CreateBucket",
                    "s3:DeleteBucket",
                    "s3:PutBucketPolicy",
                    "s3:DeleteBucketPolicy",
                    "s3:PutBucketLifecycle",
                    "s3:PutBucketVersioning",
                    "s3:PutBucketObjectLockConfiguration",
                    "s3:PutReplicationConfiguration",
                    "s3:PutBucketNotification",
                ],
                "Resource": ["arn:aws:s3:::*"],
            },
            # RustFS, as MinIO, lets a user change its own secret key unless
            # a policy denies it: that would lock every other member out.
            {"Effect": "Deny", "Action": ["admin:*"], "Resource": ["arn:aws:s3:::*"]},
            {"Effect": "Deny", "Action": ["sts:*"], "Resource": ["arn:aws:s3:::*"]},
        ],
    }


class RustFSAdmin:
    """The few calls of the MinIO admin API, which RustFS serves, that make a
    user with one policy, signed with the root's key."""

    def __init__(self, endpoint: str, access_key: str, secret_key: str, region: str):
        self._endpoint = endpoint.rstrip("/")
        self._secret_key = secret_key
        self._credentials = Credentials(access_key, secret_key)
        self._region = region

    def _call(self, command: str, query: dict[str, str], body: bytes) -> None:
        qs = "&".join(
            f"{quote(k, safe='')}={quote(v, safe='')}" for k, v in sorted(query.items())
        )
        url = f"{self._endpoint}/minio/admin/v3/{command}?{qs}"
        headers = {
            "Content-Type": "application/octet-stream",
            "X-Amz-Content-Sha256": hashlib.sha256(body).hexdigest(),
            "X-Amz-Date": datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"),
        }
        req = AWSRequest(method="PUT", url=url, data=body, headers=headers)
        SigV4Auth(self._credentials, "s3", self._region).add_auth(req)
        resp = requests.put(
            url, data=body, headers=dict(req.headers), timeout=REQUEST_TIMEOUT_SECONDS
        )
        if resp.status_code >= 300:
            # The answer names no credential; a key never reaches a log.
            raise LayerMembersError(
                f"RustFS refused {command}: {resp.status_code} {resp.text[:200]}"
            )

    def add_policy(self, name: str, policy: dict[str, Any]) -> None:
        self._call("add-canned-policy", {"name": name}, json.dumps(policy).encode())

    def add_user(self, access_key: str, secret_key: str) -> None:
        body = json.dumps({"status": "enabled", "secretKey": secret_key}).encode()
        self._call(
            "add-user",
            {"accessKey": access_key},
            encrypt_admin_payload(body, self._secret_key),
        )

    def set_user_policy(self, policy: str, user: str) -> None:
        self._call(
            "set-user-or-group-policy",
            {"policyName": policy, "userOrGroup": user, "isGroup": "false"},
            b"",
        )


def ensure_s3_member(access_key: str, secret_key: str) -> None:
    if not (S3_ENDPOINT_URL and S3_AWS_ACCESS_KEY_ID and S3_AWS_SECRET_ACCESS_KEY):
        raise LayerMembersError(
            "The members' RustFS user needs the layer's S3 endpoint and root key."
        )
    if access_key == S3_AWS_ACCESS_KEY_ID:
        raise LayerMembersError("The members' RustFS key is the root's.")
    admin = RustFSAdmin(
        S3_ENDPOINT_URL,
        S3_AWS_ACCESS_KEY_ID,
        S3_AWS_SECRET_ACCESS_KEY,
        AWS_REGION_NAME,
    )
    admin.add_policy(MEMBER_POLICY_NAME, member_s3_policy(S3_FILE_STORE_BUCKET_NAME))
    admin.add_user(access_key, secret_key)
    admin.set_user_policy(MEMBER_POLICY_NAME, access_key)
    logger.notice("The layer's members' RustFS user is set: %s.", access_key)


# --- OpenSearch -------------------------------------------------------------


def member_opensearch_role() -> dict[str, Any]:
    """The members' OpenSearch role: the documents of Onyx's indexes, read and
    written, by id, by query and in bulk, with the mappings, settings, stats
    and analyzers read; the cluster's health, nodes' and k-NN stats read, and
    the multi-index reads. No index is created, deleted, closed or remapped,
    no cluster setting or search pipeline changed, and no security API used.
    """
    return {
        "description": (
            "The members of a Holos persistence layer: Onyx's documents, "
            "with no index, cluster or security admin."
        ),
        "cluster_permissions": [
            "cluster_monitor",
            "cluster_composite_ops",
            "indices:data/read/scroll*",
            "cluster:admin/knn_stats_action",
        ],
        "index_permissions": [
            {
                "index_patterns": [ONYX_INDEX_PATTERN],
                "allowed_actions": [
                    "indices:data/read*",
                    "indices:data/write*",
                    "indices:admin/mapping/auto_put",
                    "indices_monitor",
                    "indices:admin/get",
                    "indices:admin/mappings/get",
                    "indices:admin/mappings/fields/get*",
                    "indices:admin/refresh*",
                    "indices:admin/analyze",
                    "manage_point_in_time",
                ],
            }
        ],
    }


def _opensearch_base() -> str:
    host = OPENSEARCH_HOST
    if not host:
        raise LayerMembersError("The members' OpenSearch user needs OPENSEARCH_HOST.")
    if "://" not in host:
        host = f"http://{host}"
    parts = urlsplit(host)
    port = parts.port or OPENSEARCH_REST_API_PORT
    return f"{parts.scheme}://{parts.hostname}:{port}"


def ensure_opensearch_member(username: str, password: str) -> None:
    if not OPENSEARCH_ADMIN_PASSWORD:
        raise LayerMembersError(
            "The members' OpenSearch user needs the layer's admin password."
        )
    if username == OPENSEARCH_ADMIN_USERNAME:
        raise LayerMembersError("The members' OpenSearch user is the admin.")
    base = _opensearch_base() + "/_plugins/_security/api"
    auth = (OPENSEARCH_ADMIN_USERNAME, OPENSEARCH_ADMIN_PASSWORD)
    for path, body in (
        (f"/roles/{MEMBER_ROLE_NAME}", member_opensearch_role()),
        (
            f"/internalusers/{username}",
            {
                "password": password,
                "description": "The members of the Holos persistence layer",
            },
        ),
        (f"/rolesmapping/{MEMBER_ROLE_NAME}", {"users": [username]}),
    ):
        resp = requests.put(
            base + path, json=body, auth=auth, timeout=REQUEST_TIMEOUT_SECONDS
        )
        if resp.status_code >= 300:
            raise LayerMembersError(
                f"OpenSearch refused PUT {path}: {resp.status_code} {resp.text[:200]}"
            )
    logger.notice("The layer's members' OpenSearch user is set: %s.", username)


# --- All --------------------------------------------------------------------


def configured() -> bool:
    return any(
        (
            HOLOS_MEMBER_POSTGRES_USER,
            HOLOS_MEMBER_S3_ACCESS_KEY_ID,
            HOLOS_MEMBER_OPENSEARCH_USERNAME,
        )
    )


def managed_postgres() -> bool:
    """Whether the layer runs on a managed Postgres, whose service makes the
    members' user: DATABASE_URL is set, and no HOLOS_MEMBER_POSTGRES_*."""
    return bool(DATABASE_URL) and not (
        HOLOS_MEMBER_POSTGRES_USER or HOLOS_MEMBER_POSTGRES_PASSWORD
    )


def ensure_layer_members(db_session: Session) -> None:
    """Make each of the members' users the environment names. A layer that
    names one names all of them: a preview with the owner's credentials for
    one service and scoped ones for another is a mistake, not a choice. A
    layer on a managed Postgres names no PostgreSQL user, which its service
    makes (managed_postgres)."""
    if not configured():
        return
    if DATABASE_URL and (HOLOS_MEMBER_POSTGRES_USER or HOLOS_MEMBER_POSTGRES_PASSWORD):
        raise LayerMembersError(
            "The layer sets both DATABASE_URL and HOLOS_MEMBER_POSTGRES_*: a "
            "layer on a managed Postgres gives no members' PostgreSQL user, "
            "since its service makes it."
        )
    managed = managed_postgres()
    # The bucket's members' user is the layer's to make only when it gives
    # one: on the Holos API the bucket's own user is scoped to the bucket.
    s3 = bool(HOLOS_MEMBER_S3_ACCESS_KEY_ID or HOLOS_MEMBER_S3_SECRET_ACCESS_KEY)
    required = [
        ("HOLOS_MEMBER_OPENSEARCH_USERNAME", HOLOS_MEMBER_OPENSEARCH_USERNAME),
        ("HOLOS_MEMBER_OPENSEARCH_PASSWORD", HOLOS_MEMBER_OPENSEARCH_PASSWORD),
    ]
    if s3:
        required = [
            ("HOLOS_MEMBER_S3_ACCESS_KEY_ID", HOLOS_MEMBER_S3_ACCESS_KEY_ID),
            ("HOLOS_MEMBER_S3_SECRET_ACCESS_KEY", HOLOS_MEMBER_S3_SECRET_ACCESS_KEY),
        ] + required
    if not managed:
        required = [
            ("HOLOS_MEMBER_POSTGRES_USER", HOLOS_MEMBER_POSTGRES_USER),
            ("HOLOS_MEMBER_POSTGRES_PASSWORD", HOLOS_MEMBER_POSTGRES_PASSWORD),
        ] + required
    missing = [name for name, value in required if not value]
    if missing:
        raise LayerMembersError(
            "The layer sets some of its members' credentials but not "
            + ", ".join(missing)
            + "."
        )
    if not (HOLOS_MEMBER_OPENSEARCH_USERNAME and HOLOS_MEMBER_OPENSEARCH_PASSWORD):
        raise RuntimeError("Bug: every member variable is set past the check above.")
    if managed:
        ensure_managed_postgres_member(db_session, MANAGED_WRITER_ROLE)
    elif HOLOS_MEMBER_POSTGRES_USER:  # always set here, by the check above
        ensure_postgres_member(
            db_session, HOLOS_MEMBER_POSTGRES_USER, HOLOS_MEMBER_POSTGRES_PASSWORD
        )
    if HOLOS_MEMBER_S3_ACCESS_KEY_ID and HOLOS_MEMBER_S3_SECRET_ACCESS_KEY:
        ensure_s3_member(
            HOLOS_MEMBER_S3_ACCESS_KEY_ID, HOLOS_MEMBER_S3_SECRET_ACCESS_KEY
        )
    else:
        logger.notice(
            "The layer gives no members' RustFS user: its bucket's own user "
            "is scoped to the bucket."
        )
    if HOLOS_MEMBER_OPENSEARCH_MANAGED:
        logger.notice(
            "The platform makes the layer's members' OpenSearch user: %s.",
            HOLOS_MEMBER_OPENSEARCH_USERNAME,
        )
    else:
        ensure_opensearch_member(
            HOLOS_MEMBER_OPENSEARCH_USERNAME, HOLOS_MEMBER_OPENSEARCH_PASSWORD
        )
    # The layer workflow may match this line; it comes before the setup's last.
    logger.notice("The layer's members' credentials are scoped.")
