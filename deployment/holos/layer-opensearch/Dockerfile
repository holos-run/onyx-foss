# The nginx in front of a data layer's OpenSearch, the container app of the kind
# onyx-data. Its config is in the image, since the Holos API writes no files
# into a container.
FROM docker.io/library/nginx:1.30.7-alpine@sha256:caf4e1e032a20f9c3c5e28fc7f25ffd768ad8677b4975c54193075997b3a97e3

LABEL org.opencontainers.image.source="https://github.com/holos-run/onyx-foss" \
      org.opencontainers.image.description="nginx on :80 for the persistence layer's OpenSearch, for previews on Holos" \
      org.opencontainers.image.licenses="MIT"

RUN rm -f /etc/nginx/conf.d/default.conf
COPY nginx.conf /etc/nginx/nginx.conf
RUN nginx -t

EXPOSE 80
CMD ["nginx"]
