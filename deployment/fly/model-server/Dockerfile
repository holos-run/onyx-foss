# The Onyx model server for fly and Substrate, built like backend/Dockerfile.model_server
# with two changes:
#
# - torch is the CPU build. The CUDA build makes an amd64 image of about 4.4 GB
#   compressed, over the 4096 MB that machines-api copies, and Substrate has no GPU.
# - The default embedding model is baked into HF_HOME itself, not into
#   temp_huggingface, so a cold start neither copies nor downloads it.
#
# Build context: backend/ (the image reads requirements, model_server, shared_configs
# and some onyx modules, as Dockerfile.model_server does).
#   docker buildx build -f deployment/fly/model-server/Dockerfile backend
#
# Keep the base digest, uv, the copied files and the model revision equal to
# Dockerfile.model_server when the fork is rebased.
ARG PYTHON_IMAGE=docker.io/library/python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

FROM ${PYTHON_IMAGE} AS builder

ENV ONYX_RUNNING_IN_DOCKER="true" \
    HF_HOME=/app/.cache/huggingface \
    VIRTUAL_ENV=/app/.venv \
    PATH="/app/.venv/bin:$PATH" \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON_PREFERENCE=only-system

COPY --from=ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85 /uv /uvx /bin/

RUN uv venv /app/.venv --python 3.13 && \
    mkdir -p /app/.cache/huggingface /var/log/onyx && \
    printf 'onyx:x:1001:\n' >> /etc/group && \
    printf 'onyx:x:1001:1001::/home/onyx:/usr/sbin/nologin\n' >> /etc/passwd

COPY ./requirements/model_server.txt /tmp/requirements.txt

# torch for CPU, at the version requirements/model_server.txt pins, by hash. Its
# other dependencies (filelock, sympy, networkx, jinja2, fsspec, setuptools,
# typing-extensions) are in model_server.txt already.
ARG TORCH_CPU_WHEEL="torch @ https://download.pytorch.org/whl/cpu/torch-2.9.1%2Bcpu-cp313-cp313-manylinux_2_28_x86_64.whl --hash=sha256:39b3dff6d8fba240ae0d1bede4ca11c2531ae3b47329206512d99e17907ff74b"
RUN grep -q '^torch==2\.9\.1 ' /tmp/requirements.txt || \
        { echo "requirements/model_server.txt no longer pins torch 2.9.1; update TORCH_CPU_WHEEL" >&2; exit 1; } && \
    printf '%s\n' "${TORCH_CPU_WHEEL}" > /tmp/torch-cpu.txt && \
    uv pip install --python /app/.venv/bin/python --no-cache-dir --no-deps --require-hashes \
        -r /tmp/torch-cpu.txt && \
    rm -rf ~/.cache/uv

# Everything else, without torch, triton and the nvidia CUDA wheels. awk keeps each
# package block whole (the package line and its --hash lines).
RUN awk '/^[[:alnum:]]/ { keep = ($0 !~ /^(torch|nvidia-[a-z0-9-]+|triton)==/) } keep' /tmp/requirements.txt \
        > /tmp/requirements-cpu.txt && \
    uv pip install --python /app/.venv/bin/python --no-cache-dir --no-deps --require-hashes \
        -r /tmp/requirements-cpu.txt && \
    rm -rf ~/.cache/uv /tmp/*.txt

# The default embedding model at its pinned revision. The name and revision must
# match shared_configs/embedding_models.py.
RUN python -c "from sentence_transformers import SentenceTransformer; \
SentenceTransformer(model_name_or_path='ibm-granite/granite-embedding-97m-multilingual-r2', \
revision='835ad14087e140460703cf0fae09f97d469d65c2', trust_remote_code=False);" && \
    python -c "import torch; assert not torch.cuda.is_available() and '+cpu' in torch.__version__, torch.__version__"

FROM ${PYTHON_IMAGE} AS final

LABEL org.opencontainers.image.source="https://github.com/holos-run/onyx-foss" \
      org.opencontainers.image.description="Onyx model server, CPU torch, with granite-embedding-97m-multilingual-r2 baked in, for fly deploys on Holos" \
      org.opencontainers.image.licenses="MIT"

WORKDIR /app

ENV ONYX_RUNNING_IN_DOCKER="true" \
    HF_HOME=/app/.cache/huggingface \
    HOME=/app/.cache/huggingface \
    HF_HUB_OFFLINE=1 \
    PYTHONPATH=/app \
    VIRTUAL_ENV=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

COPY --from=builder /etc/passwd /etc/passwd
COPY --from=builder /etc/group /etc/group
COPY --from=builder --chown=1001:1001 /app/.venv /app/.venv
COPY --from=builder --chown=1001:1001 /app/.cache/huggingface /app/.cache/huggingface
COPY --from=builder --chown=1001:1001 /var/log/onyx /var/log/onyx

# The files Dockerfile.model_server copies.
COPY --chown=1001:1001 ./onyx/utils/logger.py /app/onyx/utils/logger.py
COPY --chown=1001:1001 ./onyx/utils/platform_utils.py /app/onyx/utils/platform_utils.py
COPY --chown=1001:1001 ./onyx/utils/middleware.py /app/onyx/utils/middleware.py
COPY --chown=1001:1001 ./onyx/utils/tenant.py /app/onyx/utils/tenant.py
COPY --chown=1001:1001 ./onyx/configs/__init__.py /app/onyx/configs/__init__.py
COPY --chown=1001:1001 ./onyx/configs/sentry.py /app/onyx/configs/sentry.py
COPY --chown=1001:1001 ./onyx/__init__.py /app/onyx/__init__.py
COPY --chown=1001:1001 ./shared_configs /app/shared_configs
COPY --chown=1001:1001 ./model_server /app/model_server

ARG ONYX_VERSION=0.0.0-dev
ENV ONYX_VERSION=${ONYX_VERSION}

USER onyx

CMD ["python", "-m", "model_server"]
