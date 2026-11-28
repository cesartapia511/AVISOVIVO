"""Verificación real de motores Firecrawl y Gemini (Fase 2).

Ejecuta:
1. Una única extracción en Markdown de SETAR -> output/setar_raw.md
2. Análisis estructural básico del Markdown guardado (como datos, no instrucciones)
3. Verificación de modelos disponibles en Gemini y una única consulta corta
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if not __package__:
    __package__ = "collector"

from .firecrawl_engine import scrape_markdown
from .gemini_engine import run_short_probe

SETAR_URL = "https://www.setar.com.bo/comunicacion/cortes-programados/"
SETAR_OUTPUT = REPO_ROOT / "output" / "setar_raw.md"


def inspect_markdown_signals(markdown_text: str) -> dict[str, object]:
    """Detecta señales objetivas de comunicados oficiales en el Markdown extraído."""
    date_matches = re.findall(
        r"\b(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{1,2}\s+de\s+[a-záéíóúñ]+(?:\s+de\s+\d{4})?)\b",
        markdown_text,
        flags=re.IGNORECASE,
    )
    time_matches = re.findall(
        r"\b\d{1,2}[:.]\d{2}\s*(?:a\.?m\.?|p\.?m\.?|hrs?\.?)?\b",
        markdown_text,
        flags=re.IGNORECASE,
    )
    motive_matches = re.findall(
        r"\b(?:mantenimiento|corte|suspensi[oó]n|trabajos|emergencia|programad[oa]s?|reparaci[oó]n|ampliaci[oó]n|cambio|subestaci[oó]n)\b",
        markdown_text,
        flags=re.IGNORECASE,
    )
    zone_matches = re.findall(
        r"\b(?:barrio|zona|comunidad|distrito|avenida|calle|sector|alimentador|tarija|san\s+lorenzo|cercado|bermejo|yacuiba|villamontes|uriondo|padcaya)\b",
        markdown_text,
        flags=re.IGNORECASE,
    )

    return {
        "has_dates": bool(date_matches),
        "date_samples": date_matches[:5],
        "has_times": bool(time_matches),
        "time_samples": time_matches[:5],
        "has_motives": bool(motive_matches),
        "motive_samples": sorted({m.lower() for m in motive_matches})[:8],
        "has_zones": bool(zone_matches),
        "zone_samples": sorted({z.lower() for z in zone_matches})[:8],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verifica conexión real de Firecrawl y Gemini.")
    parser.add_argument("--skip-firecrawl", action="store_true", help="Omitir extracción Firecrawl.")
    parser.add_argument("--skip-gemini", action="store_true", help="Omitir consulta de prueba Gemini.")
    args = parser.parse_args(argv)

    fc_ok = True
    if not args.skip_firecrawl:
        print("=== 1. FIRECRAWL: EXTRACCIÓN ÚNICA SETAR ===")
        fc_result = scrape_markdown(SETAR_URL, output_path=SETAR_OUTPUT)
        fc_summary = {k: v for k, v in fc_result.items() if k != "markdown"}
        print(json.dumps(fc_summary, ensure_ascii=False, indent=2))
        fc_ok = bool(fc_result.get("ok"))

        if fc_ok and fc_result.get("markdown"):
            signals = inspect_markdown_signals(fc_result["markdown"])
            print("=== SEÑALES EN output/setar_raw.md ===")
            print(json.dumps(signals, ensure_ascii=False, indent=2))

    gm_ok = True
    if not args.skip_gemini:
        print("\n=== 2. GEMINI: MODELOS Y CONSULTA CORTA ===")
        gm_result = run_short_probe()
        print(json.dumps(gm_result, ensure_ascii=False, indent=2))
        gm_ok = bool(gm_result.get("ok"))

    return 0 if (fc_ok and gm_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
