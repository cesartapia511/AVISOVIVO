"""Motor recolector principal de comunicados oficiales de Tarija (AVISOVIVO).

Expone:
- `collect_notices()` -> list[Comunicado] elegibles como alertas nuevas vigentes.
- `collect_notices_detailed()` -> reporte completo con metadatos, avisos V1, vigencia y consumo.
- `get_demo_notices()` -> list[Comunicado] históricos reales preextraídos para demo offline.
- `get_demo_avisos_v1()` -> list[AvisoV1] históricos reales preextraídos para demo offline.
- Ejecución manual mediante `python -m collector.collector`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from contextlib import nullcontext
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if not __package__:
    __package__ = "collector"

from .adapter import (
    CANCELLED_PATTERN,
    STALE_PUBLICATION_DAYS,
    AvisoV1,
    V1SourceType,
    adapt_comunicado_to_v1,
    export_avisos_v1_json,
)
from .backend_client import BackendClient
from .firecrawl_engine import scrape_markdown
from .gemini_engine import DEFAULT_FLASH_MODEL, extract_notices_from_markdown
from .storage import (
    DEFAULT_DB_PATH,
    DEFAULT_LOCK_PATH,
    DEMO_DB_PATH,
    HISTORICAL_TEST_DB_PATH,
    CollectorLockError,
    compute_content_hash,
    compute_notice_fingerprint,
    enqueue_outbox_avisos,
    execution_lock,
    get_source_hash,
    init_db,
    insert_notice_if_new,
    migrate_pending_outbox_payloads,
    update_notice_vigencia,
    upsert_source_snapshot,
)
from shared.models import Comunicado

SOURCES_PATH = Path(__file__).resolve().parent / "sources.json"
DEMO_SNAPSHOT_PATH = Path(__file__).resolve().parent / "demo_data" / "setar_historical_snapshot.json"
DEFAULT_OUTPUT_JSON = REPO_ROOT / "output" / "comunicados.json"
DEFAULT_AVISOS_JSON = REPO_ROOT / "output" / "avisos.json"
DEMO_OUTPUT_JSON = REPO_ROOT / "output" / "demo_comunicados.json"
DEMO_AVISOS_JSON = REPO_ROOT / "output" / "demo_avisos.json"
HISTORICAL_OUTPUT_JSON = REPO_ROOT / "output" / "historical_comunicados.json"
HISTORICAL_AVISOS_JSON = REPO_ROOT / "output" / "historical_avisos.json"
DEFAULT_RAW_DIR = REPO_ROOT / "output" / "raw"
BOLIVIA_TZ = ZoneInfo("America/La_Paz")

CollectionMode = Literal["live", "historical_test", "demo"]
Vigencia = Literal["vigente", "historico", "desconocida"]

EMPTY_PAGE_PATTERNS: tuple[str, ...] = (
    r"\bno\s+hay\s+publicaciones\b",
    r"\bsin\s+publicaciones\b",
    r"\bno\s+se\s+encontraron\s+publicaciones\b",
    r"\bno\s+existen\s+publicaciones\b",
)

RELEVANCE_KEYWORDS = re.compile(
    r"\b(?:comunicad[oa]s?|corte(?:s)?|suspensi[oó]n|mantenimiento|aviso(?:s)?|"
    r"convocatoria(?:s)?|resoluci[oó]n|cronograma|horario(?:s)?|agua\s+potable|"
    r"energ[ií]a|el[eé]ctric[oa]|barrio(?:s)?|zona(?:s)?|sistema\s+central|"
    r"evento(?:s)?|feria(?:s)?|agenda|restricci[oó]n|alerta|vacunaci[oó]n|"
    r"tr[aá]mite(?:s)?|impuesto(?:s)?|festival|inscripci[oó]n)\b",
    flags=re.IGNORECASE,
)

DATE_PATTERN = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}\s*[/-]\s*\d{1,2}\s*[/-]\s*\d{2,4}|"
    r"\d{1,2}\s+de\s+(?:enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
    r"septiembre|setiembre|octubre|noviembre|diciembre))\b",
    flags=re.IGNORECASE,
)

TIME_PATTERN = re.compile(r"\b\d{1,2}[:.]\d{2}\b")


def load_sources(
    sources_path: str | Path = SOURCES_PATH,
    *,
    mode: CollectionMode = "live",
    source_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Carga y filtra las fuentes oficiales y periodísticas según el modo de ejecución."""
    raw = json.loads(Path(sources_path).read_text(encoding="utf-8"))
    sources: list[dict[str, Any]] = [s for s in raw.get("sources", []) if s.get("enabled", True)]

    if source_ids:
        by_id = {s.get("id"): s for s in sources}
        return [by_id[sid.strip()] for sid in source_ids if sid.strip() in by_id]

    if mode == "historical_test":
        return [s for s in sources if s.get("is_historical", False)]

    if mode == "demo":
        return []

    return [s for s in sources if not s.get("is_historical", False)]


def is_authorized_url(
    candidate_url: str | None,
    *,
    source_url: str,
    allowed_domains: list[str] | None = None,
) -> bool:
    """Valida que una URL sea http/https sin credenciales y pertenezca a un dominio autorizado."""
    cleaned = (candidate_url or "").strip()
    if not cleaned:
        return False

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False

    host = parsed.hostname.lower().rstrip(".")
    base_host = (urlparse(source_url).hostname or "").lower().rstrip(".")
    domains = [d.lower().lstrip(".").rstrip(".") for d in (allowed_domains or []) if d.strip()]
    if base_host and base_host not in domains:
        domains.append(base_host)
    if base_host.startswith("www."):
        bare = base_host.removeprefix("www.")
        if bare and bare not in domains:
            domains.append(bare)

    return any(host == dom or host.endswith(f".{dom}") for dom in domains)


