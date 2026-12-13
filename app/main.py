"""FastAPI REST API for AG-CTX (Agente de Contexto de Negocio - Contract v1.0)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.ctx_engine import now_iso, process_context_request
from app.database import check_db_connection, get_db, init_db
from app.schemas import (
    AGENT_ID,
    CONTRACT_VERSION,
    ErrorDetail,
    HealthResponse,
    InvokeRequest,
    InvokeResponse,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Ensure relational tables exist on application startup."""
    init_db()
    yield


app = FastAPI(
    title="AG-CTX — Agente de Contexto de Negocio",
    description=(
        "Única Fuente de Verdad (Single Source of Truth) del ecosistema multiagente "
        "Retail Content Factory. Contrato JSON v1.0, agnóstico a la industria."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Return HTTP 422 with a Contract v1.0 error envelope (INVALID_INPUT)."""
    timestamp = now_iso()
    execution_id = "UNKNOWN"
    try:
        raw_body: Any = await request.json()
        if isinstance(raw_body, dict) and raw_body.get("execution_id"):
            execution_id = str(raw_body["execution_id"])[:50]
    except Exception:
        pass

    error_details = "; ".join(
        f"{'.'.join(str(loc) for loc in err.get('loc', ()))}: {err.get('msg', 'invalid')}"
        for err in exc.errors()
    )
    payload = InvokeResponse(
        contract_version=CONTRACT_VERSION,
        execution_id=execution_id,
        agent_id=AGENT_ID,
        status="failed",
        output={},
        data_sources=[],
        warnings=[],
        error=ErrorDetail(
            code="INVALID_INPUT",
            message=f"Payload inválido según contrato v1.0: {error_details}",
            retryable=False,
        ),
        started_at=timestamp,
        finished_at=timestamp,
    )
    return JSONResponse(
        status_code=getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", 422),
        content=payload.model_dump(),
    )


@app.get("/health", response_model=HealthResponse, tags=["System"])
def health_check(db: Session = Depends(get_db)) -> JSONResponse:
    """Verify service health and active database connectivity."""
    db_ok = check_db_connection(db)
    response_body = HealthResponse(
        status="healthy" if db_ok else "unhealthy",
        agent_id=AGENT_ID,
        contract_version=CONTRACT_VERSION,
        database="connected" if db_ok else "disconnected",
        timestamp=now_iso(),
    )
    code = status.HTTP_200_OK if db_ok else status.HTTP_503_SERVICE_UNAVAILABLE
    return JSONResponse(status_code=code, content=response_body.model_dump())


@app.post("/invoke", response_model=InvokeResponse, tags=["Agent"])
def invoke_agent(request: InvokeRequest, db: Session = Depends(get_db)) -> InvokeResponse:
    """Process an AG-ORQ request and return a verified, date-filtered context_pack."""
    return process_context_request(request, db)
