# syntax=docker/dockerfile:1

FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /uvx /bin/

WORKDIR /app

# Instalar dependencias primero para aprovechar cache de capas
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project

# Copiar código fuente e instalar el proyecto
COPY src ./src
COPY app ./app
# Catálogo RAG procesado (CATALOG_DATA_DIR=data/processed, relativo a /app)
COPY data/processed ./data/processed
RUN uv sync --frozen --no-dev

# Usuario no root
RUN useradd --create-home --shell /bin/bash appuser \
    && chown -R appuser:appuser /app
USER appuser

ENV PATH="/app/.venv/bin:$PATH"

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["uvicorn", "ube_copilot_hitl.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
