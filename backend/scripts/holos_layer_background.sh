#!/bin/sh
# The start of the layer's background: the app <layer>-background of kind
# onyx-data on fly (deployment/fly/compose.layer-background.yaml), and the
# container background of the layer kind onyx-workers on the Holos API
# (deployment/holos/kinds/onyx-workers.yaml). It lives in the image rather
# than in a command, since Agent Substrate refuses a container argument
# longer than 4096 characters.
set -eu
# Agent Substrate takes at most 32 variables in a container's env, and the
# background takes more: holos-api packs the rest into HOLOS_ENV, one line
# export NAME='value' for each (holos-run/holos-api, internal/substrate/
# envpack.go). The kind's command unpacks it before this script too, so an
# image without these lines still starts; unpacking twice is harmless.
if [ -n "${HOLOS_ENV:-}" ]; then eval "$HOLOS_ENV"; unset HOLOS_ENV; fi
# Onyx writes the PostgreSQL and Valkey CAs to files itself.
# POSTGRES_CA_PEM is the older name of DATABASE_CA_PEM.
if [ -z "${DATABASE_CA_PEM:-}${POSTGRES_CA_PEM:-}" ]; then
  echo "DATABASE_CA_PEM is not set (nor POSTGRES_CA_PEM): the layer sets it in the secrets of its members." >&2
  exit 1
fi
: "${REDIS_CA_PEM:?the layer sets REDIS_CA_PEM in the secrets of its members}"
# The switch to the members' credentials below sets POSTGRES_USER and
# POSTGRES_PASSWORD, which the user and password of a DATABASE_URL
# would override, so the workers would run as the owner.
if [ -n "${HOLOS_MEMBER_POSTGRES_USER:-}" ] && [ -n "${DATABASE_URL:-}" ]; then
  echo "DATABASE_URL and HOLOS_MEMBER_POSTGRES_USER are both set: the background cannot run its workers as the members' user. Give the layer one of them." >&2
  exit 1
fi
# The layer's one-time setup, which its previews skip: the
# migrations, then setup_onyx, the file store's bucket, the LLM
# provider and the docs' web connector. All are idempotent, so each
# start of the background runs them again.
alembic upgrade head
python -m onyx.holos_layer_setup
# The owner's credentials end with the setup. The Celery workers and
# beat take tasks that previews enqueue, so they run with the
# members' scoped credentials, and can do no more than a preview
# can: no DDL, no index or bucket drops, no security changes.
if [ -n "${HOLOS_MEMBER_POSTGRES_USER:-}" ]; then
  : "${HOLOS_MEMBER_POSTGRES_PASSWORD:?the layer sets HOLOS_MEMBER_POSTGRES_PASSWORD beside HOLOS_MEMBER_POSTGRES_USER}"
  export POSTGRES_USER="${HOLOS_MEMBER_POSTGRES_USER}"
  export POSTGRES_PASSWORD="${HOLOS_MEMBER_POSTGRES_PASSWORD}"
  # On the Holos API the layer gives no members' RustFS user: the bucket's
  # own user is scoped to the bucket already, and the workers keep it.
  if [ -n "${HOLOS_MEMBER_S3_ACCESS_KEY_ID:-}${HOLOS_MEMBER_S3_SECRET_ACCESS_KEY:-}" ]; then
    export S3_AWS_ACCESS_KEY_ID="${HOLOS_MEMBER_S3_ACCESS_KEY_ID:?}"
    export S3_AWS_SECRET_ACCESS_KEY="${HOLOS_MEMBER_S3_SECRET_ACCESS_KEY:?}"
  fi
  export OPENSEARCH_ADMIN_USERNAME="${HOLOS_MEMBER_OPENSEARCH_USERNAME:?}"
  export OPENSEARCH_ADMIN_PASSWORD="${HOLOS_MEMBER_OPENSEARCH_PASSWORD:?}"
  unset HOLOS_MEMBER_POSTGRES_USER HOLOS_MEMBER_POSTGRES_PASSWORD \
    HOLOS_MEMBER_S3_ACCESS_KEY_ID HOLOS_MEMBER_S3_SECRET_ACCESS_KEY \
    HOLOS_MEMBER_OPENSEARCH_USERNAME HOLOS_MEMBER_OPENSEARCH_PASSWORD
  echo "The layer's background runs with the members' credentials."
elif [ -n "${DATABASE_URL:-}" ] && [ -n "${HOLOS_MEMBER_S3_ACCESS_KEY_ID:-}" ]; then
  # A layer on a managed Postgres (onyx-root-v2): every app of the layer
  # connects as fly-user, the owner, as one fly mpg attach gives a Fly app,
  # unless the layer gives HOLOS_MEMBER_DATABASE_URL for the workers.
  if [ -n "${HOLOS_MEMBER_DATABASE_URL:-}" ]; then
    export DATABASE_URL="${HOLOS_MEMBER_DATABASE_URL}"
  fi
  export S3_AWS_ACCESS_KEY_ID="${HOLOS_MEMBER_S3_ACCESS_KEY_ID}"
  export S3_AWS_SECRET_ACCESS_KEY="${HOLOS_MEMBER_S3_SECRET_ACCESS_KEY:?}"
  export OPENSEARCH_ADMIN_USERNAME="${HOLOS_MEMBER_OPENSEARCH_USERNAME:?}"
  export OPENSEARCH_ADMIN_PASSWORD="${HOLOS_MEMBER_OPENSEARCH_PASSWORD:?}"
  unset HOLOS_MEMBER_DATABASE_URL \
    HOLOS_MEMBER_S3_ACCESS_KEY_ID HOLOS_MEMBER_S3_SECRET_ACCESS_KEY \
    HOLOS_MEMBER_OPENSEARCH_USERNAME HOLOS_MEMBER_OPENSEARCH_PASSWORD
  echo "The layer's background runs with the members' credentials."
fi
# Onyx's supervisord config, less two programs the layer does not
# run, to keep within the Machine's memory: the Discord bot, which
# has no token, and the worker of Craft's scheduled tasks, which need
# Craft's sandbox. Everything else runs as upstream runs it.
sed -e '/^\[program:discord_bot\]$/a autostart=false' \
    -e '/^\[program:celery_worker_scheduled_tasks\]$/a autostart=false' \
    /etc/supervisor/conf.d/supervisord.conf > /tmp/supervisord.conf
# The watch logs "The layer's docs are indexed: <n> documents." to
# the container's stdout once the first index is done, and exits 0.
# startsecs=0: a quick exit 0 is a success, not a failed start.
cat >> /tmp/supervisord.conf <<'EOF'

[program:holos_layer_watch]
command=python -m onyx.holos_layer_watch
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
autorestart=unexpected
exitcodes=0
startsecs=0
stopasgroup=true
EOF
exec /usr/bin/supervisord -c /tmp/supervisord.conf
