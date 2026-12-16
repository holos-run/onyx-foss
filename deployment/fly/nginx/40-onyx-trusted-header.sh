#!/bin/sh
# Turns on the sign-in behind the Holos gate when ONYX_TRUSTED_IDENTITY_HEADER
# is set (deployment/fly/README.md). nginx's /docker-entrypoint.sh runs this
# script before nginx starts. Off by default: the image ships the include with
# no locations, and this script leaves it so.
set -eu

# Blank counts as unset, as it does for the api, which strips the value.
header=$(printf '%s' "${ONYX_TRUSTED_IDENTITY_HEADER:-}" | tr -d '[:space:]')

if [ -n "$header" ]; then
    cp /etc/nginx/onyx/trusted-header.conf.inc /etc/nginx/conf.d/trusted_header.conf.inc
    echo "$0: trusted header sign-in is on: /auth/login goes to /api/auth/trusted-header/login"
else
    echo "$0: trusted header sign-in is off"
fi
