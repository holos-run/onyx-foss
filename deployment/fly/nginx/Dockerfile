# nginx for Onyx on fly and Substrate: Onyx's own config, rendered at build time
# for upstreams on 127.0.0.1, since every container of a Machine shares one
# network and a Substrate container has no host aliases. flyctl drops directory
# mounts, so the config is in the image, not mounted.
#
# Build context: deployment/ (the image reads data/nginx and fly/nginx).
#   docker buildx build -f deployment/fly/nginx/Dockerfile deployment
FROM docker.io/library/nginx:1.30.7-alpine@sha256:caf4e1e032a20f9c3c5e28fc7f25ffd768ad8677b4975c54193075997b3a97e3

LABEL org.opencontainers.image.source="https://github.com/holos-run/onyx-foss" \
      org.opencontainers.image.description="nginx for Onyx with upstreams on 127.0.0.1, for fly deploys on Holos" \
      org.opencontainers.image.licenses="MIT"

ENV ONYX_BACKEND_API_HOST=127.0.0.1 \
    ONYX_WEB_SERVER_HOST=127.0.0.1 \
    ONYX_MCP_SERVER_HOST=127.0.0.1 \
    NGINX_PROXY_CONNECT_TIMEOUT=300 \
    NGINX_PROXY_SEND_TIMEOUT=300 \
    NGINX_PROXY_READ_TIMEOUT=300

COPY data/nginx/app.conf.template \
     data/nginx/mcp.conf.inc.template \
     data/nginx/mcp_upstream.conf.inc.template \
     /tmp/onyx-nginx/

# Sign-in behind the Holos gate, off unless ONYX_TRUSTED_IDENTITY_HEADER is set
# when the container starts: nginx's /docker-entrypoint.sh runs the script in
# /docker-entrypoint.d/, which puts the http config and the server include in
# place. The http config uses njs, the image's own module, to encode `next`, so
# nginx always loads it. See ../README.md.
COPY fly/nginx/trusted-header.conf \
     fly/nginx/trusted-header.conf.inc \
     fly/nginx/trusted-header.js \
     /etc/nginx/onyx/
COPY fly/nginx/40-onyx-trusted-header.sh /docker-entrypoint.d/40-onyx-trusted-header.sh

# The same substitution as data/nginx/run-nginx.sh with MCP_SERVER_ENABLED=true.
# The webhook routes are left out: no webhook server runs, and they name a
# resolver (127.0.0.11) that only Docker has.
#
# nginx runs as one process, as root (compose.*.yaml: master_process off), since
# Substrate drops CAP_SETUID and CAP_SETGID. It drops CAP_DAC_OVERRIDE too, so
# root cannot write into a directory that another user owns with mode 0700.
# With `user root`, nginx -t below makes the temporary paths under
# /var/cache/nginx as root, and nginx needs no chown for them at run time:
# an upload larger than client_body_buffer_size goes to client_temp. The build
# fails if client_temp does not belong to root.
# hadolint ignore=SC2016
RUN sed -i 's/^user .*/user root;/' /etc/nginx/nginx.conf && \
    sed -i '1i load_module modules/ngx_http_js_module.so;' /etc/nginx/nginx.conf && \
    rm -f /etc/nginx/conf.d/default.conf && \
    cd /tmp/onyx-nginx && \
    envsubst '$ONYX_BACKEND_API_HOST $ONYX_WEB_SERVER_HOST $ONYX_MCP_SERVER_HOST $NGINX_PROXY_CONNECT_TIMEOUT $NGINX_PROXY_SEND_TIMEOUT $NGINX_PROXY_READ_TIMEOUT' \
        < app.conf.template > /etc/nginx/conf.d/app.conf && \
    envsubst '$ONYX_MCP_SERVER_HOST' < mcp_upstream.conf.inc.template > /etc/nginx/conf.d/mcp_upstream.conf.inc && \
    envsubst '$ONYX_MCP_SERVER_HOST' < mcp.conf.inc.template > /etc/nginx/conf.d/mcp.conf.inc && \
    echo "# No webhook server runs in a fly deploy." > /etc/nginx/conf.d/webhook.conf.inc && \
    sed -i 's|^\( *\)include /etc/nginx/conf.d/webhook.conf.inc;|&\n\1include /etc/nginx/conf.d/trusted_header.conf.inc;|' /etc/nginx/conf.d/app.conf && \
    grep -q 'include /etc/nginx/conf.d/trusted_header.conf.inc;' /etc/nginx/conf.d/app.conf && \
    echo "# Trusted header sign-in is off (ONYX_TRUSTED_IDENTITY_HEADER is unset)." > /etc/nginx/conf.d/trusted_header.conf.inc && \
    chmod 0755 /docker-entrypoint.d/40-onyx-trusted-header.sh && \
    rm -rf /tmp/onyx-nginx && \
    nginx -t && \
    sed 's/ONYX_AUTH_COOKIE_NAME/fastapiusersauth/g' /etc/nginx/onyx/trusted-header.conf > /etc/nginx/conf.d/trusted_header.conf && \
    cp /etc/nginx/onyx/trusted-header.conf.inc /etc/nginx/conf.d/trusted_header.conf.inc && \
    nginx -t && \
    rm /etc/nginx/conf.d/trusted_header.conf && \
    echo "# Trusted header sign-in is off (ONYX_TRUSTED_IDENTITY_HEADER is unset)." > /etc/nginx/conf.d/trusted_header.conf.inc && \
    test "$(stat -c %u /var/cache/nginx/client_temp)" = 0

EXPOSE 80
CMD ["nginx", "-g", "daemon off;"]
