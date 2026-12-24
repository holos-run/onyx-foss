#!/bin/sh
# Turns on the sign-in behind the Holos gate when ONYX_TRUSTED_IDENTITY_HEADER
# is set (deployment/holos/README.md). nginx's /docker-entrypoint.sh runs this
# script before nginx starts. Off by default: the image ships the server
# include with no directives and no http config, and this script leaves it so.
set -eu

# Blank counts as unset, as it does for the api, which strips the value.
header=$(printf '%s' "${ONYX_TRUSTED_IDENTITY_HEADER:-}" | tr -d '[:space:]')

if [ -z "$header" ]; then
    echo "$0: trusted header sign-in is off"
    exit 0
fi

# The api's session cookie: AUTH_COOKIE_NAME, as the api reads it
# (onyx/configs/constants.py). A page load without it goes to the sign-in, so
# a wrong name here makes a redirect loop.
cookie=${AUTH_COOKIE_NAME:-fastapiusersauth}
case $cookie in
    *[!A-Za-z0-9_]*)
        echo "$0: AUTH_COOKIE_NAME must be letters, digits and _ only: $cookie" >&2
        exit 1
        ;;
esac

sed "s/ONYX_AUTH_COOKIE_NAME/$cookie/g" /etc/nginx/onyx/trusted-header.conf \
    > /etc/nginx/conf.d/trusted_header.conf
cp /etc/nginx/onyx/trusted-header.conf.inc /etc/nginx/conf.d/trusted_header.conf.inc
echo "$0: trusted header sign-in is on: a page load with no $cookie cookie, /auth/login and /auth/signup go to /api/auth/trusted-header/login"
