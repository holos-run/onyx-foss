# The Onyx app image for fly and Substrate: the api and mcp containers of a
# preview (kind onyx-app) and of a layer's live app (kind onyx-live). Built
# like the runtime target of backend/Dockerfile, with these changes:
#
# - No browser. The image leaves out Chromium, its OS libraries and
#   Playwright's Node.js driver, and turns off the open_url tool's fallback
#   to a browser. The Python playwright package stays, since Onyx imports it.
#   The web connector, which needs the browser, runs in the layer's
#   background, from backend/Dockerfile.
# - Smaller site-packages: no test suites, no __pycache__, no pip, only the
#   Google API discovery documents Onyx builds clients from, and stripped
#   shared libraries.
# - Bytecode of the modules the api and mcp load at start, so a cold start
#   does not compile them.
# - The footer and /api/version show the branch: ONYX_VERSION defaults to
#   ONYX_GIT_REF. A local fly deploy passes it with
#   --build-arg ONYX_GIT_REF="$(git branch --show-current)".
#
# Build context: backend/.
#   docker buildx build -f deployment/fly/app/Dockerfile backend
#
# Keep the base digest, uv, the requirements and the copied files equal to
# backend/Dockerfile when the fork is rebased.
ARG PYTHON_IMAGE=docker.io/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

FROM ${PYTHON_IMAGE} AS builder

COPY --from=ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85 /uv /uvx /bin/

# binutils for strip.
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        binutils \
        ca-certificates \
        cmake \
        gcc \
        libc6-dev \
        libxmlsec1-dev \
        pkg-config \
        && \
    rm -rf /var/lib/apt/lists/*

COPY ./requirements/default.txt /tmp/requirements.txt
COPY ./requirements/ee.txt /tmp/ee-requirements.txt
RUN uv pip install --system --no-cache-dir --no-deps --require-hashes \
        -r /tmp/requirements.txt \
        -r /tmp/ee-requirements.txt && \
    rm -rf ~/.cache/uv /tmp/*.txt

# The tokenizers and tiktoken files the api loads, as backend/Dockerfile
# downloads them. HF_HOME and TIKTOKEN_CACHE_DIR put them where the runtime
# stage copies them from.
ENV HF_HOME=/opt/cache/huggingface \
    TIKTOKEN_CACHE_DIR=/opt/cache/tiktoken
RUN python -c "from tokenizers import Tokenizer; \
Tokenizer.from_pretrained('nomic-ai/nomic-embed-text-v1')" && \
    python -c "from tokenizers import Tokenizer; \
Tokenizer.from_pretrained('ibm-granite/granite-embedding-97m-multilingual-r2', revision='835ad14087e140460703cf0fae09f97d469d65c2')" && \
    python -c "import tiktoken; tiktoken.get_encoding('cl100k_base')"

# Remove what the api and mcp never load:
# - Playwright's Node.js driver, since the image has no browser.
# - pip, test suites and __pycache__.
# - hf_xet, which only downloads, and HF_HUB_OFFLINE stops downloads.
# - The Google discovery documents of services that
#   onyx/connectors/google_utils/resources.py does not build.
# Then strip the shared libraries.
WORKDIR /usr/local/lib/python3.13/site-packages
RUN rm -rf playwright/driver pip pip-*.dist-info hf_xet hf_xet-*.dist-info && \
    find . -depth -type d \( -name tests -o -name __pycache__ \) -exec rm -rf {} + && \
    docs=googleapiclient/discovery_cache/documents && \
    find "$docs" -type f -name '*.json' \
        ! -name docs.v1.json \
        ! -name drive.v3.json \
        ! -name admin.directory_v1.json \
        ! -name gmail.v1.json \
        ! -name groupssettings.v1.json \
        -delete && \
    find . -type f -name '*.so*' -exec strip --strip-unneeded {} + && \
    rm -f tornado/test/test.key

FROM ${PYTHON_IMAGE} AS app

LABEL org.opencontainers.image.source="https://github.com/holos-run/onyx-foss" \
      org.opencontainers.image.description="Onyx api and mcp without a browser, for fly deploys of previews on Holos" \
      org.opencontainers.image.licenses="MIT"

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        libjemalloc2 \
        libxmlsec1-openssl \
        && \
    apt-get remove -y --allow-remove-essential perl-base && \
    apt-get autoremove -y && \
    rm -rf /var/lib/apt/lists/*

RUN groupadd -g 1001 onyx && \
    useradd -u 1001 -g onyx -m -s /bin/bash onyx && \
    mkdir -p /var/log/onyx && \
    chown onyx:onyx /var/log/onyx

COPY --from=builder /usr/local/lib/python3.13/site-packages /usr/local/lib/python3.13/site-packages
COPY --from=builder \
    /usr/local/bin/alembic \
    /usr/local/bin/uvicorn \
    /usr/local/bin/
COPY --from=builder /opt/cache /opt/cache

WORKDIR /app
COPY --chown=onyx:onyx ./ee /app/ee
COPY --chown=onyx:onyx ./onyx /app/onyx
COPY --chown=onyx:onyx ./shared_configs /app/shared_configs
COPY --chown=onyx:onyx ./alembic /app/alembic
COPY --chown=onyx:onyx ./alembic_tenants /app/alembic_tenants
COPY --chown=onyx:onyx ./alembic.ini /app/alembic.ini
COPY --chown=onyx:onyx ./static /app/static
COPY --chown=onyx:onyx ./keys /app/keys
COPY --chown=onyx:onyx ./assets /app/assets

ENV PYTHONPATH=/app \
    ONYX_RUNNING_IN_DOCKER="true" \
    DO_NOT_TRACK="true" \
    HF_HOME=/opt/cache/huggingface \
    TIKTOKEN_CACHE_DIR=/opt/cache/tiktoken \
    OPEN_URL_PLAYWRIGHT_FALLBACK_ENABLED="false"

# Write the bytecode of every module the api and mcp import at start, and of
# no other, so a cold start does not compile them: about 20 seconds less.
# litellm imports its chat completion handler, which needs
# litellm.proxy._experimental, only at the first chat. Import it here too, so
# that a prune of a module the chat needs fails the build, not the first chat.
RUN HF_HUB_OFFLINE=1 python -c "import onyx.main, onyx.mcp_server_main" && \
    python -c "import litellm.responses.mcp.chat_completions_handler"

# The branch, tag or version the image came from. ONYX_VERSION is what the
# footer and /api/version show; with no value it is the branch.
ARG ONYX_GIT_REF=
ARG ONYX_COMMIT_SHA=
ARG ONYX_COMMIT_DATE=
ARG ONYX_VERSION=${ONYX_GIT_REF}
ENV ONYX_VERSION=${ONYX_VERSION} \
    ONYX_GIT_REF=${ONYX_GIT_REF} \
    ONYX_COMMIT_SHA=${ONYX_COMMIT_SHA} \
    ONYX_COMMIT_DATE=${ONYX_COMMIT_DATE}

# After every RUN, so the build's own processes do not load it.
ENV LD_PRELOAD=libjemalloc.so.2

CMD ["tail", "-f", "/dev/null"]
