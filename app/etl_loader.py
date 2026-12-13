"""Idempotent ETL loader for AG-CTX business profiles (BP-001 from CSVs + BP-002 synthetic health)."""

from __future__ import annotations

import collections
import csv
import json
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session, sessionmaker

from app.database import (
    PROJECT_ROOT,
    Audience,
    BrandGovernance,
    BusinessProfile,
    CatalogItem,
    Promotion,
    engine as default_engine,
    init_db,
)

DATA_DIR = PROJECT_ROOT / "data"

# Deterministic set of 10 products intentionally set to out-of-stock (is_available=False, stock_qty=0)
# to validate strict availability/stock filtering across categories (Scenario F3).
OUT_OF_STOCK_ITEM_IDS: tuple[str, ...] = (
    "PRD0001",  # Electrónica
    "PRD0010",  # Electrónica
    "PRD0054",  # Ropa_y_Calzado
    "PRD0107",  # Hogar_y_Deco
    "PRD0115",  # Hogar_y_Deco
    "PRD0160",  # Alimentos_y_Bebidas
    "PRD0213",  # Deportes
    "PRD0214",  # Deportes
    "PRD0266",  # Belleza_y_Salud
    "PRD0267",  # Belleza_y_Salud
)

SEGMENT_INTERESTS: dict[str, str] = {
    "Frecuente": "Adultos con compras recurrentes interesados en deporte, tecnología y bienestar familiar",
    "Premium": "Clientes de alto ticket enfocados en lanzamientos, calidad superior y experiencias exclusivas",
    "Nuevo": "Compradores recientes explorando catálogo multidepartamental y ofertas de bienvenida",
    "Esporádico": "Compradores sensibles a promociones estacionales y liquidaciones de fin de semana",
    "Inactivo": "Clientes con baja actividad reciente susceptibles a campañas de reactivación",
}

SEGMENT_ORDER = ("Frecuente", "Premium", "Nuevo", "Esporádico", "Inactivo")


def _normalize_channel(raw: str) -> str:
    """Normalize CSV channel labels to clean snake_case tokens without accents."""
    decomposed = unicodedata.normalize("NFKD", raw.strip().lower())
    ascii_only = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return ascii_only.replace(" ", "_")


def _read_csv(path: Path) -> list[dict[str, str]]:
    with open(path, mode="r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _compute_high_defect_products(
    transacciones_rows: list[dict[str, str]],
    devoluciones_rows: list[dict[str, str]],
    top_n: int = 5,
) -> list[tuple[str, int, int, float]]:
    """Compute top products with the highest defective-return rate from transacciones + devoluciones."""
    trx_to_product = {row["transaccion_id"]: row["producto_id"] for row in transacciones_rows}
    sales_by_product = collections.Counter(row["producto_id"] for row in transacciones_rows)
    defects_by_product: collections.Counter[str] = collections.Counter()

    for dev in devoluciones_rows:
        if dev.get("motivo") == "Producto_defectuoso":
            product_id = trx_to_product.get(dev.get("transaccion_id", ""))
            if product_id:
                defects_by_product[product_id] += 1

    rates: list[tuple[str, int, int, float]] = []
    for product_id, defect_count in defects_by_product.items():
        total_sales = sales_by_product.get(product_id, 0)
        if total_sales >= 10:
            rates.append((product_id, defect_count, total_sales, defect_count / total_sales))

    rates.sort(key=lambda item: (-item[3], -item[1], item[0]))
    return rates[:top_n]


def _compute_crm_metrics(crm_rows: list[dict[str, str]]) -> dict[str, float]:
    """Summarize complaint share and average response hours from interacciones_crm.csv."""
    total = len(crm_rows)
    if total == 0:
        return {"complaint_pct": 0.0, "unresolved_pct": 0.0, "avg_response_hrs": 0.0}

    complaints = sum(1 for r in crm_rows if r.get("tipo") == "queja")
    unresolved = sum(1 for r in crm_rows if r.get("resolucion") in {"sin_resolver", "escalado"})
    response_times = [float(r["tiempo_respuesta_hrs"]) for r in crm_rows if r.get("tiempo_respuesta_hrs")]
    avg_resp = sum(response_times) / len(response_times) if response_times else 0.0

    return {
        "complaint_pct": round((complaints / total) * 100, 1),
        "unresolved_pct": round((unresolved / total) * 100, 1),
        "avg_response_hrs": round(avg_resp, 1),
    }


