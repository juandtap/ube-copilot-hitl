# GitHub Copilot

Antes de analizar, proponer cambios o generar código, lee `AGENTS.md` en la raíz del repositorio.
Respeta las reglas de SHADOW/allowlist, los estados Redis HITL y las convenciones de tono del writer.
No expongas secretos.
Persistencia: tickets, curación y FAQs viven en PostgreSQL (`persistence.py`); Redis guarda estados de hilo, dedup, debounce y locks. La memoria solo se usa en tests o como fallback degradado, visible en `/health`.
En `SHADOW`, una auto-respuesta válida solo se registra en el log; únicamente los escalados crean ticket.
