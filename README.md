# ube-copilot-hitl

Estructura base del proyecto en Python gestionado con `uv`, FastAPI, logging estructurado en JSON (`loguru`), métricas Prometheus (`/metrics`) e infraestructura local con Docker Compose (PostgreSQL + pgvector, Redis, Prometheus y Grafana).

## Estructura del proyecto

```text
.
├── .env.example
├── Dockerfile
├── docker-compose.yml
├── pyproject.toml
├── uv.lock
├── infra/
│   ├── grafana/provisioning/datasources/prometheus.yml
│   ├── postgres/init/01-pgvector.sql
│   └── prometheus/prometheus.yml
├── src/
│   └── ube_copilot_hitl/
│       ├── config.py
│       ├── logging.py
│       ├── main.py
│       └── metrics.py
└── tests/
    └── test_app.py
```

## Configuración de entorno

Copia `.env.example` a `.env` en la raíz del proyecto y ajusta los secretos:

```bash
cp .env.example .env
```

Por ahora `/api/*` y la consola HITL no piden autenticación (`HITL_AUTH_ENABLED=false`): úsalos solo en local. El login con usuario y contraseña está pendiente antes de pasar a `LIVE` o exponer el servicio.

`.env` está excluido de Git mediante `.gitignore`.

## Desarrollo local con `uv`

```bash
uv sync
uv run uvicorn ube_copilot_hitl.main:app --reload --no-access-log
```

## Levantar el stack con Docker Compose

```bash
docker compose up --build -d
```

Servicios expuestos por defecto:

- **API FastAPI**: `http://localhost:8000`
  - Healthcheck: `http://localhost:8000/health`
  - Métricas Prometheus: `http://localhost:8000/metrics`
- **PostgreSQL + pgvector**: `localhost:5432`
- **Redis**: `localhost:6379`
- **Prometheus**: `http://localhost:9090`
- **Grafana**: `http://localhost:3000` (datasource Prometheus aprovisionado automáticamente)

## Pruebas y calidad

```bash
uv run pytest
uv run ruff check .
```

## Actualizar catalogo

Para re-ejecutar el pipeline con otra versión del catálogo:

```uv run python -m app.rag.pipeline --pdf data/catalogs/Catalogo_Carreras_UBE_Noviembre_2026_v2.pdf --version-tag ube-2026-11-v2```