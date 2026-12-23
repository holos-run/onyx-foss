// Sign-in behind the Holos gate (deployment/holos/README.md): builds the
// Location of nginx's redirects to the api's trusted header sign-in.
// trusted-header.conf loads it only when ONYX_TRUSTED_IDENTITY_HEADER is set.
//
// nginx has no URL encoding of its own, and `next` must carry the whole path
// and query of the page as one query value, `&` and `%` included.

var LOGIN = '/api/auth/trusted-header/login';

// The query without Next.js's `_rsc` cache-busting parameter, which belongs to
// a client-side fetch and means nothing to the page.
function withoutRsc(query) {
    return query.split('&').filter(function (pair) {
        return pair !== '' && pair !== '_rsc' && pair.indexOf('_rsc=') !== 0;
    }).join('&');
}

// A first load of a page: the sign-in, then back to the same path and query.
// $request_uri is always a path here, so `next` is one too; the api turns any
// `next` that is not a path on this site into `/` (sanitize_next_url).
function firstLoadLocation(r) {
    var raw = r.variables.request_uri;
    var q = raw.indexOf('?');
    var page = raw;
    if (q >= 0) {
        var query = withoutRsc(raw.slice(q + 1));
        page = raw.slice(0, q) + (query ? '?' + query : '');
    }
    return LOGIN + '?next=' + encodeURIComponent(page);
}

// /auth/login and /auth/signup: the sign-in with the same query, so the
// page's own `next` is kept.
function loginLocation(r) {
    var query = withoutRsc(r.variables.args || '');
    return LOGIN + (query ? '?' + query : '');
}

export default { firstLoadLocation, loginLocation };
