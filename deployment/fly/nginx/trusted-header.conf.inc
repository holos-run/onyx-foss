# Sign-in behind the Holos gate (deployment/fly/README.md). The entrypoint
# script 40-onyx-trusted-header.sh puts this file in place only when
# ONYX_TRUSTED_IDENTITY_HEADER is set. Onyx's login and sign-up pages then send
# the browser to the api's trusted header sign-in, with the same query, so
# `next` is kept. The api reads the person from the header that the gate sets.
#
# nginx passes the client's X-Auth-Request-* headers to the api unchanged, as
# it passes every header, and never adds them. The gate in front strips any
# copy a client sends.
location = /auth/login {
    # A relative Location: nginx behind the gate sees http, not https.
    absolute_redirect off;
    return 302 /api/auth/trusted-header/login$is_args$args;
}

location = /auth/signup {
    absolute_redirect off;
    return 302 /api/auth/trusted-header/login$is_args$args;
}
