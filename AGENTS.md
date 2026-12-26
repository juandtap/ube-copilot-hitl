# Memoria técnica — ube-copilot-hitl

## 1. Propósito y objetivo del MVP
- Copilot comercial por WhatsApp para UBE: clasifica intención, consulta el catálogo RAG y prepara respuestas cortas.
- Flujo de seguridad: `SHADOW` primero (observar y generar borradores sin envío); luego `LIVE` solo con allowlist y validación operativa.
- Escalar a HITL por excepción: `RULE_BLOCK`, `HIGH_INTENT`, `USER_REQUEST` y `LOW_CONFIDENCE`.
- Precedencia operativa: un programa cerrado o sin cupo conserva `RULE_BLOCK` aunque el mensaje incluya lenguaje de inscripción/pago; luego se evalúan demás categorías.
- En LIVE, un escalado nunca envía respuesta automática.
- Razones críticas conocidas: `auditoria_control_gestion_derivar`, `programa_especial_enfermeria_sin_cupo`, `programa_cerrado`, `bloqueo_comercial`, `cierre_pago_matricula`, `pide_humano`, `precio_no_verificado`, `sin_evidencia_directa` y fallos/baja evidencia/confianza.

## 2. Stack y arquitectura
- Backend Python 3.12: FastAPI, Pydantic Settings, Loguru, Prometheus client, Uvicorn.
- Docker Compose: app, Redis 7, Postgres 16 + pgvector, Prometheus 3, Grafana 11 y UI Nginx/Vite.
- Redis implementa dedup por `event_id`, debounce de mensajes, cola pendiente, estados de hilo y lock atómico con compare-and-delete.
- Postgres mantiene `handoff_tickets`, `curation_queue` y `approved_faqs`; Redis conserva estados de hilo y colas/debounce según sus volúmenes AOF.
- Frontend: React 18, TypeScript, Vite 6, Tailwind y componentes locales Radix-style.
- Catálogo RAG local: `data/processed/ube-2026-11-v2`, versión por `CATALOG_VERSION_TAG`; archivos principales `programs.jsonl`, `academic_chunks.jsonl`, políticas/precios y guiones de estilo.
- Búsqueda híbrida BM25 + TF/coseno sobre el catálogo. Los guiones de estilo solo sirven como referencia y no se indexan como precios.
- LLM: `OpenAICompatibleLLMClient` vía Chat Completions con JSON; admite un endpoint compatible, incluido Gemini, usando `gemini-3.5-flash-lite` como modelo esperado en las variables/configuración de despliegue.
- Si no hay `LLM_API_KEY`, `CopilotRouterWriter` usa `RuleBasedFallbackLLMClient` determinístico.

## 3. Convenciones y reglas críticas de negocio
- Nunca activar `LIVE` ni probar envíos a clientes reales sin verificar `SEND_MODE=SHADOW` y `ALLOWED_TEST_NUMBERS`.
- `ALLOWED_TEST_NUMBERS` normaliza teléfonos al formato internacional sin `+`; si está vacío en LIVE, no se permite envío.
- Antes de operaciones externas debe protegerse allowlist, dedup, debounce, estado del hilo y lock. Never bypass.
- Siempre escalar sin envío automático:
  - `Auditoría y Control de Gestión`: derivar y ofrecer alternativas vigentes.
  - `Programa especial en Licenciatura en Enfermería`: sin cupo; registrar lista de espera, sin inscribir.
- Writer: respuesta de 2–4 líneas cortas, humana y directa. Strip/evitar intros robóticas como “soy un bot/IA/asistente virtual”.
- Usar datos exactos del catálogo; no inventar precios, cupos, duración o modalidad.
- No leer, imprimir ni commitear secretos reales de `.env`. `.env` y `ui/.env` están excluidos por `.gitignore`; usar únicamente `.env.example` como plantilla.
- Estados de hilo: `AUTO_ACTIVE` permite el bot; `HUMAN_LOCKED` cancela debounce y bloquea nuevos jobs hasta `release_thread()`.

