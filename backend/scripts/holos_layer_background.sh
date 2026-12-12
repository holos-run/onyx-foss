#!/bin/sh
# The start of the persistence layer's background, the app <layer>-background
# of kind onyx-data (deployment/fly/compose.layer-background.yaml, which runs
# it). It lives in the image rather than in the compose file's command, since
# Agent Substrate refuses a container argument longer than 4096 characters.
set -eu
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
# A layer on a managed Postgres (onyx-root-v2) gives the members'
# user's URL beside the owner's; the workers below run with it.
if [ -n "${DATABASE_URL:-}" ] && [ -n "${HOLOS_MEMBER_S3_ACCESS_KEY_ID:-}" ] && [ -z "${HOLOS_MEMBER_DATABASE_URL:-}" ]; then
  echo "HOLOS_MEMBER_DATABASE_URL is not set: a layer on a managed Postgres gives it beside DATABASE_URL, so that the background's workers do not run as the database's owner." >&2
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
  export S3_AWS_ACCESS_KEY_ID="${HOLOS_MEMBER_S3_ACCESS_KEY_ID:?}"
  export S3_AWS_SECRET_ACCESS_KEY="${HOLOS_MEMBER_S3_SECRET_ACCESS_KEY:?}"
  export OPENSEARCH_ADMIN_USERNAME="${HOLOS_MEMBER_OPENSEARCH_USERNAME:?}"
  export OPENSEARCH_ADMIN_PASSWORD="${HOLOS_MEMBER_OPENSEARCH_PASSWORD:?}"
  unset HOLOS_MEMBER_POSTGRES_USER HOLOS_MEMBER_POSTGRES_PASSWORD \
    HOLOS_MEMBER_S3_ACCESS_KEY_ID HOLOS_MEMBER_S3_SECRET_ACCESS_KEY \
    HOLOS_MEMBER_OPENSEARCH_USERNAME HOLOS_MEMBER_OPENSEARCH_PASSWORD
  echo "The layer's background runs with the members' credentials."
elif [ -n "${DATABASE_URL:-}" ] && [ -n "${HOLOS_MEMBER_S3_ACCESS_KEY_ID:-}" ]; then
  # A layer on a managed Postgres (onyx-root-v2): the setup ran as
  # fly-user, the owner, and the workers run as the members' user
  # of the role writer, from HOLOS_MEMBER_DATABASE_URL.
  export DATABASE_URL="${HOLOS_MEMBER_DATABASE_URL}"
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