def is_markdown_relevant(markdown_text: str) -> tuple[bool, str]:
    """Determina sin gastar tokens si el Markdown justifica invocar a Gemini."""
    text = (markdown_text or "").strip()
    if len(text) < 80:
        return False, "contenido_muy_corto"

    has_dates = bool(DATE_PATTERN.search(text))
    has_times = bool(TIME_PATTERN.search(text))

    for pat in EMPTY_PAGE_PATTERNS:
        if re.search(pat, text, flags=re.IGNORECASE) and not (has_dates or has_times):
            return False, "pagina_sin_publicaciones"

    kw_hits = len(RELEVANCE_KEYWORDS.findall(text))
    if kw_hits == 0 and not (has_dates and has_times):
        return False, "sin_senales_de_comunicados"

    if kw_hits < 2 and not has_dates and len(text) < 400:
        return False, "contenido_insuficiente_sin_fechas"

    return True, "relevante"


def _normalize_for_evidence(text: str) -> str:
    cleaned = re.sub(r"[*_`#>\[\]()]+", " ", text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned


def verify_evidence_in_markdown(evidencia_textual: str, raw_markdown: str) -> bool:
    """Comprueba que la evidencia textual corresponda realmente al Markdown original."""
    norm_ev = _normalize_for_evidence(evidencia_textual)
    norm_md = _normalize_for_evidence(raw_markdown)
    if len(norm_ev) < 10 or not norm_md:
        return False

    if norm_ev in norm_md:
        return True

    ev_tokens = re.findall(r"[a-z0-9áéíóúñ°]{2,}", norm_ev)
    if len(ev_tokens) < 3:
        return False

    md_token_set = set(re.findall(r"[a-z0-9áéíóúñ°]{2,}", norm_md))
    overlap = sum(1 for tok in ev_tokens if tok in md_token_set) / len(ev_tokens)
    if overlap < 0.75:
        return False

    for i in range(len(ev_tokens) - 1):
        bigram = f"{ev_tokens[i]} {ev_tokens[i + 1]}"
        if bigram in norm_md:
            return True
    return False


def normalize_date_str(value: str | None) -> str | None:
    """Normaliza fechas explícitas a YYYY-MM-DD."""
    cleaned = (value or "").strip()
    if not cleaned or cleaned.lower() == "desconocida":
        return None

    iso_match = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T\s].*)?$", cleaned)
    if iso_match:
        try:
            parsed = date(int(iso_match.group(1)), int(iso_match.group(2)), int(iso_match.group(3)))
            return parsed.isoformat()
        except ValueError:
            return None

    dmy_match = re.match(r"^(\d{1,2})\s*[/-]\s*(\d{1,2})\s*[/-]\s*(\d{2,4})$", cleaned)
    if dmy_match:
        day, month, year = int(dmy_match.group(1)), int(dmy_match.group(2)), int(dmy_match.group(3))
        if year < 100:
            year += 2000
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            return None

    return None


def normalize_publication_date(value: str | None) -> str:
    """Devuelve fecha de publicación normalizada o 'desconocida' sin inventar fechas."""
    cleaned = (value or "").strip()
    if not cleaned or cleaned.lower() == "desconocida":
        return "desconocida"

    if re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", cleaned):
        try:
            datetime.fromisoformat(cleaned)
            return cleaned
        except ValueError:
            pass

    normalized = normalize_date_str(cleaned)
    return normalized if normalized is not None else "desconocida"


def normalize_time_str(value: str | None) -> str | None:
    """Normaliza horas a formato 24h HH:MM validando rangos reales."""
    cleaned = (value or "").strip()
    if not cleaned:
        return None
    match = re.match(r"^(\d{1,2})[:.](\d{2})", cleaned)
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def _parse_iso_date(value: str | None) -> date | None:
    normalized = normalize_date_str(value)
    if not normalized:
        return None
    return date.fromisoformat(normalized)


def classify_vigencia(
    *,
    fecha_evento: str | None,
    fecha_publicacion: str | None,
    is_historical_source: bool,
    titulo: str = "",
    descripcion: str = "",
    today: date | None = None,
) -> Vigencia:
    """Clasifica vigencia en America/La_Paz sin asumir 'vigente' únicamente por fecha de publicación."""
    if CANCELLED_PATTERN.search(f"{titulo} {descripcion}"):
        return "historico"

    if is_historical_source:
        return "historico"

    ref_day = today or datetime.now(BOLIVIA_TZ).date()
    event_date = _parse_iso_date(fecha_evento)
    pub_date = _parse_iso_date(fecha_publicacion)

    if event_date is not None:
        return "vigente" if event_date >= ref_day else "historico"

    if pub_date is not None and (ref_day - pub_date).days > STALE_PUBLICATION_DAYS:
        return "historico"

    return "desconocida"