## 4. Estado actual y fixes recientes
- Git limpio al 2026-12-22; HEAD `main` en `5cfc049`.
- Commits recientes relevantes: fix de `httpx`/Docker/stack SHADOW; UI HITL; router/HITL; webhook/allowlist/dedup/debounce.
- `httpx>=0.29.0` en el backend y cliente HTTP compatible con OpenAI/Gemini.
- `llm.py` incluye hasta 3 reintentos, backoff, extracción tolerante de objeto JSON (incluye bloques ```json```) y validación Pydantic.
- `App.tsx` y `TicketsTab.tsx` usan polling cada 5 segundos; el polling no sobrescribe borradores sucios o el textarea enfocado.
- `App.tsx` pausa el refresco con pestaña oculta y evita aplicar respuestas obsoletas después de mutaciones locales.
- Endpoints disponibles: `/health`, `/metrics`, `/webhooks/whatsapp`, `/api/tickets`, `/api/threads/{id}/{take|release|state}`, `/api/curation`, `/api/faqs`.
- Métricas cubren HTTP, dedup/allowlist, locks, latencia webhook/proceso, envíos, auto-respuestas, escalados y errores LLM.
- UI compila (`npm run build`) correctamente.
- Suite Python verificada: `110 passed, 1 skipped` con `uv run pytest`; la integración PostgreSQL se ejecuta si `TEST_POSTGRES_DATABASE_URL` está definida.
- `ruff check .` pasa sin errores.
- `SHADOW`: las auto-respuestas solo registran el borrador en el log; los tickets (`draft`) se crean únicamente para escalados.
- `/health` informa `persistence.backend` (`postgres`/`memory`, fijado al arrancar), `persistence.available` (`SELECT 1` en vivo, máx. 2 s), `catalog` y `warnings`; devuelve `degraded` (HTTP 200) si PostgreSQL cae, si se usa memoria fuera de tests o si falta el catálogo.
- `/api/*` está abierto en local (`HITL_AUTH_ENABLED=false`), sin API key. Toda la protección pasa por `get_current_user` en `api.py`, punto de extensión para el login; con `true` responde 503 porque el login aún no existe. La UI ya envía `credentials: "include"`.
- Debounce: al arrancar se reprograman los `wa:pending:*` de Redis (teléfono en `wa:debounce_phone:*`), respetando allowlist, `HUMAN_LOCKED` y lock. Los mensajes se retiran de Redis tras registrar el resultado (en LIVE, justo antes del envío); `ticket_id` = `job_id`.
- Precios: ante consultas de precio/inversión/costos, el writer recibe `raw_pricing_text` literal; `schedule_text` va siempre. Usar `raw_pricing_text` y no `discounts_text`, que está cortado en el catálogo.
- Evidencia de precios: los chunks RAG no contienen montos. El router LLM recibe `published_pricing` por candidato y, si aun así reporta que faltan precios, `_catalog_covers_missing_price` lo contrasta con `pricing`/`raw_pricing_text`. Sigue escalando si el dato faltante no es de precios o si piden un rubro no publicado (p. ej. total `null`).
- `handoff_reason` es siempre un código fijo (es etiqueta de Prometheus). La explicación del LLM va en el campo `missing_evidence_reason` del log `copilot_decision` y en el resumen del ticket (`Evidencia faltante: ...`).
- `pide_humano` usa `asks_for_human` (`llm.py`), compartida por el router de reglas y los guardrails; ignora "Talento Humano", que es nombre de una maestría.
- Anti-alucinación de montos (`copilot/price_guard.py`): tras el writer, todo monto en USD del borrador debe estar en `pricing`/`raw_pricing_text` o en los chunks recuperados del mismo programa; si no, escala con `precio_no_verificado` (`LOW_CONFIDENCE`) y registra `copilot_unverified_price`. Un escalado previo conserva su motivo. No detecta montos sin moneda (`cuota 120`), en palabras, ni un monto real asignado al rubro equivocado. Si se agregan FAQs a la evidencia del writer, incluirlas también en `allowed_usd_amounts`.
- La imagen Docker incluye `data/processed`; actualizar el catálogo requiere reconstruir `app`.
- Persistencia: `handoff_tickets`, `curation_queue` y `approved_faqs` usan PostgreSQL fuera de tests; tests usan memoria explícitamente.

## 5. Pendientes / próximos pasos
1. Validar end-to-end en el stack Docker una auto-respuesta en `SHADOW` (log `send_mode_shadow_auto_reply_logged` con `draft_reply`, sin envío ni ticket; ya cubierto por tests) y la persistencia tras reiniciar `app`.
2. Subir `DEBOUNCE_TTL_SECONDS` de 20 a 60–180 segundos tras evaluar UX y carga (también ajustar esperas de pruebas).
3. Conectar el sender real de WhatsApp Business y validar firmas/token, reintentos y errores antes de LIVE.
4. **Bloqueante antes de LIVE o de exponer el servicio:** implementar login con usuario y contraseña en `get_current_user` (cookie HttpOnly o JWT; argon2/bcrypt en PostgreSQL) y activar `HITL_AUTH_ENABLED`.
5. Pasar a LIVE solo con allowlist, número real excluido por defecto, logs y rollback inmediato a SHADOW/OFF.
6. Añadir/activar pruebas de integración para el endpoint real de Gemini y el webhook real de Meta.

## 6. Comandos rápidos
```bash
# Levantar stack
docker compose up --build -d

# Desarrollo backend/ejecución local
uv sync
uv run uvicorn ube_copilot_hitl.main:app --reload --no-access-log

# Pruebas y calidad
uv run pytest
uv run ruff check .

# Build UI
cd ui && npm run build

# Probar salud y métricas
curl -s http://localhost:8000/health
curl -s http://localhost:8000/metrics | grep -E 'whatsapp_|copilot_|http_requests'
docker compose logs --tail=200 app | grep -vE '/health|/metrics'

# Webhook sandbox con event_id y thread_id nuevos
STAMP=$(date +%s%N)
curl -X POST http://localhost:8000/webhooks/whatsapp \
  -H 'Content-Type: application/json' \
  -d "{\"event_id\":\"evt-$STAMP\",\"thread_id\":\"wa:test-$STAMP\",\"from\":\"593984239035\",\"text\":\"¿Cuál es el precio de Economía?\"}"

# Consultar estado/handoff
curl http://localhost:8000/api/threads/wa:test-$STAMP/state
curl http://localhost:8000/api/tickets
```

Nota: sustituir ambos ID en pruebas manuales por valores nuevos; no usar el webhook real ni LIVE con números no incluidos en la allowlist.
