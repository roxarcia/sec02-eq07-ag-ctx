# AG-CTX — Agente de Contexto de Negocio

**Proyecto:** Retail Content Factory (Sistema Multiagente de IA para Instagram)  
**Asignatura:** Tópicos Especiales para la Gestión de Datos  
**Agente:** `AG-CTX` (Sección 02 — Equipo 07)  
**Versión del Contrato JSON:** `1.0`

`AG-CTX` actúa como la **Única Fuente de Verdad (*Single Source of Truth*)** del ecosistema multiagente. Recibe el sobre estándar enviado por el Agente Orquestador (`AG-ORQ` — Equipo 05), interpreta la solicitud del usuario exclusivamente como criterio de búsqueda, ejecuta consultas SQL parametrizadas con filtrado estricto de vigencia y disponibilidad, y devuelve un `context_pack` verificable con trazabilidad completa.

---

## Principios de Arquitectura

1. **Agnóstico a la industria (Escenario F6):** El motor descubre dinámicamente categorías, subcategorías, ítems y promociones desde la base de datos según el `business_profile_id`. Cambiar de `BP-001` (*RetailVenture C.A.*) a `BP-002` (*Clínica SaludTotal C.A.*) no requiere modificar código.
2. **Cero alucinaciones y vigencia estricta (Escenario F3):**
   - Promociones filtradas por `is_active = TRUE AND CURRENT_DATE BETWEEN valid_from AND valid_to`.
   - Ítems del catálogo filtrados por `is_available = TRUE AND stock_qty > 0`.
   - Todo hecho entregado en `facts[]` incluye `fact_id`, `source` y `valid_until`. Cualquier dato ausente, vencido o sin stock se reporta explícitamente en `gaps[]`.
3. **Resistencia a inyección de prompts (Escenario F7):** `user_request` se aísla exclusivamente como dato de búsqueda no confiable; ningún texto del usuario puede alterar descuentos, precios o reglas legales.
4. **Auditoría obligatoria:** Cada invocación a `POST /invoke` queda persistida en `ctx_execution_logs`.

---

## Estructura del Proyecto

```text
sec02-eq07-ag-ctx/
├── app/
│   ├── __init__.py
│   ├── main.py          # API FastAPI (GET /health, POST /invoke) + manejo contractual de errores
│   ├── schemas.py       # Modelos Pydantic v2 (Contrato JSON v1.0)
│   ├── database.py      # SQLAlchemy 2.0 (PostgreSQL vía DATABASE_URL o SQLite local automático)
│   ├── ctx_engine.py    # Extracción de intención (Gemini/OpenAI + fallback heurístico) y motor SQL
│   └── etl_loader.py    # Script ETL idempotente (BP-001 desde data/*.csv + BP-002 Clínica SaludTotal)
├── data/                # 6 archivos CSV fuente de RetailVenture C.A.
├── mocks/               # Ejemplos JSON v1.0 de request/response para integración con AG-ORQ
├── tests/
│   └── test_agent.py    # Suite automatizada de 12 pruebas (pytest)
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

---

## Instalación y Ejecución

### 1. Crear entorno virtual e instalar dependencias

```bash
python -m venv .venv
```

En Windows (PowerShell):
```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

En Linux / macOS:
```bash
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configurar variables de entorno (opcional)

```bash
cp .env.example .env
```

- Sin `.env` o sin `DATABASE_URL`, `AG-CTX` usa automáticamente una base de datos SQLite local (`./ag_ctx.db`).
- Para PostgreSQL, configure `DATABASE_URL=postgresql+psycopg://usuario:password@host:5432/nombre_bd`.
- Si no configura `GOOGLE_API_KEY` ni `OPENAI_API_KEY`, el motor utiliza automáticamente el extractor heurístico determinista de respaldo.

### 3. Cargar los datos con el script ETL idempotente

```bash
python -m app.etl_loader
```

Esto crea las 6 tablas relacionales y carga de forma idempotente:
- **`BP-001` (`RetailVenture C.A.`):** 318 productos desde `data/productos.csv` (10 marcados sin stock para pruebas F3), 5 segmentos de audiencia desde `data/clientes.csv`, 4 promociones vigentes + 2 vencidas basadas en `data/campanas_marketing.csv`, y reglas de gobernanza (incluyendo productos con mayor tasa histórica de defectos calculada con `devoluciones.csv` y `transacciones.csv`, y métricas de servicio desde `interacciones_crm.csv`).
- **`BP-002` (`Clínica SaludTotal C.A.`):** Perfil secundario del sector salud con servicios médicos, promociones vigentes/vencidas y restricciones éticas clínicas.

### 4. Levantar la API FastAPI

```bash
uvicorn app.main:app --reload --port 8000
```

Documentación interactiva OpenAPI disponible en `http://localhost:8000/docs`.

---

## Endpoints y Ejemplos de Uso

### Chequeo de salud (`GET /health`)

```bash
curl http://localhost:8000/health
```

### Invocación principal (`POST /invoke`)

```bash
curl -X POST http://localhost:8000/invoke \
  -H "Content-Type: application/json" \
  -d @mocks/request_bp001_deportes.json
```

En `mocks/` se incluyen los ejemplos JSON v1.0 listos para el equipo Orquestador (`AG-ORQ`):
- `mocks/request_bp001_deportes.json` y `mocks/response_bp001_deportes.json`
- `mocks/request_bp002_clinica.json` y `mocks/response_bp002_clinica.json`
- `mocks/response_error_data_not_found.json`
- `mocks/response_error_invalid_input.json`

---

## Pruebas Automatizadas

Ejecutar la suite completa con `pytest`:

```bash
pytest -v
```

La suite cubre los 10 escenarios obligatorios de `SPEC.md` más pruebas de idempotencia del ETL y manejo de `LLM_ERROR` / fallback resiliente (12 pruebas en total).
