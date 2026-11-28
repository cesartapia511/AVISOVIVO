"""Adaptador del contrato interno `shared.models.Comunicado` al Contrato Backend V1 definitivo.

Mantiene intacto `shared/models.py` y valida cada objeto saliente con Pydantic
con los 19 campos definitivos (18 base + `processing_method`), aceptando campos
adicionales del contrato externo (`extra="allow"`).
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from shared.models import Comunicado

BOLIVIA_TZ = ZoneInfo("America/La_Paz")

V1Category = Literal[
    "servicios_basicos",
    "movilidad",
    "salud",
    "mercados",
    "turismo",
    "eventos",
    "clima",
    "oportunidades",
    "economia",
    "seguridad",
]
V1SourceType = Literal["official", "news", "citizen"]
V1VerificationStatus = Literal["official", "reported"]
V1ReviewStatus = Literal["pending", "approved", "rejected"]
V1TemporalStatus = Literal["upcoming", "active", "expired", "unknown", "cancelled"]
V1Priority = Literal["low", "medium", "high"]

STALE_PUBLICATION_DAYS = 14

ALLOWED_V1_CATEGORIES: frozenset[str] = frozenset(
    {
        "servicios_basicos",
        "movilidad",
        "salud",
        "mercados",
        "turismo",
        "eventos",
        "clima",
        "oportunidades",
        "economia",
        "seguridad",
    }
)

CATEGORY_MAP: dict[str, V1Category] = {
    "servicios_basicos": "servicios_basicos",
    "agua": "servicios_basicos",
    "energia": "servicios_basicos",
    "energía": "servicios_basicos",
    "electricidad": "servicios_basicos",
    "luz": "servicios_basicos",
    "gas": "servicios_basicos",
    "basura": "servicios_basicos",
    "servicios": "servicios_basicos",
    "movilidad": "movilidad",
    "trafico": "movilidad",
    "tráfico": "movilidad",
    "transito": "movilidad",
    "tránsito": "movilidad",
    "transporte": "movilidad",
    "vial": "movilidad",
    "salud": "salud",
    "mercados": "mercados",
    "mercado": "mercados",
    "abastecimiento": "mercados",
    "turismo": "turismo",
    "cultura": "turismo",
    "eventos": "eventos",
    "evento": "eventos",
    "agenda": "eventos",
    "deporte": "eventos",
    "clima": "clima",
    "meteorologia": "clima",
    "oportunidades": "oportunidades",
    "educacion": "oportunidades",
    "educación": "oportunidades",
    "becas": "oportunidades",
    "convocatoria": "oportunidades",
    "empleo": "oportunidades",
    "economia": "economia",
    "economía": "economia",
    "impuestos": "economia",
    "tributos": "economia",
    "seguridad": "seguridad",
    "emergencia": "seguridad",
}

CANCELLED_PATTERN = re.compile(
    r"\b(?:cancelad[oa]|anulad[oa]|dejad[oa]\s+sin\s+efecto|suspendid[oa]\s+hasta\s+nuevo\s+aviso|"
    r"se\s+suspende\s+(?:el\s+evento|la\s+actividad|la\s+feria|el\s+acto|el\s+congreso|la\s+marcha|el\s+paro)|"
    r"suspenden\s+(?:el\s+evento|la\s+actividad|la\s+feria|el\s+congreso|la\s+marcha|el\s+paro))\b",
    flags=re.IGNORECASE,
)


class AvisoV1(BaseModel):
    """Contrato externo V1 definitivo (19 campos + soporte a campos extra del backend)."""

    model_config = ConfigDict(extra="allow")

    id: str = Field(..., min_length=1)
    title: str = Field(..., min_length=1)
    summary: str = Field(..., min_length=1)
    category: V1Category
    city: str = Field(default="Tarija", min_length=1)
    location: Optional[str] = None
    published_at: Optional[str] = None
    fetched_at: Optional[str] = None
    starts_at: Optional[str] = None
    ends_at: Optional[str] = None
    source_name: str = Field(..., min_length=1)
    source_url: str = Field(..., min_length=1)
    source_type: V1SourceType
    verification_status: V1VerificationStatus = "reported"
    review_status: V1ReviewStatus = "pending"
    temporal_status: V1TemporalStatus = "unknown"
    priority: V1Priority = "medium"
    action: Optional[str] = None
    processing_method: Optional[str] = None


def map_category_to_v1(
    raw_category: str | None,
    *,
    institucion: str = "",
    titulo: str = "",
    descripcion: str = "",
) -> V1Category:
    """Mapea categorías internas o textuales a las 10 categorías válidas del contrato V1."""
    key = (raw_category or "").strip().lower()
    if key in CATEGORY_MAP:
        return CATEGORY_MAP[key]

    combined = f"{institucion} {titulo} {descripcion}".lower()
    if any(
        k in combined
        for k in (
            "agua potable",
            "corte de agua",
            "corte programado",
            "energía eléctrica",
            "energia electrica",
            "setar",
            "cosaalt",
            "alcantarillado",
        )
    ):
        return "servicios_basicos"
    if any(
        k in combined
        for k in (
            "restricción vehicular",
            "restriccion vehicular",
            "corte de vía",
            "corte de via",
            "tráfico",
            "trafico",
            "desvío",
            "desvio",
            "transporte",
            "paro nacional",
        )
    ):
        return "movilidad"
    if any(k in combined for k in ("vacunación", "vacunacion", "hospital", "salud", "dengue", "campaña médica")):
        return "salud"
    if any(k in combined for k in ("mercado", "canasta", "feria productiva", "abastecimiento")):
        return "mercados"
    if any(k in combined for k in ("tormenta", "lluvia", "granizada", "helada", "alerta meteorológica", "clima", "senamhi")):
        return "clima"
    if any(k in combined for k in ("beca", "convocatoria", "inscripción", "inscripcion", "uajms", "postulación", "empleo", "curso gratuito")):
        return "oportunidades"
    if any(k in combined for k in ("impuesto", "tribut", "perdonazo", "patente", "pago de servicios", "tarifa")):
        return "economia"
    if any(k in combined for k in ("seguridad", "policía", "policia", "bomberos", "emergencia", "incendio")):
        return "seguridad"
    if any(k in combined for k in ("turismo", "ruta del vino", "festival cultural", "museo")):
        return "turismo"
    return "eventos"


def _normalize_published_at(fecha_publicacion: str | None) -> Optional[str]:
    """Convierte fecha_publicacion interna a ISO 8601 completo, YYYY-MM-DD o null sin inventar horas."""
    raw = (fecha_publicacion or "").strip()
    if not raw or raw.lower() == "desconocida":
        return None

    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", raw):
        try:
            dt = datetime.fromisoformat(raw)
            dt = dt.replace(tzinfo=BOLIVIA_TZ) if dt.tzinfo is None else dt.astimezone(BOLIVIA_TZ)
            return dt.isoformat(timespec="seconds")
        except ValueError:
            return None

    if re.match(r"^\d{4}-\d{2}-\d{2}$", raw):
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            return None

    return None


def _build_event_window(
    fecha_evento: str | None,
    hora_inicio: str | None,
    hora_fin: str | None,
) -> tuple[Optional[str], Optional[str], Optional[datetime], Optional[datetime], Optional[date]]:
    """Construye starts_at y ends_at en ISO 8601 (America/La_Paz) sin inventar horarios."""
    raw_date = (fecha_evento or "").strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", raw_date):
        return None, None, None, None, None

    try:
        ev_date = date.fromisoformat(raw_date)
    except ValueError:
        return None, None, None, None, None

    def _parse_hm(val: str | None) -> tuple[int, int] | None:
        m = re.match(r"^(\d{2}):(\d{2})$", (val or "").strip())
        if not m:
            return None
        hh, mm = int(m.group(1)), int(m.group(2))
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh, mm
        return None

    start_hm = _parse_hm(hora_inicio)
    end_hm = _parse_hm(hora_fin)

    if start_hm is None:
        return ev_date.isoformat(), None, None, None, ev_date

    start_dt = datetime(ev_date.year, ev_date.month, ev_date.day, start_hm[0], start_hm[1], tzinfo=BOLIVIA_TZ)
    starts_at = start_dt.isoformat(timespec="seconds")

    end_dt: Optional[datetime] = None
    ends_at: Optional[str] = None
    if end_hm is not None:
        end_date = ev_date
        if end_hm < start_hm:
            end_date = ev_date + timedelta(days=1)
        end_dt = datetime(end_date.year, end_date.month, end_date.day, end_hm[0], end_hm[1], tzinfo=BOLIVIA_TZ)
        ends_at = end_dt.isoformat(timespec="seconds")

    return starts_at, ends_at, start_dt, end_dt, ev_date


def resolve_temporal_status(
    *,
    titulo: str,
    descripcion: str,
    vigencia: str | None,
    is_historical: bool,
    start_dt: Optional[datetime],
    end_dt: Optional[datetime],
    event_date: Optional[date],
    published_at: Optional[str],
    now: Optional[datetime] = None,
) -> V1TemporalStatus:
    """Determina temporal_status en America/La_Paz sin asumir vigencia solo por fecha de publicación."""
    if CANCELLED_PATTERN.search(f"{titulo} {descripcion}"):
        return "cancelled"

    if is_historical or vigencia == "historico":
        return "expired"

    ref_now = (now or datetime.now(BOLIVIA_TZ)).astimezone(BOLIVIA_TZ)
    ref_day = ref_now.date()

    if start_dt is not None:
        if ref_now < start_dt:
            return "upcoming"
        if end_dt is not None:
            return "active" if ref_now <= end_dt else "expired"
        return "active" if start_dt.date() == ref_day else "expired"

    if event_date is not None:
        if event_date > ref_day:
            return "upcoming"
        if event_date == ref_day:
            return "active"
        return "expired"

    # Sin fecha de evento verificada: publicaciones claramente antiguas expiran; recientes quedan en 'unknown'
    if published_at:
        try:
            pub_date = date.fromisoformat(published_at[:10])
            if (ref_day - pub_date).days > STALE_PUBLICATION_DAYS:
                return "expired"
        except ValueError:
            pass

    return "unknown"


def resolve_verification_status(source_type: V1SourceType) -> V1VerificationStatus:
    """Asigna verification_status confirmado: 'official' para fuentes oficiales, 'reported' para prensa/ciudadanos."""
    return "official" if source_type == "official" else "reported"


def resolve_priority(
    *,
    category: V1Category,
    temporal_status: V1TemporalStatus,
    titulo: str,
    descripcion: str,
) -> V1Priority:
    """Criterio conservador de prioridad ciudadana basado en impacto y vigencia confirmada."""
    text = f"{titulo} {descripcion}".lower()
    if temporal_status in ("expired", "cancelled"):
        return "low"

    if temporal_status == "unknown":
        if category in ("servicios_basicos", "seguridad", "clima"):
            return "medium"
        return "medium" if category in ("movilidad", "salud", "economia") else "low"

    if category in ("servicios_basicos", "seguridad", "clima"):
        return "high"
    if category == "movilidad" and any(k in text for k in ("corte", "restricci", "cierre", "bloqueo", "desvío", "desvio", "paro")):
        return "high"
    if category in ("salud", "movilidad", "mercados", "economia", "oportunidades"):
        return "medium"
    return "low"


def derive_grounded_action(
    *,
    category: V1Category,
    temporal_status: V1TemporalStatus,
    titulo: str,
    descripcion: str,
    location: Optional[str],
    starts_at: Optional[str],
) -> Optional[str]:
    """Genera una acción ciudadana únicamente si está respaldada por la información original y vigencia confirmada."""
    if temporal_status in ("expired", "cancelled", "unknown"):
        return None

    text = f"{titulo} {descripcion}".lower()

    if category == "servicios_basicos":
        if any(k in text for k in ("agua", "cosaalt", "red de agua", "suministro de agua")):
            return "Almacenar agua con anticipación para el horario y zonas indicadas."
        if any(k in text for k in ("energía", "energia", "eléctric", "electric", "corte programado", "setar")):
            return "Tomar previsiones por el corte programado de energía en el horario y zonas indicadas."
        return "Revisar los detalles del comunicado de servicios básicos antes del horario indicado."

    if category == "movilidad" and any(k in text for k in ("restricci", "corte", "cierre", "desvío", "desvio", "bloqueo", "paro")):
        return "Prever rutas alternas en las zonas y horarios indicados."

    if category == "salud" and any(k in text for k in ("vacun", "campaña", "atención", "atencion", "feria de salud")):
        return "Consultar horarios y puntos de atención indicados en el comunicado."

    if category == "clima" and any(k in text for k in ("alerta", "lluvia", "tormenta", "graniz", "viento", "helada")):
        return "Tomar precauciones ante el aviso meteorológico indicado."

    if category == "oportunidades" and any(k in text for k in ("convocatoria", "inscripci", "postulaci", "beca", "plazo")):
        return "Revisar requisitos y plazos en la fuente oficial."

    if category == "economia" and any(k in text for k in ("impuesto", "plazo", "descuento", "tribut", "pago")):
        return "Verificar fechas límite y requisitos en el enlace oficial."

    if category in ("eventos", "turismo") and (starts_at or location):
        return "Consultar fecha, lugar y programación en el enlace oficial."

    return None


def adapt_comunicado_to_v1(
    comunicado: Comunicado | dict[str, Any],
    *,
    fetched_at: Optional[str] = None,
    source_type: V1SourceType = "official",
    vigencia: Optional[str] = None,
    is_historical: bool = False,
    processing_method: Optional[str] = None,
    now: Optional[datetime] = None,
) -> AvisoV1:
    """Convierte un `shared.models.Comunicado` al contrato externo definitivo `AvisoV1` (19 campos)."""
    item = comunicado if isinstance(comunicado, Comunicado) else Comunicado.model_validate(comunicado)

    category = map_category_to_v1(
        item.categoria,
        institucion=item.institucion,
        titulo=item.titulo,
        descripcion=item.descripcion,
    )
    location = ", ".join(z.strip() for z in item.zonas_afectadas if z.strip()) or None
    published_at = _normalize_published_at(item.fecha_publicacion)
    starts_at, ends_at, start_dt, end_dt, ev_date = _build_event_window(
        item.fecha_evento,
        item.hora_inicio,
        item.hora_fin,
    )
    temporal_status = resolve_temporal_status(
        titulo=item.titulo,
        descripcion=item.descripcion,
        vigencia=vigencia,
        is_historical=is_historical,
        start_dt=start_dt,
        end_dt=end_dt,
        event_date=ev_date,
        published_at=published_at,
        now=now,
    )
    priority = resolve_priority(
        category=category,
        temporal_status=temporal_status,
        titulo=item.titulo,
        descripcion=item.descripcion,
    )
    action = derive_grounded_action(
        category=category,
        temporal_status=temporal_status,
        titulo=item.titulo,
        descripcion=item.descripcion,
        location=location,
        starts_at=starts_at,
    )

    clean_fetched_at: Optional[str] = None
    if fetched_at:
        try:
            fdt = datetime.fromisoformat(fetched_at)
            fdt = fdt.replace(tzinfo=BOLIVIA_TZ) if fdt.tzinfo is None else fdt.astimezone(BOLIVIA_TZ)
            clean_fetched_at = fdt.isoformat(timespec="seconds")
        except ValueError:
            clean_fetched_at = None

    return AvisoV1(
        id=item.id,
        title=item.titulo.strip(),
        summary=item.descripcion.strip(),
        category=category,
        city="Tarija",
        location=location,
        published_at=published_at,
        fetched_at=clean_fetched_at,
        starts_at=starts_at,
        ends_at=ends_at,
        source_name=item.institucion.strip(),
        source_url=item.fuente_url.strip(),
        source_type=source_type,
        verification_status=resolve_verification_status(source_type),
        review_status="pending",
        temporal_status=temporal_status,
        priority=priority,
        action=action,
        processing_method=processing_method,
    )


def export_avisos_v1_json(avisos: list[AvisoV1], output_path: str | Path) -> Path:
    """Exporta atómicamente el arreglo JSON UTF-8 del contrato V1 (`output/avisos.json`)."""
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = [a.model_dump() for a in avisos]
    tmp = dest.with_suffix(f"{dest.suffix}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(serialized, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, dest)
    return dest
