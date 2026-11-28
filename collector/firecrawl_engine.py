"""Motor de extracción de fuentes oficiales mediante Firecrawl."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dotenv import load_dotenv
from firecrawl import (
    Firecrawl,
    FirecrawlError,
    PaymentRequiredError,
    RateLimitError,
    RequestTimeoutError,
    UnauthorizedError,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = REPO_ROOT / ".env"
DEFAULT_TIMEOUT_SECONDS = 30.0


def _load_firecrawl_api_key() -> str:
    """Carga FIRECRAWL_API_KEY desde .env sin exponer su valor."""
    load_dotenv(DEFAULT_ENV_PATH, override=False)
    api_key = os.getenv("FIRECRAWL_API_KEY", "").strip()
    if not api_key:
        raise ValueError("FIRECRAWL_API_KEY no está configurada en .env.")
    return api_key


def _validate_target_url(url: str) -> str:
    """Verifica que la URL a consultar use http/https y tenga host válido."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError(f"URL no válida o no autorizada para extracción: {url!r}")
    return cleaned


def get_firecrawl_client(*, timeout: float = DEFAULT_TIMEOUT_SECONDS) -> Firecrawl:
    """Inicializa el cliente oficial de Firecrawl con timeout acotado y sin reintentos agresivos."""
    api_key = _load_firecrawl_api_key()
    return Firecrawl(api_key=api_key, timeout=timeout, max_retries=1)


def scrape_markdown(
    url: str,
    output_path: str | Path | None = None,
    *,
    only_main_content: bool = True,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Realiza una única extracción en Markdown de una URL oficial.

    Ante errores de autenticación, pago o cuota detiene la llamada inmediatamente
    y devuelve `fatal=True` para cortar el ciclo sin gastar créditos extra.
    """
    try:
        safe_url = _validate_target_url(url)
        client = get_firecrawl_client(timeout=timeout)
        doc = client.scrape(
            safe_url,
            formats=["markdown"],
            only_main_content=only_main_content,
        )
    except UnauthorizedError as exc:
        return {
            "ok": False,
            "fatal": True,
            "url": url,
            "credits_used": 0,
            "error_type": "auth_error",
            "error": f"Autenticación rechazada por Firecrawl: {exc}",
        }
    except (PaymentRequiredError, RateLimitError) as exc:
        return {
            "ok": False,
            "fatal": True,
            "url": url,
            "credits_used": 0,
            "error_type": "quota_or_rate_limit",
            "error": f"Cuota o límite alcanzado en Firecrawl: {exc}",
        }
    except RequestTimeoutError as exc:
        return {
            "ok": False,
            "fatal": False,
            "url": url,
            "credits_used": 0,
            "error_type": "timeout_error",
            "error": f"Tiempo de espera agotado en Firecrawl: {exc}",
        }
    except ValueError as exc:
        return {
            "ok": False,
            "fatal": "FIRECRAWL_API_KEY" in str(exc),
            "url": url,
            "credits_used": 0,
            "error_type": "config_or_url_error",
            "error": str(exc),
        }
    except (FirecrawlError, Exception) as exc:
        return {
            "ok": False,
            "fatal": False,
            "url": url,
            "credits_used": 0,
            "error_type": type(exc).__name__,
            "error": str(exc),
        }

    markdown = getattr(doc, "markdown", None) or ""
    metadata = getattr(doc, "metadata", None)

    saved_path: str | None = None
    if output_path is not None and markdown.strip():
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(markdown, encoding="utf-8")
        saved_path = str(dest)

    return {
        "ok": bool(markdown.strip()),
        "fatal": False,
        "url": safe_url,
        "source_url": getattr(metadata, "source_url", None) or safe_url,
        "title": getattr(metadata, "title", None),
        "status_code": getattr(metadata, "status_code", None),
        "credits_used": getattr(metadata, "credits_used", None),
        "chars": len(markdown),
        "lines": len(markdown.splitlines()),
        "output_path": saved_path,
        "markdown": markdown,
        "error": None if markdown.strip() else "Firecrawl devolvió Markdown vacío.",
    }
