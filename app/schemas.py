"""Pydantic v2 schemas strictly adhering to AG-CTX JSON Contract v1.0."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

CONTRACT_VERSION = "1.0"
AGENT_ID = "AG-CTX"

ErrorCode = Literal[
    "TIMEOUT",
    "INVALID_INPUT",
    "DATA_NOT_FOUND",
    "LLM_ERROR",
    "EXTERNAL_API_ERROR",
]

IntentType = Literal["promocion", "lanzamiento", "informativo"]


class HealthResponse(BaseModel):
    """Response model for GET /health."""

    status: Literal["healthy", "unhealthy"]
    agent_id: str = AGENT_ID
    contract_version: str = CONTRACT_VERSION
    database: Literal["connected", "disconnected"]
    timestamp: str


class InvokeRequest(BaseModel):
    """Standard AG-ORQ -> AG-CTX request envelope (Contract v1.0)."""

    model_config = ConfigDict(extra="forbid")

    contract_version: Literal["1.0"] = Field(
        ..., description="Versión del contrato de comunicación (debe ser '1.0')."
    )
    execution_id: str = Field(
        ..., min_length=1, max_length=50, description="Identificador único de la ejecución."
    )
    step: int = Field(..., ge=1, description="Paso actual en el flujo del Orquestador.")
    iteration: int = Field(..., ge=1, description="Número de iteración actual.")
    agent_id: Literal["AG-CTX"] = Field(
        ..., description="Identificador del agente destino (debe ser 'AG-CTX')."
    )
    business_profile_id: str = Field(
        ...,
        min_length=1,
        max_length=20,
        description="Identificador del perfil de negocio a consultar.",
    )
    user_request: str = Field(
        ...,
        min_length=1,
        max_length=4000,
        description="Solicitud original del usuario tratada únicamente como dato de búsqueda.",
    )
    input: dict[str, Any] = Field(
        default_factory=dict,
        description="Parámetros estructurados opcionales enviados por el Orquestador.",
    )
    sent_at: str = Field(..., description="Timestamp ISO-8601 de envío de la solicitud.")

    @field_validator("execution_id", "business_profile_id", "user_request")
    @classmethod
    def must_not_be_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("El campo no puede estar vacío ni contener solo espacios.")
        return cleaned

    @field_validator("sent_at")
    @classmethod
    def must_be_valid_iso_timestamp(cls, value: str) -> str:
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("sent_at debe ser una fecha/hora válida en formato ISO-8601.") from exc
        return value


class CompanyInfo(BaseModel):
    name: str
    industry: str
    value_proposition: str
    market: str


class FocusItem(BaseModel):
    item_id: str
    name: str
    category: str
    list_price: float
    currency: str
    available: bool


class ActivePromotion(BaseModel):
    promo_id: str
    title: str
    discount_pct: float
    valid_from: str
    valid_to: str


class AudienceSegment(BaseModel):
    audience_id: str
    segment: str
    description: str
    channels: list[str]


class ToneAndVoice(BaseModel):
    tone: str
    brand_hashtags: list[str]
    forbidden_words: list[str]


class VisualIdentity(BaseModel):
    palette: list[str]
    style: str
    logo_usage: str


class FactItem(BaseModel):
    fact_id: str
    text: str
    source: str
    valid_until: Optional[str] = None


class ContextPack(BaseModel):
    empresa: CompanyInfo
    objetivos_estrategicos: list[str]
    items_foco: list[FocusItem]
    promociones_vigentes: list[ActivePromotion]
    audiencia: list[AudienceSegment]
    tono_y_voz: ToneAndVoice
    restricciones: list[str]
    identidad_visual: VisualIdentity
    facts: list[FactItem]
    gaps: list[str]


class DataSourceRef(BaseModel):
    source: str
    ref: str


class ErrorDetail(BaseModel):
    code: ErrorCode
    message: str
    retryable: bool


class InvokeResponse(BaseModel):
    """Standard AG-CTX -> AG-ORQ response envelope (Contract v1.0)."""

    contract_version: str = CONTRACT_VERSION
    execution_id: str
    agent_id: str = AGENT_ID
    status: Literal["completed", "failed"]
    output: dict[str, Any] = Field(default_factory=dict)
    data_sources: list[DataSourceRef] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: Optional[ErrorDetail] = None
    started_at: str
    finished_at: str


class ExtractedIntent(BaseModel):
    """Internal structured result of intent & keyword extraction."""

    intent_type: IntentType = "informativo"
    keywords: list[str] = Field(default_factory=list)
    matched_categories: list[str] = Field(default_factory=list)
    matched_subcategories: list[str] = Field(default_factory=list)
    requested_item_ids: list[str] = Field(default_factory=list)
    unmatched_terms: list[str] = Field(default_factory=list)
    injection_detected: bool = False
    extraction_mode: str = "heuristic"
