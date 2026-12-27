# syntax=docker/dockerfile:1

# Runner image for Service Factory pipelines executed on the Docker VM.
# Built from the repository root: docker build -f deploy/docker-vm/Dockerfile .
FROM python:3.14-slim

ARG UV_VERSION=0.14.0

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

# Install Docker CLI + Compose plugin from Docker's official Debian apt repository,
# plus a pinned uv release for reproducible locked dependency installation.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gnupg \
    && install -m 0755 -d /etc/apt/keyrings \
    && curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc \
    && chmod a+r /etc/apt/keyrings/docker.asc \
    && . /etc/os-release \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian ${VERSION_CODENAME} stable" > /etc/apt/sources.list.d/docker.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends docker-ce-cli docker-compose-plugin \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir "uv==${UV_VERSION}" \
    && docker --version \
    && docker compose version

WORKDIR /app

# The build context is the repository root; .dockerignore keeps runs, virtualenvs,
# caches, docs/superpowers, screenshots and secrets out of the image.
COPY . /app

RUN uv sync --locked --no-dev \
    && test -x /app/.venv/bin/factory \
    && docker --version \
    && docker compose version

ENV PATH="/app/.venv/bin:${PATH}"

# Smoke-check the baked CLI and template assets without starting a run.
RUN factory --help > /dev/null \
    && python -c "import factory_harness, service_factory; from pathlib import Path; assert (Path(service_factory.__file__).parent / 'templates' / 'golden_path').is_dir()"

CMD ["factory", "--help"]
