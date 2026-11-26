# Built by docker/docker-compose.yml (context: the repository root).

# Python of the image; the project supports 3.10 and newer (pyproject.toml).
ARG PYTHON_VERSION=3.12

# ---------- dependencies ----------
FROM python:${PYTHON_VERSION}-slim-trixie AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11.22 /uv /bin/uv

# C compiler for dependencies without a wheel for this Python yet (on a new
# Python release, e.g. zstandard on 3.15). Builder stage only.
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libc6-dev \
    && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app

# Optional dependency groups from pyproject.toml, comma or space separated:
# the vector DB and embedding provider clients this image needs, or "all".
ARG PAGELORE_EXTRAS="sentence-transformers"

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    set -eu; \
    flags=""; \
    for extra in $(echo "$PAGELORE_EXTRAS" | tr ',' ' '); do \
        if [ "$extra" = "all" ]; then flags="$flags --all-extras"; \
        else flags="$flags --extra $extra"; fi; \
    done; \
    uv sync --frozen --no-dev --no-install-project $flags

# ---------- runtime ----------
FROM python:${PYTHON_VERSION}-slim-trixie

# Optional system programs (Debian package names, space separated) for the
# file types that need one, e.g.
#   tesseract-ocr tesseract-ocr-ara   OCR of images and scanned PDFs (+ the ocr extra)
#   libreoffice-core                  legacy .doc / .xls / .ppt (large: ~400 MB)
ARG SYSTEM_PACKAGES=""
RUN if [ -n "$SYSTEM_PACKAGES" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends $SYSTEM_PACKAGES \
        && rm -rf /var/lib/apt/lists/*; \
    fi

RUN useradd --create-home --uid 1000 pagelore

COPY --from=builder /app/.venv /app/.venv
COPY src /app/src
COPY --chmod=755 docker/pagelore/entrypoint.sh /app/entrypoint.sh

# Embedded vector DBs, uploaded files and downloaded models live in volumes
# mounted here.
RUN mkdir -p /app/src/assets/database /app/src/assets/files /home/pagelore/.cache \
    && chown -R pagelore:pagelore /app/src/assets /home/pagelore/.cache

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER pagelore
WORKDIR /app/src
EXPOSE 8000

# Runs the Alembic migrations, then the command.
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
