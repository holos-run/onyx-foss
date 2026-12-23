# Sign-in behind the Holos gate (deployment/holos/README.md), server context. The
# entrypoint script 40-onyx-trusted-header.sh puts this file in place only when
# ONYX_TRUSTED_IDENTITY_HEADER is set, with trusted-header.conf, which defines
# the $onyx_th_* variables. The api reads the person from the header that the
# gate sets.
#
# nginx passes the client's X-Auth-Request-* headers to the api unchanged, as
# it passes every header, and never adds them. The gate in front strips any
# copy a client sends.

# Relative Locations: nginx behind the gate sees http, not https.
absolute_redirect off;

# The first load of a page with no Onyx session goes to the sign-in, with the
# page's path and query in `next`. Without this, the web loads, gets 403 from
# /api/me and goes to /auth/login with a client-side fetch, which cannot sign
# in.
if ($onyx_th_first_load) {
    return 302 $onyx_th_first_load_location;
}

# Onyx's login and sign-up pages go to the sign-in with the same query, so
# `next` is kept. A Next.js client-side fetch of them gets 204 instead: a
# response that is not RSC makes Next.js load the same URL as a document,
# which then gets the redirect.
location = /auth/login {
    if ($onyx_th_rsc) {
        return 204;
    }
    return 302 $onyx_th_login_location;
}

location = /auth/signup {
    if ($onyx_th_rsc) {
        return 204;
    }
    return 302 $onyx_th_login_location;
}