def _extract_historical_discounts(campanas_rows: list[dict[str, str]]) -> set[int]:
    """Collect historical integer discount percentages (e.g. 10, 15, 20, 25) from campanas_marketing.csv."""
    found: set[int] = set()
    for row in campanas_rows:
        try:
            pct = int(round(float(row["descuento_ofrecido"]) * 100))
        except (KeyError, ValueError):
            continue
        if pct > 0:
            found.add(pct)
    return found


def _clear_profile_data(session: Session, business_profile_id: str) -> None:
    """Idempotently remove existing child rows for a business profile before reloading."""
    session.execute(delete(CatalogItem).where(CatalogItem.business_profile_id == business_profile_id))
    session.execute(delete(Promotion).where(Promotion.business_profile_id == business_profile_id))
    session.execute(delete(Audience).where(Audience.business_profile_id == business_profile_id))
    session.execute(delete(BrandGovernance).where(BrandGovernance.business_profile_id == business_profile_id))
    session.execute(delete(BusinessProfile).where(BusinessProfile.business_profile_id == business_profile_id))
    session.flush()


def load_bp001_retailventure(session: Session, data_dir: Path, today: date) -> dict[str, int]:
    """Load BP-001 (RetailVenture C.A.) from the 6 CSV files in data/."""
    bp_id = "BP-001"
    _clear_profile_data(session, bp_id)

    productos_rows = _read_csv(data_dir / "productos.csv")
    clientes_rows = _read_csv(data_dir / "clientes.csv")
    campanas_rows = _read_csv(data_dir / "campanas_marketing.csv")
    devoluciones_rows = _read_csv(data_dir / "devoluciones.csv")
    transacciones_rows = _read_csv(data_dir / "transacciones.csv")
    crm_rows = _read_csv(data_dir / "interacciones_crm.csv")

    session.add(
        BusinessProfile(
            business_profile_id=bp_id,
            company_name="RetailVenture C.A.",
            industry="Retail Multidepartamental",
            value_proposition="Variedad, calidad y precios competitivos para toda la familia",
            country_market="Venezuela",
            is_active=True,
        )
    )
    session.flush()

    # 1. Catalog items from productos.csv (318 products, 10 marked out-of-stock)
    out_of_stock_set = set(OUT_OF_STOCK_ITEM_IDS)
    catalog_objects: list[CatalogItem] = []
    for idx, row in enumerate(productos_rows, start=1):
        item_id = row["producto_id"].strip()
        is_oos = item_id in out_of_stock_set
        stock_qty = 0 if is_oos else (20 + (idx * 7) % 85)
        attrs = {
            "costo": round(float(row["costo"]), 2),
            "margen_bruto_pct": round(float(row["margen_bruto_pct"]), 2),
        }
        catalog_objects.append(
            CatalogItem(
                item_id=item_id,
                business_profile_id=bp_id,
                name=row["nombre"].strip(),
                category=row["categoria"].strip(),
                subcategory=row["subcategoria"].strip(),
                attributes=json.dumps(attrs, ensure_ascii=False),
                list_price=round(float(row["precio_lista"]), 2),
                currency="USD",
                is_available=not is_oos,
                stock_qty=stock_qty,
            )
        )
    session.add_all(catalog_objects)

    # 2. Audiences aggregated from clientes.csv by segmento
    grouped_clients: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
    for row in clientes_rows:
        grouped_clients[row["segmento"].strip()].append(row)

    ordered_segments = [s for s in SEGMENT_ORDER if s in grouped_clients] + [
        s for s in sorted(grouped_clients) if s not in SEGMENT_ORDER
    ]
    audience_objects: list[Audience] = []
    for idx, segment in enumerate(ordered_segments, start=1):
        rows = grouped_clients[segment]
        ages = [int(r["edad"]) for r in rows if r.get("edad")]
        min_age = min(ages) if ages else 18
        max_age = max(ages) if ages else 65
        avg_age = round(sum(ages) / len(ages), 1) if ages else 35.0
        top_cities = [city for city, _ in collections.Counter(r["ciudad"] for r in rows).most_common(3)]
        top_channels = [
            _normalize_channel(ch)
            for ch, _ in collections.Counter(r["canal_adquisicion"] for r in rows).most_common(3)
        ]

        demographics = (
            f"Edades {min_age}-{max_age} años (promedio {avg_age}), "
            f"{len(rows)} clientes activos en {', '.join(top_cities)}"
        )
        audience_objects.append(
            Audience(
                audience_id=f"AUD-{idx:02d}",
                business_profile_id=bp_id,
                segment_name=segment,
                demographics=demographics,
                interests_needs=SEGMENT_INTERESTS.get(
                    segment, f"Clientes del segmento {segment} con interés en ofertas multidepartamentales"
                ),
                preferred_channels=",".join(top_channels),
            )
        )
    session.add_all(audience_objects)

    # 3. Promotions grounded in historical discount tiers from campanas_marketing.csv
    historical_discounts = _extract_historical_discounts(campanas_rows)
    d10 = 10.0 if 10 in historical_discounts else 10.0
    d15 = 15.0 if 15 in historical_discounts else 15.0
    d20 = 20.0 if 20 in historical_discounts else 20.0
    d25 = 25.0 if 25 in historical_discounts else 25.0

    active_from = today - timedelta(days=5)
    active_to = today + timedelta(days=15)
    expired_from = today - timedelta(days=20)
    expired_to = today - timedelta(days=2)

    promotion_objects = [
        # Active promotions (4 categories, dynamic valid window)
        Promotion(
            promo_id="PROMO-001",
            business_profile_id=bp_id,
            title="Festival Tecnológico de Temporada",
            description="Descuento especial en artículos seleccionados de Electrónica y audio basado en campañas históricas.",
            discount_pct=d15,
            target_category="Electrónica",
            valid_from=active_from,
            valid_to=active_to,
            is_active=True,
        ),
        Promotion(
            promo_id="PROMO-002",
            business_profile_id=bp_id,
            title="Renueva tu Clóset RetailVenture",
            description="Promoción de temporada en moda masculina, femenina y calzado con hasta 25% de descuento.",
            discount_pct=d25,
            target_category="Ropa_y_Calzado",
            valid_from=active_from,
            valid_to=active_to,
            is_active=True,
        ),
        Promotion(
            promo_id="PROMO-003",
            business_profile_id=bp_id,
            title="Liquidación Fin de Semana Deportivo",
            description="Descuento vigente del 20% en ropa deportiva, calzado y equipamiento de la categoría Deportes.",
            discount_pct=d20,
            target_category="Deportes",
            valid_from=active_from,
            valid_to=active_to,
            is_active=True,
        ),
        Promotion(
            promo_id="PROMO-004",
            business_profile_id=bp_id,
            title="Especial Bienestar y Cuidado Personal",
            description="Beneficio del 10% en skincare, vitaminas y productos seleccionados de Belleza y Salud.",
            discount_pct=d10,
            target_category="Belleza_y_Salud",
            valid_from=active_from,
            valid_to=active_to,
            is_active=True,
        ),
        # Expired promotions (valid_to = today - 2 days, is_active=True to verify SQL date filtering - Scenario F3)
        Promotion(
            promo_id="PROMO-005",
            business_profile_id=bp_id,
            title="Liquidación Especial de Hogar y Decoración",
            description="Promoción histórica vencida para muebles, cocina y decoración del hogar.",
            discount_pct=d20,
            target_category="Hogar_y_Deco",
            valid_from=expired_from,
            valid_to=expired_to,
            is_active=True,
        ),
        Promotion(
            promo_id="PROMO-006",
            business_profile_id=bp_id,
            title="Oferta Flash de Alimentos y Bebidas",
            description="Campaña flash vencida en snacks, bebidas y productos orgánicos.",
            discount_pct=d15,
            target_category="Alimentos_y_Bebidas",
            valid_from=expired_from,
            valid_to=expired_to,
            is_active=True,
        ),
    ]
    session.add_all(promotion_objects)

    # 4. Brand governance from devoluciones.csv, transacciones.csv, interacciones_crm.csv
    top_defects = _compute_high_defect_products(transacciones_rows, devoluciones_rows, top_n=5)
    defect_summary = ", ".join(
        f"{pid} ({rate * 100:.1f}% defectos)" for pid, _defects, _sales, rate in top_defects
    )
    crm_metrics = _compute_crm_metrics(crm_rows)

    governance_objects = [
        # STRATEGY
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="STRATEGY",
            rule_key="conversion_recovery_goal",
            rule_value="Recuperar tasa de conversión digital del 11% hacia el 18% (desde máximo histórico de 22%)",
            valid_from=active_from,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="STRATEGY",
            rule_key="weekend_store_traffic",
            rule_value="Impulsar tráfico a tiendas físicas durante fines de semana",
            valid_from=active_from,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="STRATEGY",
            rule_key="crm_experience_goal",
            rule_value=(
                f"Fortalecer la confianza postventa ante {crm_metrics['complaint_pct']}% de interacciones "
                f"por quejas y tiempo promedio de respuesta de {crm_metrics['avg_response_hrs']} horas"
            ),
            valid_from=active_from,
            valid_to=None,
        ),
        # VOICE
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VOICE",
            rule_key="tone",
            rule_value="Cercano, enérgico y motivador",
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VOICE",
            rule_key="brand_hashtags",
            rule_value=json.dumps(["#RetailVenture", "#ActivaTuFinDeSemana", "#CalidadParaTuFamilia"], ensure_ascii=False),
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VOICE",
            rule_key="forbidden_words",
            rule_value=json.dumps(["gratis", "garantizado de por vida", "sin devoluciones"], ensure_ascii=False),
            valid_from=None,
            valid_to=None,
        ),
        # LEGAL_RULE
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="LEGAL_RULE",
            rule_key="max_discount_policy",
            rule_value="No anunciar descuentos superiores al porcentaje registrado en las promociones vigentes",
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="LEGAL_RULE",
            rule_key="currency_policy",
            rule_value="Todo precio debe expresarse en USD",
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="LEGAL_RULE",
            rule_key="prohibited_high_defect_products",
            rule_value=f"Prohibido promocionar productos con mayor tasa histórica de devolución por defecto: {defect_summary}",
            valid_from=active_from,
            valid_to=None,
        ),
        # VISUAL
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VISUAL",
            rule_key="palette",
            rule_value=json.dumps(["#0A2540", "#FF6B00", "#FFFFFF"], ensure_ascii=False),
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VISUAL",
            rule_key="style",
            rule_value="Fotografía luminosa en tienda o exteriores, dinámica, sin textos invasivos",
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VISUAL",
            rule_key="logo_usage",
            rule_value="Esquina superior derecha con margen seguro",
            valid_from=None,
            valid_to=None,
        ),
    ]
    session.add_all(governance_objects)

    return {
        "catalog_items": len(catalog_objects),
        "out_of_stock_items": sum(1 for item in catalog_objects if not item.is_available),
        "promotions": len(promotion_objects),
        "audiences": len(audience_objects),
        "governance_rules": len(governance_objects),
    }


