# API image: the FastAPI app over the research graph. No model runs in the container;
# it calls the LLM, embedding and rerank APIs, MySQL and Qdrant over the network.
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_NO_DEV=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Dependencies first, from the lockfile alone, so this layer is rebuilt only when uv.lock changes.
COPY pyproject.toml uv.lock .python-version ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-install-project

# Then the project itself. uv installs it editable, because the code finds configs/ relative to /app/src.
COPY src ./src
COPY configs ./configs
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked

# Run as an unprivileged user; data/logs is the only place the app writes.
RUN useradd --create-home --uid 1000 sectra && mkdir -p data/logs && chown -R sectra:sectra data
USER sectra

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)" || exit 1

# One worker: the rate limiter and the caches live in process memory.
CMD ["uvicorn", "sectra.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
