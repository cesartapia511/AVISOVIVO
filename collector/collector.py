"""Motor recolector principal de comunicados oficiales de Tarija (AVISOVIVO).

Expone `collect_notices()` compatible con `shared.models.Comunicado` y ejecución
manual mediante `python -m collector.collector`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from collector.firecrawl_engine import scrape_markdown
from collector.gemini_engine import DEFAULT_FLASH_MODEL, extract_notices_from_markdown
from collector.storage import (
    DEFAULT_DB_PATH,
    compute_content_hash,
    compute_notice_fingerprint,
    get_source_hash,
    init_db,
    insert_notice_if_new,
    upsert_source_snapshot,
)
from shared.models import Comunicado

SOURCES_PATH = Path(__file__).resolve().parent / "sources.json"
DEFAULT_OUTPUT_JSON = REPO_ROOT / "output" / "comunicados.json"
DEFAULT_RAW_DIR = REPO_ROOT / "output" / "raw"
BOLIVIA_TZ = ZoneInfo("America/La_Paz")

CollectionMode = Literal["live", "historical_test"]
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
    r"energ[ií]a|el[eé]ctric[oa]|barrio(?:s)?|zona(?:s)?|sistema\s+central)\b",
    flags=re.IGNORECASE,
)

DATE_PATTERN = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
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
    """Carga y filtra las fuentes oficiales según el modo de ejecución."""
    raw = json.loads(Path(sources_path).read_text(encoding="utf-8"))
    sources: list[dict[str, Any]] = [s for s in raw.get("sources", []) if s.get("enabled", True)]

    if source_ids:
        wanted = {sid.strip() for sid in source_ids}
        return [s for s in sources if s.get("id") in wanted]

    if mode == "historical_test":
        return [s for s in sources if s.get("is_historical", False)]

    return [s for s in sources if not s.get("is_historical", False)]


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


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})", value.strip())
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def classify_vigencia(
    *,
    fecha_evento: str | None,
    fecha_publicacion: str | None,
    is_historical_source: bool,
    today: date | None = None,
) -> Vigencia:
    """Clasifica un comunicado como vigente, historico o desconocida."""
    ref_day = today or datetime.now(BOLIVIA_TZ).date()
    event_date = _parse_iso_date(fecha_evento)
    pub_date = _parse_iso_date(fecha_publicacion)

    if event_date is not None:
        return "vigente" if event_date >= ref_day else "historico"

    if pub_date is not None:
        age_days = (ref_day - pub_date).days
        if age_days < 0:
            return "vigente"
        return "vigente" if age_days <= 7 else "historico"

    if is_historical_source:
        return "historico"

    return "desconocida"


def _build_notice_id(source_id: str, fingerprint: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", source_id.lower()).strip("-")
    return f"{slug}-{fingerprint[:10]}"


def collect_notices_detailed(
    *,
    mode: CollectionMode = "live",
    source_ids: list[str] | None = None,
    sources_path: str | Path = SOURCES_PATH,
    db_path: str | Path = DEFAULT_DB_PATH,
    output_json_path: str | Path | None = DEFAULT_OUTPUT_JSON,
    save_raw_markdown: bool = True,
    force_reprocess: bool = False,
    gemini_model: str = DEFAULT_FLASH_MODEL,
    max_notices_per_source: int = 10,
) -> dict[str, Any]:
    """Ejecuta el pipeline completo de recolección, validación, deduplicación y exportación."""
    init_db(db_path)
    now_dt = datetime.now(BOLIVIA_TZ)
    now_iso = now_dt.isoformat(timespec="seconds")
    today = now_dt.date()

    sources = load_sources(sources_path, mode=mode, source_ids=source_ids)
    validated_notices: list[Comunicado] = []
    new_alerts: list[Comunicado] = []
    detailed_records: list[dict[str, Any]] = []
    source_reports: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    total_firecrawl_credits = 0
    total_gemini_prompt_tokens = 0
    total_gemini_candidates_tokens = 0
    total_gemini_tokens = 0
    vigencia_counts = {"vigente": 0, "historico": 0, "desconocida": 0}
    duplicates_skipped = 0

    for source in sources:
        source_id = source["id"]
        institucion = source["institucion"]
        categoria_default = source.get("categoria_default", "general")
        url = source["url"]
        is_historical_source = bool(source.get("is_historical", False))

        raw_out = (DEFAULT_RAW_DIR / f"{source_id}.md") if save_raw_markdown else None
        fc_res = scrape_markdown(url, output_path=raw_out)

        credits = fc_res.get("credits_used") or 0
        if isinstance(credits, (int, float)):
            total_firecrawl_credits += int(credits)

        if not fc_res.get("ok"):
            err = {
                "source_id": source_id,
                "stage": "firecrawl",
                "error_type": fc_res.get("error_type"),
                "error": fc_res.get("error"),
            }
            errors.append(err)
            source_reports.append(
                {
                    "source_id": source_id,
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
        prev_hash = get_source_hash(source_id, db_path=db_path)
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
                db_path=db_path,
            )
            source_reports.append(
                {
                    "source_id": source_id,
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
                db_path=db_path,
            )
            source_reports.append(
                {
                    "source_id": source_id,
                    "url": url,
                    "status": "omitida_sin_cambios",
                    "credits_used": credits,
                    "chars": len(markdown),
                    "gemini_called": False,
                    "notices_found": 0,
                }
            )
            continue

        gm_res = extract_notices_from_markdown(
            markdown,
            institucion=institucion,
            categoria_default=categoria_default,
            fuente_url=url,
            model=gemini_model,
            max_notices=max_notices_per_source,
        )
        usage = gm_res.get("usage") or {}
        total_gemini_prompt_tokens += int(usage.get("prompt_tokens") or 0)
        total_gemini_candidates_tokens += int(usage.get("candidates_tokens") or 0)
        total_gemini_tokens += int(usage.get("total_tokens") or 0)

        if not gm_res.get("ok"):
            err = {
                "source_id": source_id,
                "stage": "gemini",
                "error_type": gm_res.get("error_type"),
                "status_code": gm_res.get("status_code"),
                "error": gm_res.get("error"),
            }
            errors.append(err)
            source_reports.append(
                {
                    "source_id": source_id,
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

        upsert_source_snapshot(
            source_id=source_id,
            url=url,
            content_hash=content_hash,
            chars=len(markdown),
            timestamp=now_iso,
            changed=True,
            db_path=db_path,
        )

        source_new_count = 0
        source_valid_count = 0

        for item in gm_res.get("items", []):
            titulo = (item.get("titulo") or "").strip()
            descripcion = (item.get("descripcion") or "").strip()
            evidencia = (item.get("evidencia_textual") or "").strip()
            if not titulo or not descripcion:
                continue

            item_url = (item.get("fuente_url") or "").strip()
            if not item_url.startswith(("http://", "https://")):
                item_url = url

            fecha_pub = (item.get("fecha_publicacion") or "").strip() or "desconocida"
            fecha_evento = (item.get("fecha_evento") or "").strip() or None
            hora_inicio = (item.get("hora_inicio") or "").strip() or None
            hora_fin = (item.get("hora_fin") or "").strip() or None
            categoria = (item.get("categoria") or "").strip().lower() or categoria_default
            zonas = [z.strip() for z in (item.get("zonas_afectadas") or []) if isinstance(z, str) and z.strip()]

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
                today=today,
            )
            vigencia_counts[vigencia] += 1
            source_valid_count += 1

            is_new = insert_notice_if_new(
                notice_dict=notice.model_dump(),
                fingerprint=fingerprint,
                source_id=source_id,
                vigencia=vigencia,
                evidencia_textual=evidencia or descripcion[:260],
                is_historical_source=is_historical_source,
                first_seen_at=now_iso,
                db_path=db_path,
            )
            if not is_new:
                duplicates_skipped += 1
            else:
                source_new_count += 1

            es_nueva_alerta = (
                mode == "live"
                and not is_historical_source
                and is_new
                and vigencia != "historico"
            )

            validated_notices.append(notice)
            if es_nueva_alerta:
                new_alerts.append(notice)

            detailed_records.append(
                {
                    "comunicado": notice.model_dump(),
                    "vigencia": vigencia,
                    "es_nuevo_en_sqlite": is_new,
                    "es_nueva_alerta": es_nueva_alerta,
                    "evidencia_textual": evidencia or descripcion[:260],
                    "source_id": source_id,
                }
            )

        source_reports.append(
            {
                "source_id": source_id,
                "url": url,
                "status": "procesada",
                "credits_used": credits,
                "chars": len(markdown),
                "gemini_called": True,
                "gemini_model": gm_res.get("model"),
                "gemini_tokens": usage.get("total_tokens") or 0,
                "notices_found": source_valid_count,
                "notices_new_in_db": source_new_count,
            }
        )

    payload = {
        "metadata": {
            "generated_at": now_iso,
            "timezone": "America/La_Paz",
            "mode": mode,
            "sources_evaluated": len(sources),
            "total_validados": len(validated_notices),
            "nuevas_alertas": len(new_alerts),
            "duplicados_omitidos": duplicates_skipped,
            "conteo_vigencia": vigencia_counts,
            "consumo": {
                "firecrawl_credits": total_firecrawl_credits,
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

    if output_json_path is not None:
        out_path = Path(output_json_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    return {
        "alerts": new_alerts,
        "notices": validated_notices,
        "payload": payload,
        "output_path": str(output_json_path) if output_json_path else None,
    }


def collect_notices(
    *,
    mode: CollectionMode = "live",
    source_ids: list[str] | None = None,
    force_reprocess: bool = False,
    export_json: bool = True,
    max_notices_per_source: int = 10,
) -> list[Comunicado]:
    """Interfaz pública principal para consumidores externos (`main.py`, `design`, `telegram_bot`).

    Devuelve únicamente comunicados validados con `shared.models.Comunicado` elegibles
    como alertas nuevas. En modo `historical_test`, siempre devuelve una lista vacía `[]`
    para evitar emitir avisos antiguos como alertas nuevas, mientras registra y exporta
    los resultados en `output/comunicados.json`.
    """
    result = collect_notices_detailed(
        mode=mode,
        source_ids=source_ids,
        output_json_path=DEFAULT_OUTPUT_JSON if export_json else None,
        force_reprocess=force_reprocess,
        max_notices_per_source=max_notices_per_source,
    )
    return result["alerts"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ejecución manual del motor recolector de comunicados oficiales de Tarija."
    )
    parser.add_argument(
        "--historical-test",
        action="store_true",
        help="Ejecuta en modo prueba histórica (no entrega avisos antiguos como nuevas alertas).",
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
    args = parser.parse_args(argv)

    mode: CollectionMode = "historical_test" if args.historical_test else "live"
    result = collect_notices_detailed(
        mode=mode,
        source_ids=args.sources,
        force_reprocess=args.force,
        max_notices_per_source=args.max_notices,
    )
    print(json.dumps(result["payload"]["metadata"], ensure_ascii=False, indent=2))
    print(f"Exportado en: {result['output_path']}")
    return 0 if not result["payload"]["metadata"]["errores"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