def load_bp002_clinica_saludtotal(session: Session, today: date) -> dict[str, int]:
    """Load BP-002 (Clínica SaludTotal C.A.) to prove industry-agnostic architecture (Scenario F6)."""
    bp_id = "BP-002"
    _clear_profile_data(session, bp_id)

    active_from = today - timedelta(days=5)
    active_to = today + timedelta(days=15)
    expired_from = today - timedelta(days=20)
    expired_to = today - timedelta(days=2)

    session.add(
        BusinessProfile(
            business_profile_id=bp_id,
            company_name="Clínica SaludTotal C.A.",
            industry="Servicios de Salud y Diagnóstico Médico",
            value_proposition="Atención médica preventiva y especializada con tecnología diagnóstica de precisión y trato humano",
            country_market="Venezuela",
            is_active=True,
        )
    )
    session.flush()

    catalog_objects = [
        CatalogItem(
            item_id="SRV-001",
            business_profile_id=bp_id,
            name="Consulta Cardiológica Integral",
            category="Cardiología",
            subcategory="Consulta_especializada",
            attributes=json.dumps({"duracion_min": 45, "requiere_cita": True}, ensure_ascii=False),
            list_price=65.00,
            currency="USD",
            is_available=True,
            stock_qty=25,
        ),
        CatalogItem(
            item_id="SRV-002",
            business_profile_id=bp_id,
            name="Electrocardiograma y Evaluación Cardiovascular",
            category="Cardiología",
            subcategory="Diagnóstico_cardiovascular",
            attributes=json.dumps({"duracion_min": 30, "entrega_resultados": "mismo_dia"}, ensure_ascii=False),
            list_price=45.00,
            currency="USD",
            is_available=True,
            stock_qty=30,
        ),
        CatalogItem(
            item_id="SRV-003",
            business_profile_id=bp_id,
            name="Perfil Tiroideo Completo (TSH, T3, T4)",
            category="Laboratorio",
            subcategory="Endocrinología",
            attributes=json.dumps({"ayuno_requerido": True, "entrega_horas": 24}, ensure_ascii=False),
            list_price=38.00,
            currency="USD",
            is_available=True,
            stock_qty=50,
        ),
        CatalogItem(
            item_id="SRV-004",
            business_profile_id=bp_id,
            name="Odontología Preventiva y Limpieza Ultrasónica",
            category="Odontología",
            subcategory="Preventiva",
            attributes=json.dumps({"duracion_min": 40, "incluye_fluor": True}, ensure_ascii=False),
            list_price=40.00,
            currency="USD",
            is_available=True,
            stock_qty=20,
        ),
        CatalogItem(
            item_id="SRV-005",
            business_profile_id=bp_id,
            name="Chequeo Médico Preventivo Anual",
            category="Medicina_Preventiva",
            subcategory="Chequeos_integrales",
            attributes=json.dumps({"incluye_laboratorio": True, "requiere_cita": True}, ensure_ascii=False),
            list_price=120.00,
            currency="USD",
            is_available=True,
            stock_qty=15,
        ),
        CatalogItem(
            item_id="SRV-006",
            business_profile_id=bp_id,
            name="Resonancia Magnética de Alta Resolución",
            category="Imagenología",
            subcategory="Resonancia",
            attributes=json.dumps({"equipo_en_mantenimiento": True}, ensure_ascii=False),
            list_price=210.00,
            currency="USD",
            is_available=False,
            stock_qty=0,
        ),
    ]
    session.add_all(catalog_objects)

    promotion_objects = [
        Promotion(
            promo_id="PROMO-MED-001",
            business_profile_id=bp_id,
            title="Jornada de Salud Cardiovascular Preventiva",
            description="15% de descuento en consulta cardiológica y electrocardiograma con cita previa.",
            discount_pct=15.0,
            target_category="Cardiología",
            valid_from=active_from,
            valid_to=active_to,
            is_active=True,
        ),
        Promotion(
            promo_id="PROMO-MED-002",
            business_profile_id=bp_id,
            title="Campaña de Diagnóstico Tiroideo",
            description="10% de descuento en perfil tiroideo completo en laboratorio clínico.",
            discount_pct=10.0,
            target_category="Laboratorio",
            valid_from=active_from,
            valid_to=active_to,
            is_active=True,
        ),
        Promotion(
            promo_id="PROMO-MED-003",
            business_profile_id=bp_id,
            title="Semana de Sonrisa Saludable",
            description="20% de descuento en odontología preventiva y limpieza ultrasónica.",
            discount_pct=20.0,
            target_category="Odontología",
            valid_from=active_from,
            valid_to=active_to,
            is_active=True,
        ),
        Promotion(
            promo_id="PROMO-MED-004",
            business_profile_id=bp_id,
            title="Jornada de Chequeo Preventivo Anterior",
            description="Promoción médica vencida de chequeo preventivo anual.",
            discount_pct=20.0,
            target_category="Medicina_Preventiva",
            valid_from=expired_from,
            valid_to=expired_to,
            is_active=True,
        ),
    ]
    session.add_all(promotion_objects)

    audience_objects = [
        Audience(
            audience_id="AUD-MED-01",
            business_profile_id=bp_id,
            segment_name="Adultos Preventivos",
            demographics="Adultos 30-55 años en zonas urbanas con interés en chequeos preventivos",
            interests_needs="Salud cardiovascular, control tiroideo y medicina preventiva confiable",
            preferred_channels="instagram,whatsapp,web",
        ),
        Audience(
            audience_id="AUD-MED-02",
            business_profile_id=bp_id,
            segment_name="Familias",
            demographics="Padres y madres 28-48 años que gestionan la salud integral del hogar",
            interests_needs="Odontología preventiva, laboratorio rápido y atención médica empática",
            preferred_channels="instagram,whatsapp,referidos",
        ),
    ]
    session.add_all(audience_objects)

    governance_objects = [
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="STRATEGY",
            rule_key="preventive_appointments_goal",
            rule_value="Incrementar citas de medicina preventiva en un 25% mediante contenido educativo confiable",
            valid_from=active_from,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="STRATEGY",
            rule_key="cardio_thyroid_awareness",
            rule_value="Posicionar las jornadas de despistaje cardiovascular y perfil tiroideo en Instagram",
            valid_from=active_from,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VOICE",
            rule_key="tone",
            rule_value="Empático, profesional, claro y respaldado por evidencia médica",
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VOICE",
            rule_key="brand_hashtags",
            rule_value=json.dumps(["#ClinicaSaludTotal", "#SaludPreventiva", "#CuidamosTuCorazon"], ensure_ascii=False),
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VOICE",
            rule_key="forbidden_words",
            rule_value=json.dumps(["cura milagrosa", "resultado garantizado", "sin consulta médica"], ensure_ascii=False),
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="LEGAL_RULE",
            rule_key="medical_ethics_rule",
            rule_value="No prometer curas milagrosas ni diagnósticos sin evaluación médica",
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="LEGAL_RULE",
            rule_key="appointment_and_currency_policy",
            rule_value="Toda tarifa médica se expresa en USD y las jornadas requieren cita previa",
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VISUAL",
            rule_key="palette",
            rule_value=json.dumps(["#0B6E75", "#E6F4F5", "#FFFFFF"], ensure_ascii=False),
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VISUAL",
            rule_key="style",
            rule_value="Fotografía clínica luminosa, limpia y humana, con estética serena y sin sobrecarga de texto",
            valid_from=None,
            valid_to=None,
        ),
        BrandGovernance(
            business_profile_id=bp_id,
            dimension="VISUAL",
            rule_key="logo_usage",
            rule_value="Esquina inferior derecha sobre fondo limpio con margen seguro",
            valid_from=None,
            valid_to=None,
        ),
    ]
    session.add_all(governance_objects)

    return {
        "catalog_items": len(catalog_objects),
        "out_of_stock_items": sum(1 for item in catalog_objects if not item.is_available),
        "promotions": len(promotion_objects),
        "audiences": len(audience_objects),
        "governance_rules": len(governance_objects),
    }


def run_etl(
    target_engine: Optional[Engine] = None,
    data_dir: Optional[Path] = None,
    reference_date: Optional[date] = None,
) -> dict[str, dict[str, int]]:
    """Initialize schema and idempotently load BP-001 and BP-002 into the target database."""
    eng = target_engine or default_engine
    init_db(eng)
    csv_root = data_dir or DATA_DIR
    today = reference_date or date.today()

    session_factory = sessionmaker(bind=eng, autoflush=False, autocommit=False)
    with session_factory() as session:
        summary = {
            "BP-001": load_bp001_retailventure(session, csv_root, today),
            "BP-002": load_bp002_clinica_saludtotal(session, today),
        }
        session.commit()
    return summary


if __name__ == "__main__":
    result = run_etl()
    print(json.dumps({"status": "ok", "loaded_profiles": result}, indent=2, ensure_ascii=False))
