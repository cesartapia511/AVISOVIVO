"""Ejecutor periódico controlado para el motor recolector de AVISOVIVO.

No se inicia automáticamente. Garantiza:
- Intervalo mínimo seguro (>= 15 minutos) para evitar ciclos agresivos.
- Exclusión mutua mediante lock para impedir ejecuciones simultáneas.
- Límites de consumo de Firecrawl y Gemini por ciclo.
- Manejo aislado de errores por ciclo y cierre limpio ante SIGINT/SIGTERM.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Any, Callable
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if not __package__:
    __package__ = "collector"

from .collector import collect_notices_detailed
from .storage import CollectorLockError

MIN_INTERVAL_MINUTES = 15
DEFAULT_INTERVAL_MINUTES = 60
BOLIVIA_TZ = ZoneInfo("America/La_Paz")


def validate_interval_minutes(interval_minutes: int) -> int:
    """Rechaza intervalos agresivos menores al mínimo seguro."""
    if interval_minutes < MIN_INTERVAL_MINUTES:
        raise ValueError(
            f"Intervalo demasiado agresivo ({interval_minutes} min). "
            f"El mínimo permitido es {MIN_INTERVAL_MINUTES} minutos."
        )
    return interval_minutes


def run_periodic_collector(
    *,
    interval_minutes: int = DEFAULT_INTERVAL_MINUTES,
    max_cycles: int | None = None,
    source_ids: list[str] | None = None,
    max_firecrawl_calls: int = 6,
    max_gemini_calls: int = 3,
    sync_backend: bool = False,
    stop_event: Event | None = None,
    runner: Callable[..., dict[str, Any]] = collect_notices_detailed,
) -> list[dict[str, Any]]:
    """Ejecuta ciclos periódicos acotados con manejo de errores y apagado limpio."""
    interval = validate_interval_minutes(interval_minutes)
    stop = stop_event or Event()
    history: list[dict[str, Any]] = []
    cycle = 0

    while not stop.is_set():
        if max_cycles is not None and cycle >= max_cycles:
            break

        cycle += 1
        started_at = datetime.now(BOLIVIA_TZ).isoformat(timespec="seconds")
        try:
            res = runner(
                mode="live",
                source_ids=source_ids,
                max_firecrawl_calls=max_firecrawl_calls,
                max_gemini_calls=max_gemini_calls,
                sync_backend=sync_backend,
                use_lock=True,
            )
            meta = res["payload"]["metadata"]
            summary = {
                "cycle": cycle,
                "started_at": started_at,
                "status": "ok" if not meta["errores"] else "ok_with_errors",
                "nuevas_alertas": meta["nuevas_alertas"],
                "consumo": meta["consumo"],
                "errores": len(meta["errores"]),
            }
        except CollectorLockError as exc:
            summary = {
                "cycle": cycle,
                "started_at": started_at,
                "status": "skipped_locked",
                "error": str(exc),
            }
        except Exception as exc:
            summary = {
                "cycle": cycle,
                "started_at": started_at,
                "status": "cycle_error",
                "error": str(exc),
            }

        history.append(summary)
        print(json.dumps(summary, ensure_ascii=False), flush=True)

        if max_cycles is not None and cycle >= max_cycles:
            break

        stop.wait(timeout=interval * 60)

    return history


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Ejecución periódica controlada del recolector AVISOVIVO (no se inicia sola)."
    )
    parser.add_argument(
        "--interval-minutes",
        type=int,
        default=DEFAULT_INTERVAL_MINUTES,
        help=f"Intervalo entre ciclos en minutos (mínimo {MIN_INTERVAL_MINUTES}, default {DEFAULT_INTERVAL_MINUTES}).",
    )
    parser.add_argument(
        "--max-cycles",
        type=int,
        default=None,
        help="Número máximo de ciclos antes de detenerse (omitir para correr hasta Ctrl+C).",
    )
    parser.add_argument(
        "--sources",
        nargs="+",
        default=None,
        help="IDs de fuentes opcionales de collector/sources.json.",
    )
    parser.add_argument(
        "--max-firecrawl-calls",
        type=int,
        default=6,
        help="Tope de llamadas a Firecrawl por ciclo (default: 6).",
    )
    parser.add_argument(
        "--max-gemini-calls",
        type=int,
        default=3,
        help="Tope de llamadas a Gemini por ciclo (default: 3).",
    )
    parser.add_argument(
        "--sync-backend",
        action="store_true",
        help="Habilita el envío al backend configurado en AVISOVIVO_BACKEND_URL (desactivado por defecto).",
    )
    args = parser.parse_args(argv)

    stop = Event()

    def _handle_signal(_signum: int, _frame: Any) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    try:
        run_periodic_collector(
            interval_minutes=args.interval_minutes,
            max_cycles=args.max_cycles,
            source_ids=args.sources,
            max_firecrawl_calls=args.max_firecrawl_calls,
            max_gemini_calls=args.max_gemini_calls,
            sync_backend=args.sync_backend,
            stop_event=stop,
        )
    except ValueError as exc:
        print(f"Error de configuración: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
