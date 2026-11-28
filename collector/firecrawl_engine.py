"""Motor de extracción de fuentes oficiales mediante Firecrawl."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from firecrawl import (
    Firecrawl,
    FirecrawlError,
    PaymentRequiredError,
    RateLimitError,
    UnauthorizedError,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = REPO_ROOT / ".env"


def _load_firecrawl_api_key() -> str:
    """Carga FIRECRAWL_API_KEY desde .env sin exponer su valor."""
    load_dotenv(DEFAULT_ENV_PATH, override=False)
    api_key = os.getenv("FIRECRAWL_API_KEY", "").strip()
    if not api_key:
        raise ValueError("FIRECRAWL_API_KEY no está configurada en .env.")
    return api_key


def get_firecrawl_client() -> Firecrawl:
    """Inicializa el cliente oficial de Firecrawl sin reintentos excesivos."""
    api_key = _load_firecrawl_api_key()
    return Firecrawl(api_key=api_key, max_retries=1)


def scrape_markdown(
    url: str,
    output_path: str | Path | None = None,
    *,
    only_main_content: bool = True,
) -> dict[str, Any]:
    """Realiza una única extracción en Markdown de una URL oficial.

    Si ocurre un error de autenticación, cuota o pago, detiene la ejecución
    inmediatamente y devuelve el diagnóstico sin reintentar.
    """
    try:
        client = get_firecrawl_client()
        doc = client.scrape(
            url,
            formats=["markdown"],
            only_main_content=only_main_content,
        )
    except UnauthorizedError as exc:
        return {
            "ok": False,
            "url": url,
            "error_type": "auth_error",
            "error": f"Autenticación rechazada por Firecrawl: {exc}",
        }
    except (PaymentRequiredError, RateLimitError) as exc:
        return {
            "ok": False,
            "url": url,
            "error_type": "quota_or_rate_limit",
            "error": f"Cuota o límite alcanzado en Firecrawl: {exc}",
        }
    except (FirecrawlError, ValueError, Exception) as exc:
        return {
            "ok": False,
            "url": url,
            "error_type": type(exc).__name__,
            "error": str(exc),
        }

    markdown = getattr(doc, "markdown", None) or ""
    metadata = getattr(doc, "metadata", None)

    saved_path: str | None = None
    if output_path is not None:
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(markdown, encoding="utf-8")
        saved_path = str(dest)

    return {
        "ok": bool(markdown.strip()),
        "url": url,
        "source_url": getattr(metadata, "source_url", None) or url,
        "title": getattr(metadata, "title", None),
        "status_code": getattr(metadata, "status_code", None),
        "credits_used": getattr(metadata, "credits_used", None),
        "chars": len(markdown),
        "lines": len(markdown.splitlines()),
        "output_path": saved_path,
        "markdown": markdown,
        "error": None if markdown.strip() else "Firecrawl devolvió Markdown vacío.",
    }