def _build_notice_id(source_id: str, fingerprint: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", source_id.lower()).strip("-")
    return f"{slug}-{fingerprint[:10]}"


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    """Escribe JSON de forma atómica para evitar archivos corruptos o truncados."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(f"{path.suffix}.tmp.{os.getpid()}")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def _resolve_mode_paths(
    mode: CollectionMode,
    db_path: str | Path | None,
    output_json_path: str | Path | None,
    avisos_json_path: str | Path | None,
    export_json: bool,
) -> tuple[Path, Path | None, Path | None, Path]:
    if mode == "demo":
        resolved_db = Path(db_path) if db_path is not None else DEMO_DB_PATH
        resolved_out = (
            Path(output_json_path)
            if output_json_path is not None
            else (DEMO_OUTPUT_JSON if export_json else None)
        )
        resolved_avisos = (
            Path(avisos_json_path)
            if avisos_json_path is not None
            else (DEMO_AVISOS_JSON if export_json else None)
        )
        lock_path = resolved_db.parent / ".collector_demo.lock"
        return resolved_db, resolved_out, resolved_avisos, lock_path

    if mode == "historical_test":
        resolved_db = Path(db_path) if db_path is not None else HISTORICAL_TEST_DB_PATH
        resolved_out = (
            Path(output_json_path)
            if output_json_path is not None
            else (HISTORICAL_OUTPUT_JSON if export_json else None)
        )
        resolved_avisos = (
            Path(avisos_json_path)
            if avisos_json_path is not None
            else (HISTORICAL_AVISOS_JSON if export_json else None)
        )
        lock_path = resolved_db.parent / ".collector_historical.lock"
        return resolved_db, resolved_out, resolved_avisos, lock_path

    resolved_db = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    resolved_out = (
        Path(output_json_path)
        if output_json_path is not None
        else (DEFAULT_OUTPUT_JSON if export_json else None)
    )
    resolved_avisos = (
        Path(avisos_json_path)
        if avisos_json_path is not None
        else (DEFAULT_AVISOS_JSON if export_json else None)
    )
    lock_path = DEFAULT_LOCK_PATH if db_path is None else (resolved_db.parent / ".collector.lock")
    return resolved_db, resolved_out, resolved_avisos, lock_path


def _normalize_source_type(raw_type: str | None) -> V1SourceType:
    val = (raw_type or "official").strip().lower()
    if val == "news":
        return "news"
    if val == "citizen":
        return "citizen"
    return "official"


def _process_extracted_items(
    *,
    items: list[dict[str, Any]],
    raw_markdown: str,
    source_id: str,
    institucion: str,
    source_type: V1SourceType,
    categoria_default: str,
    source_url: str,
    allowed_domains: list[str] | None,
    is_historical_source: bool,
    mode: CollectionMode,
    today: date,
    now_dt: datetime,
    now_iso: str,
    fetched_at_iso: str,
    processing_method: str | None,
    db_path: Path,
    validated_notices: list[Comunicado],
    new_alerts: list[Comunicado],
    avisos_v1: list[AvisoV1],
    live_outbox_avisos: list[AvisoV1],
    detailed_records: list[dict[str, Any]],
    vigencia_counts: dict[str, int],
    errors: list[dict[str, Any]],
) -> dict[str, int | bool]:
    """Valida evidencia, URLs, fechas, contrato interno, contrato V1 y deduplicación en SQLite."""
    source_valid_count = 0
    source_new_count = 0
    duplicates_skipped = 0
    rejected_count = 0
    had_validation_error = False

    for item in items:
        titulo = (item.get("titulo") or "").strip()
        descripcion = (item.get("descripcion") or "").strip()
        evidencia = (item.get("evidencia_textual") or "").strip()
        if not titulo or not descripcion:
            rejected_count += 1
            had_validation_error = True
            errors.append(
                {
                    "source_id": source_id,
                    "stage": "completeness_check",
                    "error": "Comunicado omitido por faltar título o descripción.",
                }
            )
            continue

        if not verify_evidence_in_markdown(evidencia, raw_markdown):
            rejected_count += 1
            had_validation_error = True
            errors.append(
                {
                    "source_id": source_id,
                    "stage": "evidence_verification",
                    "titulo": titulo,
                    "error": "Evidencia textual no coincide con el contenido original extraído.",
                }
            )
            continue

        raw_item_url = (item.get("fuente_url") or "").strip()
        url_rejected = False
        if raw_item_url:
            if is_authorized_url(raw_item_url, source_url=source_url, allowed_domains=allowed_domains):
                item_url = raw_item_url
            else:
                url_rejected = True
                item_url = source_url
                errors.append(
                    {
                        "source_id": source_id,
                        "stage": "url_authorization",
                        "titulo": titulo,
                        "rejected_url": raw_item_url,
                        "error": "Enlace externo no autorizado rechazado; se conservó la URL oficial de la fuente.",
                    }
                )
        else:
            item_url = source_url

        fecha_pub = normalize_publication_date(item.get("fecha_publicacion"))
        fecha_evento = normalize_date_str(item.get("fecha_evento"))
        hora_inicio = normalize_time_str(item.get("hora_inicio"))
        hora_fin = normalize_time_str(item.get("hora_fin"))
        categoria = (item.get("categoria") or "").strip().lower() or categoria_default
        zonas = [
            z.strip()
            for z in (item.get("zonas_afectadas") or [])
            if isinstance(z, str) and z.strip()
        ]

        fingerprint = compute_notice_fingerprint(
            source_id=source_id,
            institucion=institucion,
            titulo=titulo,
            fecha_publicacion=fecha_pub,
            fecha_evento=fecha_evento,
            hora_inicio=hora_inicio,
            fuente_url=item_url,
        )
        notice_id = _build_notice_id(source_id, fingerprint)

        try:
            notice = Comunicado.model_validate(
                {
                    "id": notice_id,
                    "institucion": institucion,
                    "categoria": categoria,
                    "titulo": titulo,
                    "descripcion": descripcion,
                    "fecha_publicacion": fecha_pub,
                    "fecha_evento": fecha_evento,
                    "hora_inicio": hora_inicio,
                    "hora_fin": hora_fin,
                    "zonas_afectadas": zonas,
                    "fuente_url": item_url,
                    "estado": "pendiente",
                }
            )
        except Exception as exc:
            rejected_count += 1
            had_validation_error = True
            errors.append(
                {
                    "source_id": source_id,
                    "stage": "pydantic_validation",
                    "titulo": titulo,
                    "error": str(exc),
                }
            )
            continue

        vigencia = classify_vigencia(
            fecha_evento=notice.fecha_evento,
            fecha_publicacion=None if notice.fecha_publicacion == "desconocida" else notice.fecha_publicacion,
            is_historical_source=is_historical_source,
            titulo=notice.titulo,
            descripcion=notice.descripcion,
            today=today,
        )

        try:
            aviso_v1 = adapt_comunicado_to_v1(
                notice,
                fetched_at=fetched_at_iso,
                source_type=source_type,
                vigencia=vigencia,
                is_historical=is_historical_source,
                processing_method=processing_method,
                now=now_dt,
            )
        except Exception as exc:
            rejected_count += 1
            had_validation_error = True
            errors.append(
                {
                    "source_id": source_id,
                    "stage": "v1_adapter_validation",
                    "titulo": titulo,
                    "error": str(exc),
                }
            )
            continue

        vigencia_counts[vigencia] += 1
        source_valid_count += 1

        try:
            is_new = insert_notice_if_new(
                notice_dict=notice.model_dump(),
                fingerprint=fingerprint,
                source_id=source_id,
                vigencia=vigencia,
                evidencia_textual=evidencia,
                is_historical_source=is_historical_source,
                first_seen_at=now_iso,
                db_path=db_path,
            )
        except Exception as exc:
            had_validation_error = True
            errors.append(
                {
                    "source_id": source_id,
                    "stage": "sqlite_storage",
                    "titulo": titulo,
                    "error": str(exc),
                }
            )
            continue

        if not is_new:
            duplicates_skipped += 1
        else:
            source_new_count += 1

        es_nueva_alerta = (
            mode == "live"
            and not is_historical_source
            and is_new
            and vigencia == "vigente"
        )

        validated_notices.append(notice)
        avisos_v1.append(aviso_v1)
        if es_nueva_alerta:
            new_alerts.append(notice)

        # Conservar en outbox los avisos live no históricos para envío seguro al backend
        if mode == "live" and not is_historical_source and vigencia != "historico":
            live_outbox_avisos.append(aviso_v1)

        detailed_records.append(
            {
                "comunicado": notice.model_dump(),
                "aviso_v1": aviso_v1.model_dump(),
                "source_type": source_type,
                "vigencia": vigencia,
                "es_nuevo_en_sqlite": is_new,
                "es_nueva_alerta": es_nueva_alerta,
                "url_externa_rechazada": url_rejected,
                "evidencia_textual": evidencia,
                "source_id": source_id,
            }
        )

    return {
        "valid_count": source_valid_count,
        "new_count": source_new_count,
        "duplicates_skipped": duplicates_skipped,
        "rejected_count": rejected_count,
        "had_validation_error": had_validation_error,
    }


def _run_demo_pipeline(
    *,
    demo_snapshot_path: Path,
    db_path: Path,
    output_json_path: Path | None,
    avisos_json_path: Path | None,
    now_dt: datetime,
    now_iso: str,
    today: date,
) -> dict[str, Any]:
    """Ejecuta demostración offline con comunicados históricos reales sin consumir APIs."""
    init_db(db_path)
    snapshot = json.loads(demo_snapshot_path.read_text(encoding="utf-8"))
    meta = snapshot["snapshot_metadata"]
    raw_markdown = snapshot.get("raw_markdown", "")
    items = snapshot.get("items", [])
    snapshot_extracted_at = meta.get("extracted_at") or now_iso

    validated_notices: list[Comunicado] = []
    new_alerts: list[Comunicado] = []
    avisos_v1: list[AvisoV1] = []
    live_outbox_avisos: list[AvisoV1] = []
    detailed_records: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    vigencia_counts = {"vigente": 0, "historico": 0, "desconocida": 0}

    stats = _process_extracted_items(
        items=items,
        raw_markdown=raw_markdown,
        source_id=meta["source_id"],
        institucion=meta["institucion"],
        source_type=_normalize_source_type(meta.get("source_type", "official")),
        categoria_default=meta.get("categoria_default", "servicios_basicos"),
        source_url=meta["fuente_url"],
        allowed_domains=meta.get("allowed_domains"),
        is_historical_source=True,
        mode="demo",
        today=today,
        now_dt=now_dt,
        now_iso=now_iso,
        fetched_at_iso=snapshot_extracted_at,
        processing_method="local_snapshot",
        db_path=db_path,
        validated_notices=validated_notices,
        new_alerts=new_alerts,
        avisos_v1=avisos_v1,
        live_outbox_avisos=live_outbox_avisos,
        detailed_records=detailed_records,
        vigencia_counts=vigencia_counts,
        errors=errors,
    )

    payload = {
        "metadata": {
            "generated_at": now_iso,
            "timezone": "America/La_Paz",
            "mode": "demo",
            "is_demo": True,
            "is_historical": True,
            "publish_to_citizens": False,
            "backend_sync": {"enabled": False, "status": "bloqueado_en_modo_demo"},
            "snapshot_source": str(demo_snapshot_path),
            "snapshot_extracted_at": snapshot_extracted_at,
            "database_isolated": str(db_path),
            "sources_evaluated": 1,
            "total_validados": len(validated_notices),
            "total_avisos_v1": len(avisos_v1),
            "nuevas_alertas": 0,
            "duplicados_omitidos": int(stats["duplicates_skipped"]),
            "conteo_vigencia": vigencia_counts,
            "consumo": {
                "firecrawl_credits": 0,
                "gemini_prompt_tokens": 0,
                "gemini_candidates_tokens": 0,
                "gemini_total_tokens": 0,
            },
            "fuentes": [
                {
                    "source_id": meta["source_id"],
                    "source_type": "official",
                    "url": meta["fuente_url"],
                    "status": "demo_offline_historico",
                    "credits_used": 0,
                    "gemini_called": False,
                    "gemini_tokens": 0,
                    "notices_found": int(stats["valid_count"]),
                    "notices_new_in_db": int(stats["new_count"]),
                }
            ],
            "errores": errors,
        },
        "alertas_nuevas": [],
        "comunicados": [n.model_dump() for n in validated_notices],
        "registros_detallados": detailed_records,
    }

    if output_json_path is not None:
        _write_json_atomic(output_json_path, payload)
    if avisos_json_path is not None:
        export_avisos_v1_json(avisos_v1, avisos_json_path)

    return {
        "alerts": [],
        "notices": validated_notices,
        "avisos_v1": avisos_v1,
        "payload": payload,
        "output_path": str(output_json_path) if output_json_path else None,
        "avisos_output_path": str(avisos_json_path) if avisos_json_path else None,
    }


def collect_notices_detailed(
    *,
    mode: CollectionMode = "live",
    source_ids: list[str] | None = None,
    sources_path: str | Path = SOURCES_PATH,
    db_path: str | Path | None = None,
    output_json_path: str | Path | None = None,
    avisos_json_path: str | Path | None = None,
    export_json: bool = True,
    save_raw_markdown: bool = True,
    force_reprocess: bool = False,
    gemini_model: str = DEFAULT_FLASH_MODEL,
    max_notices_per_source: int = 10,
    max_firecrawl_calls: int = 6,
    max_gemini_calls: int = 3,
    sync_backend: bool = False,
    backend_client: BackendClient | None = None,
    use_lock: bool = True,
    demo_snapshot_path: str | Path = DEMO_SNAPSHOT_PATH,
) -> dict[str, Any]:
    """Ejecuta el pipeline completo: recolección, validación, adaptación V1, deduplicación, exportación y envío opcional."""
    resolved_db, resolved_out, resolved_avisos, lock_path = _resolve_mode_paths(
        mode, db_path, output_json_path, avisos_json_path, export_json
    )
    now_dt = datetime.now(BOLIVIA_TZ)
    now_iso = now_dt.isoformat(timespec="seconds")
    today = now_dt.date()

    lock_ctx = execution_lock(lock_path) if use_lock else nullcontext()
    with lock_ctx:
        if mode == "demo":
            return _run_demo_pipeline(
                demo_snapshot_path=Path(demo_snapshot_path),
                db_path=resolved_db,
                output_json_path=resolved_out,
                avisos_json_path=resolved_avisos,
                now_dt=now_dt,
                now_iso=now_iso,
                today=today,
            )

        init_db(resolved_db)
        sources = load_sources(sources_path, mode=mode, source_ids=source_ids)

        validated_notices: list[Comunicado] = []
        new_alerts: list[Comunicado] = []
        avisos_v1: list[AvisoV1] = []
        live_outbox_avisos: list[AvisoV1] = []
        detailed_records: list[dict[str, Any]] = []
        source_reports: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        total_firecrawl_credits = 0
        total_gemini_prompt_tokens = 0
        total_gemini_candidates_tokens = 0
        total_gemini_tokens = 0
        firecrawl_calls_made = 0
        gemini_calls_made = 0
        firecrawl_circuit_open = False
        gemini_circuit_open = False
        vigencia_counts = {"vigente": 0, "historico": 0, "desconocida": 0}
        duplicates_skipped = 0

        for source in sources:
            source_id = source["id"]
            institucion = source["institucion"]
            source_type = _normalize_source_type(source.get("source_type", "official"))
            categoria_default = source.get("categoria_default", "servicios_basicos")
            url = source["url"]
            allowed_domains = source.get("allowed_domains")
            is_historical_source = bool(source.get("is_historical", False))

            if not is_authorized_url(url, source_url=url, allowed_domains=allowed_domains):
                errors.append(
                    {
                        "source_id": source_id,
                        "stage": "source_url_authorization",
                        "url": url,
                        "error": "URL de fuente no autorizada o inválida en sources.json.",
                    }
                )
                source_reports.append(
                    {
                        "source_id": source_id,
                        "source_type": source_type,
                        "url": url,
                        "status": "rechazada_url_no_autorizada",
                        "credits_used": 0,
                        "gemini_called": False,
                        "notices_found": 0,
                    }
                )
                continue

            if firecrawl_circuit_open or firecrawl_calls_made >= max_firecrawl_calls:
                reason = "circuit_breaker_firecrawl" if firecrawl_circuit_open else "limite_llamadas_firecrawl"
                source_reports.append(
                    {
                        "source_id": source_id,
                        "source_type": source_type,
                        "url": url,
                        "status": "omitida_proteccion_cuota",
                        "reason": reason,
                        "credits_used": 0,
                        "gemini_called": False,
                        "notices_found": 0,
                    }
                )
                continue

            raw_out = (DEFAULT_RAW_DIR / f"{source_id}.md") if save_raw_markdown else None
            firecrawl_calls_made += 1
            source_fetched_at = datetime.now(BOLIVIA_TZ).isoformat(timespec="seconds")
            fc_res = scrape_markdown(url, output_path=raw_out)

            credits = fc_res.get("credits_used") or 0
            if isinstance(credits, (int, float)):
                total_firecrawl_credits += int(credits)

            if not fc_res.get("ok"):
                if fc_res.get("fatal"):
                    firecrawl_circuit_open = True
                errors.append(
                    {
                        "source_id": source_id,
                        "stage": "firecrawl",
                        "error_type": fc_res.get("error_type"),
                        "fatal": bool(fc_res.get("fatal")),
                        "error": fc_res.get("error"),
                    }
                )
                source_reports.append(
                    {
                        "source_id": source_id,
                        "source_type": source_type,
                        "url": url,
                        "status": "error_firecrawl",
                        "credits_used": credits,
                        "gemini_called": False,
                        "notices_found": 0,
                        "error": fc_res.get("error"),
                    }
                )
                continue

            markdown = fc_res.get("markdown", "")
            content_hash = compute_content_hash(markdown)
            prev_hash = get_source_hash(source_id, db_path=resolved_db)
            changed = prev_hash != content_hash

            relevant, relevance_reason = is_markdown_relevant(markdown)

            if not relevant:
                upsert_source_snapshot(
                    source_id=source_id,
                    url=url,
                    content_hash=content_hash,
                    chars=len(markdown),
                    timestamp=now_iso,
                    changed=changed,
                    db_path=resolved_db,
                )
                source_reports.append(
                    {
                        "source_id": source_id,
                        "source_type": source_type,
                        "url": url,
                        "status": "omitida_sin_relevancia",
                        "reason": relevance_reason,
                        "credits_used": credits,
                        "chars": len(markdown),
                        "gemini_called": False,
                        "notices_found": 0,
                    }
                )
                continue

            if not changed and not force_reprocess:
                upsert_source_snapshot(
                    source_id=source_id,
                    url=url,
                    content_hash=content_hash,
                    chars=len(markdown),
                    timestamp=now_iso,
                    changed=False,
                    db_path=resolved_db,
                )
                source_reports.append(
                    {
                        "source_id": source_id,
                        "source_type": source_type,
                        "url": url,
                        "status": "omitida_sin_cambios",
                        "credits_used": credits,
                        "chars": len(markdown),
                        "gemini_called": False,
                        "notices_found": 0,
                    }
                )
                continue

            if gemini_circuit_open or gemini_calls_made >= max_gemini_calls:
                reason = "circuit_breaker_gemini" if gemini_circuit_open else "limite_llamadas_gemini"
                source_reports.append(
                    {
                        "source_id": source_id,
                        "source_type": source_type,
                        "url": url,
                        "status": "omitida_proteccion_cuota",
                        "reason": reason,
                        "credits_used": credits,
                        "gemini_called": False,
                        "notices_found": 0,
                    }
                )
                continue

            gemini_calls_made += 1
            gm_res = extract_notices_from_markdown(
                markdown,
                institucion=institucion,
                categoria_default=categoria_default,
                fuente_url=url,
                source_type=source_type,
                model=gemini_model,
                max_notices=max_notices_per_source,
            )
            usage = gm_res.get("usage") or {}
            total_gemini_prompt_tokens += int(usage.get("prompt_tokens") or 0)
            total_gemini_candidates_tokens += int(usage.get("candidates_tokens") or 0)
            total_gemini_tokens += int(usage.get("total_tokens") or 0)

            if not gm_res.get("ok"):
                if gm_res.get("fatal"):
                    gemini_circuit_open = True
                errors.append(
                    {
                        "source_id": source_id,
                        "stage": "gemini",
                        "error_type": gm_res.get("error_type"),
                        "status_code": gm_res.get("status_code"),
                        "fatal": bool(gm_res.get("fatal")),
                        "error": gm_res.get("error"),
                    }
                )
                source_reports.append(
                    {
                        "source_id": source_id,
                        "source_type": source_type,
                        "url": url,
                        "status": "error_gemini",
                        "credits_used": credits,
                        "gemini_called": True,
                        "gemini_tokens": usage.get("total_tokens") or 0,
                        "notices_found": 0,
                        "error": gm_res.get("error"),
                    }
                )
                continue

            stats = _process_extracted_items(
                items=gm_res.get("items", []),
                raw_markdown=markdown,
                source_id=source_id,
                institucion=institucion,
                source_type=source_type,
                categoria_default=categoria_default,
                source_url=url,
                allowed_domains=allowed_domains,
                is_historical_source=is_historical_source,
                mode=mode,
                today=today,
                now_dt=now_dt,
                now_iso=now_iso,
                fetched_at_iso=source_fetched_at,
                processing_method="gemini_api",
                db_path=resolved_db,
                validated_notices=validated_notices,
                new_alerts=new_alerts,
                avisos_v1=avisos_v1,
                live_outbox_avisos=live_outbox_avisos,
                detailed_records=detailed_records,
                vigencia_counts=vigencia_counts,
                errors=errors,
            )
            duplicates_skipped += int(stats["duplicates_skipped"])

            if not stats["had_validation_error"]:
                upsert_source_snapshot(
                    source_id=source_id,
                    url=url,
                    content_hash=content_hash,
                    chars=len(markdown),
                    timestamp=now_iso,
                    changed=True,
                    db_path=resolved_db,
                )

            source_reports.append(
                {
                    "source_id": source_id,
                    "source_type": source_type,
                    "url": url,
                    "status": "procesada_con_observaciones" if stats["had_validation_error"] else "procesada",
                    "snapshot_updated": not bool(stats["had_validation_error"]),
                    "credits_used": credits,
                    "chars": len(markdown),
                    "gemini_called": True,
                    "gemini_model": gm_res.get("model"),
                    "gemini_tokens": usage.get("total_tokens") or 0,
                    "notices_found": int(stats["valid_count"]),
                    "notices_new_in_db": int(stats["new_count"]),
                    "notices_rejected": int(stats["rejected_count"]),
                }
            )

        # Conservar avisos live válidos en cola local (outbox) y sincronizar solo si se habilitó expresamente
        backend_sync_report: dict[str, Any]
        if mode == "live":
            enqueued = enqueue_outbox_avisos(
                [a.model_dump() for a in live_outbox_avisos],
                timestamp=now_iso,
                db_path=resolved_db,
            )
            if sync_backend:
                client = backend_client or BackendClient(db_path=resolved_db)
                backend_sync_report = client.import_avisos(live_outbox_avisos, include_pending_outbox=True)
            else:
                backend_sync_report = {
                    "enabled": False,
                    "status": "solo_exportacion_local",
                    "enqueued_for_future_sync": enqueued,
                }
        else:
            backend_sync_report = {
                "enabled": False,
                "status": "bloqueado_en_modo_no_live",
            }

        payload = {
            "metadata": {
                "generated_at": now_iso,
                "timezone": "America/La_Paz",
                "mode": mode,
                "is_demo": False,
                "is_historical": mode == "historical_test",
                "publish_to_citizens": mode == "live",
                "backend_sync": backend_sync_report,
                "sources_evaluated": len(sources),
                "total_validados": len(validated_notices),
                "total_avisos_v1": len(avisos_v1),
                "nuevas_alertas": len(new_alerts),
                "duplicados_omitidos": duplicates_skipped,
                "conteo_vigencia": vigencia_counts,
                "consumo": {
                    "firecrawl_calls": firecrawl_calls_made,
                    "firecrawl_credits": total_firecrawl_credits,
                    "gemini_calls": gemini_calls_made,
                    "gemini_prompt_tokens": total_gemini_prompt_tokens,
                    "gemini_candidates_tokens": total_gemini_candidates_tokens,
                    "gemini_total_tokens": total_gemini_tokens,
                },
                "fuentes": source_reports,
                "errores": errors,
            },
            "alertas_nuevas": [n.model_dump() for n in new_alerts],
            "comunicados": [n.model_dump() for n in validated_notices],
            "registros_detallados": detailed_records,
        }

        if resolved_out is not None:
            _write_json_atomic(resolved_out, payload)
        if resolved_avisos is not None:
            export_avisos_v1_json(avisos_v1, resolved_avisos)

        return {
            "alerts": new_alerts,
            "notices": validated_notices,
            "avisos_v1": avisos_v1,
            "payload": payload,
            "output_path": str(resolved_out) if resolved_out else None,
            "avisos_output_path": str(resolved_avisos) if resolved_avisos else None,
            "backend_sync": backend_sync_report,
        }


def collect_notices(
    *,
    mode: CollectionMode = "live",
    source_ids: list[str] | None = None,
    force_reprocess: bool = False,
    export_json: bool = True,
    max_notices_per_source: int = 10,
    sync_backend: bool = False,
) -> list[Comunicado]:
    """Interfaz pública principal compatible con `shared.models.Comunicado`.

    Devuelve únicamente comunicados validados nuevos y vigentes (`vigencia == "vigente"`).
    Además exporta localmente `output/comunicados.json` y `output/avisos.json` (contrato V1).
    """
    try:
        result = collect_notices_detailed(
            mode=mode,
            source_ids=source_ids,
            export_json=export_json,
            force_reprocess=force_reprocess,
            max_notices_per_source=max_notices_per_source,
            sync_backend=sync_backend,
        )
        return result["alerts"]
    except CollectorLockError:
        return []


def get_demo_notices(*, export_json: bool = True) -> list[Comunicado]:
    """Devuelve los comunicados históricos reales de demostración (0 consumo de APIs)."""
    result = collect_notices_detailed(mode="demo", export_json=export_json)
    return result["notices"]


def get_demo_avisos_v1(*, export_json: bool = True) -> list[AvisoV1]:
    """Devuelve los avisos históricos reales de demostración en formato Contrato V1 (0 APIs)."""
    result = collect_notices_detailed(mode="demo", export_json=export_json)
    return result["avisos_v1"]


def regenerate_local_outputs(
    *,
    comunicados_path: str | Path = DEFAULT_OUTPUT_JSON,
    avisos_path: str | Path = DEFAULT_AVISOS_JSON,
    db_path: str | Path = DEFAULT_DB_PATH,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Regenera output/comunicados.json, output/avisos.json y migra backend_outbox usando solo datos locales (0 APIs)."""
    src_path = Path(comunicados_path)
    if not src_path.exists():
        raise FileNotFoundError(f"No existe archivo local para regenerar: {src_path}")

    now_dt = (now or datetime.now(BOLIVIA_TZ)).astimezone(BOLIVIA_TZ)
    now_iso = now_dt.isoformat(timespec="seconds")
    today = now_dt.date()

    existing = json.loads(src_path.read_text(encoding="utf-8"))
    meta = dict(existing.get("metadata", {}))
    records = existing.get("registros_detallados", [])

    updated_records: list[dict[str, Any]] = []
    validated_notices: list[Comunicado] = []
    new_alerts: list[Comunicado] = []
    avisos_v1: list[AvisoV1] = []
    avisos_by_id: dict[str, dict[str, Any]] = {}
    vigencia_counts = {"vigente": 0, "historico": 0, "desconocida": 0}
    temporal_counts = {"upcoming": 0, "active": 0, "expired": 0, "unknown": 0, "cancelled": 0}

    for rec in records:
        notice = Comunicado.model_validate(rec["comunicado"])
        source_type = _normalize_source_type(rec.get("source_type", "official"))
        source_id = rec.get("source_id", "")
        is_hist_src = source_id == "setar_historico"
        old_aviso = rec.get("aviso_v1") or {}
        fetched_at = old_aviso.get("fetched_at") or meta.get("generated_at")

        vigencia = classify_vigencia(
            fecha_evento=notice.fecha_evento,
            fecha_publicacion=None if notice.fecha_publicacion == "desconocida" else notice.fecha_publicacion,
            is_historical_source=is_hist_src,
            titulo=notice.titulo,
            descripcion=notice.descripcion,
            today=today,
        )
        aviso_v1 = adapt_comunicado_to_v1(
            notice,
            fetched_at=fetched_at,
            source_type=source_type,
            vigencia=vigencia,
            is_historical=is_hist_src,
            processing_method="gemini_api",
            now=now_dt,
        )

        vigencia_counts[vigencia] += 1
        temporal_counts[aviso_v1.temporal_status] += 1

        es_nueva_alerta = (
            not is_hist_src
            and bool(rec.get("es_nuevo_en_sqlite", True))
            and vigencia == "vigente"
        )

        update_notice_vigencia(notice.id, vigencia, db_path=db_path)

        validated_notices.append(notice)
        avisos_v1.append(aviso_v1)
        avisos_by_id[notice.id] = aviso_v1.model_dump()
        if es_nueva_alerta:
            new_alerts.append(notice)

        updated_rec = dict(rec)
        updated_rec["comunicado"] = notice.model_dump()
        updated_rec["aviso_v1"] = aviso_v1.model_dump()
        updated_rec["vigencia"] = vigencia
        updated_rec["es_nueva_alerta"] = es_nueva_alerta
        updated_records.append(updated_rec)

    def _migrate_row(notice_id: str, current_payload: dict[str, Any]) -> dict[str, Any] | None:
        if notice_id in avisos_by_id:
            return avisos_by_id[notice_id]
        migrated = dict(current_payload)
        src_type = _normalize_source_type(migrated.get("source_type"))
        migrated["verification_status"] = "official" if src_type == "official" else "reported"
        migrated.setdefault("processing_method", "gemini_api")
        if not migrated.get("starts_at") and migrated.get("temporal_status") == "active":
            migrated["temporal_status"] = "unknown"
        return AvisoV1.model_validate(migrated).model_dump()

    outbox_migrated = migrate_pending_outbox_payloads(
        _migrate_row,
        timestamp=now_iso,
        db_path=db_path,
    )

    meta["regenerated_locally_at"] = now_iso
    meta["total_validados"] = len(validated_notices)
    meta["total_avisos_v1"] = len(avisos_v1)
    meta["nuevas_alertas"] = len(new_alerts)
    meta["conteo_vigencia"] = vigencia_counts
    meta["conteo_temporal_v1"] = temporal_counts
    meta["outbox_migrated_rows"] = outbox_migrated

    new_payload = {
        "metadata": meta,
        "alertas_nuevas": [n.model_dump() for n in new_alerts],
        "comunicados": [n.model_dump() for n in validated_notices],
        "registros_detallados": updated_records,
    }
    _write_json_atomic(src_path, new_payload)
    export_avisos_v1_json(avisos_v1, avisos_path)

    return {
        "comunicados_path": str(src_path),
        "avisos_path": str(avisos_path),
        "total_avisos_v1": len(avisos_v1),
        "nuevas_alertas": len(new_alerts),
        "conteo_vigencia": vigencia_counts,
        "conteo_temporal_v1": temporal_counts,
        "outbox_migrated_rows": outbox_migrated,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ejecución manual del motor recolector de comunicados oficiales de Tarija."
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--historical-test",
        action="store_true",
        help="Ejecuta en modo prueba histórica con BD aislada (no entrega alertas nuevas).",
    )
    mode_group.add_argument(
        "--demo",
        action="store_true",
        help="Ejecuta demostración offline con históricos reales de SETAR (0 créditos API, BD y archivos aislados).",
    )
    mode_group.add_argument(
        "--regenerate-local",
        action="store_true",
        help="Regenera output/comunicados.json, output/avisos.json y migra backend_outbox solo con datos locales (0 APIs).",
    )
    parser.add_argument(
        "--sources",
        nargs="+",
        default=None,
        help="Lista opcional de IDs de fuentes definidas en collector/sources.json.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Reprocesa con Gemini aunque el hash de la página no haya cambiado.",
    )
    parser.add_argument(
        "--max-notices",
        type=int,
        default=10,
        help="Máximo de comunicados a estructurar por fuente (default: 10).",
    )
    parser.add_argument(
        "--max-firecrawl-calls",
        type=int,
        default=6,
        help="Tope máximo de llamadas a Firecrawl por corrida (default: 6).",
    )
    parser.add_argument(
        "--max-gemini-calls",
        type=int,
        default=3,
        help="Tope máximo de llamadas a Gemini por corrida (default: 3).",
    )
    parser.add_argument(
        "--sync-backend",
        action="store_true",
        help="Envía los avisos V1 pendientes al backend configurado en AVISOVIVO_BACKEND_URL (solo modo live).",
    )
    args = parser.parse_args(argv)

    if args.regenerate_local:
        summary = regenerate_local_outputs()
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    mode: CollectionMode = "demo" if args.demo else ("historical_test" if args.historical_test else "live")
    try:
        result = collect_notices_detailed(
            mode=mode,
            source_ids=args.sources,
            force_reprocess=args.force,
            max_notices_per_source=args.max_notices,
            max_firecrawl_calls=args.max_firecrawl_calls,
            max_gemini_calls=args.max_gemini_calls,
            sync_backend=bool(args.sync_backend and mode == "live"),
        )
    except CollectorLockError as exc:
        print(json.dumps({"ok": False, "error_type": "concurrent_execution", "error": str(exc)}, ensure_ascii=False))
        return 2

    print(json.dumps(result["payload"]["metadata"], ensure_ascii=False, indent=2))
    print(f"Exportado interno: {result['output_path']}")
    print(f"Exportado V1: {result['avisos_output_path']}")
    return 0 if not result["payload"]["metadata"]["errores"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
