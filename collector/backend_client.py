"""Cliente HTTP preparado para importar avisos V1 hacia el backend central.

Endpoint objetivo:
    POST /api/avisos/import

Seguridad:
- Lee variables `AVISOVIVO_BACKEND_URL` y `AVISOVIVO_BACKEND_API_KEY` sin modificar `.env` ni mostrar credenciales.
- Rechaza dominios no confirmados antes de adjuntar credenciales.
- Conserva en SQLite (`backend_outbox`) todos los avisos pendientes si el backend está desconectado o falla.
- Reintenta de forma acotada solo ante fallos transitorios (red, timeout, 429, 5xx).
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

from .adapter import AvisoV1
from .storage import (
    DEFAULT_DB_PATH,
    enqueue_outbox_avisos,
    get_pending_outbox_avisos,
    mark_outbox_failed,
    mark_outbox_sent,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_PATH = REPO_ROOT / ".env"
BOLIVIA_TZ = ZoneInfo("America/La_Paz")

IMPORT_ENDPOINT_PATH = "/api/avisos/import"
AuthMethod = Literal["bearer", "x-api-key", "none"]
TRANSIENT_HTTP_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


def is_publishable_for_citizens(aviso: AvisoV1 | dict[str, Any]) -> bool:
    """Garantiza que ningún aviso pendiente, vencido, cancelado o desconocido se publique automáticamente.

    La aprobación administrativa (`review_status == 'approved'`) es estrictamente independiente
    de la procedencia (`source_type`) y de la verificación de fuente (`verification_status`).
    """
    item = aviso if isinstance(aviso, AvisoV1) else AvisoV1.model_validate(aviso)
    return item.review_status == "approved" and item.temporal_status in ("upcoming", "active")


def _now_iso() -> str:
    return datetime.now(BOLIVIA_TZ).isoformat(timespec="seconds")


def _compute_idempotency_key(avisos_dicts: list[dict[str, Any]]) -> str:
    ids = sorted(str(item["id"]) for item in avisos_dicts)
    return hashlib.sha256("|".join(ids).encode("utf-8")).hexdigest()


def _validate_backend_url(
    base_url: str,
    *,
    confirmed_hosts: list[str] | None = None,
) -> str:
    """Valida esquema, ausencia de credenciales en URL y pertenencia a un host confirmado."""
    cleaned = (base_url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("AVISOVIVO_BACKEND_URL no está configurada.")

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL de backend inválida: se requiere esquema http/https y host válido.")
    if parsed.username or parsed.password:
        raise ValueError("La URL del backend no debe contener credenciales embebidas.")

    host = parsed.hostname.lower().rstrip(".")
    is_local = host in ("localhost", "127.0.0.1", "::1")

    env_hosts = [
        h.strip().lower().rstrip(".")
        for h in os.getenv("AVISOVIVO_BACKEND_ALLOWED_HOSTS", "").split(",")
        if h.strip()
    ]
    allowlist = [h.strip().lower().rstrip(".") for h in (confirmed_hosts or []) if h.strip()] + env_hosts

    if not allowlist and not is_local:
        raise ValueError(
            f"Host de backend '{host}' no está confirmado. "
            "Configure confirmed_hosts o AVISOVIVO_BACKEND_ALLOWED_HOSTS antes de enviar credenciales."
        )

    if allowlist and not any(host == dom or host.endswith(f".{dom}") for dom in allowlist):
        raise ValueError(f"Host de backend '{host}' fuera de la lista de dominios confirmados.")

    if not is_local and parsed.scheme != "https":
        raise ValueError("Para hosts remotos confirmados el backend debe usar HTTPS.")

    return cleaned


class BackendClient:
    """Cliente HTTP idempotente para `POST /api/avisos/import` con cola local de respaldo."""

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        auth_method: Optional[AuthMethod] = None,
        confirmed_hosts: list[str] | None = None,
        timeout: float = 15.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
        db_path: str | Path = DEFAULT_DB_PATH,
        env_path: str | Path = DEFAULT_ENV_PATH,
    ) -> None:
        load_dotenv(env_path, override=False)
        env_url = os.getenv("AVISOVIVO_BACKEND_URL", "").strip() or os.getenv("BACKEND_IMPORT_URL", "").strip()
        env_key = os.getenv("AVISOVIVO_BACKEND_API_KEY", "").strip() or os.getenv("BACKEND_API_TOKEN", "").strip()
        self.base_url = (base_url if base_url is not None else env_url).strip()
        self._api_key = (api_key if api_key is not None else env_key).strip()
        raw_auth = (
            auth_method
            if auth_method is not None
            else os.getenv("AVISOVIVO_BACKEND_AUTH_METHOD", "bearer")
        ).strip().lower()
        if raw_auth == "bearer":
            self.auth_method: AuthMethod = "bearer"
        elif raw_auth == "x-api-key":
            self.auth_method = "x-api-key"
        elif raw_auth == "none":
            self.auth_method = "none"
        else:
            raise ValueError(f"Método de autenticación no soportado: {raw_auth!r}")
        self.confirmed_hosts = confirmed_hosts
        self.timeout = max(1.0, float(timeout))
        self.max_retries = max(0, min(int(max_retries), 3))
        self.backoff_seconds = max(0.0, float(backoff_seconds))
        self.db_path = Path(db_path)

    def _build_headers(self, idempotency_key: str) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "Idempotency-Key": idempotency_key,
            "User-Agent": "AvisoVivo-Collector/1.0",
        }
        if self.auth_method == "bearer" and self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        elif self.auth_method == "x-api-key" and self._api_key:
            headers["X-API-Key"] = self._api_key
        return headers

    def import_avisos(
        self,
        avisos: Sequence[AvisoV1 | dict[str, Any]],
        *,
        include_pending_outbox: bool = True,
        session: Optional[requests.Session] = None,
    ) -> dict[str, Any]:
        """Valida, encola localmente y envía avisos V1 de forma idempotente al backend."""
        now_iso = _now_iso()
        validated_dicts = [
            (a if isinstance(a, AvisoV1) else AvisoV1.model_validate(a)).model_dump()
            for a in avisos
        ]

        # Siempre conservar localmente en outbox antes de intentar red (cero pérdida)
        enqueued = enqueue_outbox_avisos(validated_dicts, timestamp=now_iso, db_path=self.db_path)

        batch_by_id: dict[str, dict[str, Any]] = {}
        if include_pending_outbox:
            for pending in get_pending_outbox_avisos(db_path=self.db_path):
                batch_by_id[str(pending["id"])] = pending
        for item in validated_dicts:
            batch_by_id[str(item["id"])] = item

        batch = list(batch_by_id.values())
        if not batch:
            return {
                "ok": True,
                "status": "sin_pendientes",
                "enqueued": enqueued,
                "sent_count": 0,
                "pending_count": 0,
                "attempts": 0,
                "error": None,
            }

        try:
            safe_base = _validate_backend_url(self.base_url, confirmed_hosts=self.confirmed_hosts)
        except ValueError as exc:
            return {
                "ok": False,
                "status": "backend_no_configurado_o_no_confirmado",
                "enqueued": enqueued,
                "sent_count": 0,
                "pending_count": len(batch),
                "attempts": 0,
                "error": str(exc),
            }

        if self.auth_method != "none" and not self._api_key:
            return {
                "ok": False,
                "status": "credencial_faltante",
                "enqueued": enqueued,
                "sent_count": 0,
                "pending_count": len(batch),
                "attempts": 0,
                "error": "AVISOVIVO_BACKEND_API_KEY no está configurada para el método de autenticación seleccionado.",
            }

        endpoint = safe_base if safe_base.endswith(IMPORT_ENDPOINT_PATH) else f"{safe_base}{IMPORT_ENDPOINT_PATH}"
        ids = [str(item["id"]) for item in batch]
        headers = self._build_headers(_compute_idempotency_key(batch))
        http_client = session or requests.Session()
        owns_session = session is None

        last_error = ""
        last_status_code: Optional[int] = None
        attempts = 0

        try:
            for attempt in range(self.max_retries + 1):
                attempts = attempt + 1
                try:
                    resp = http_client.post(
                        endpoint,
                        json=batch,
                        headers=headers,
                        timeout=self.timeout,
                    )
                    last_status_code = resp.status_code

                    if 200 <= resp.status_code < 300:
                        parsed_body: Any = None
                        if resp.text.strip():
                            try:
                                parsed_body = resp.json()
                            except ValueError as exc:
                                last_error = f"Respuesta HTTP {resp.status_code} con JSON inválido: {exc}"
                                mark_outbox_failed(
                                    ids,
                                    error_message=last_error,
                                    timestamp=_now_iso(),
                                    db_path=self.db_path,
                                )
                                return {
                                    "ok": False,
                                    "status": "invalid_http_response",
                                    "status_code": resp.status_code,
                                    "enqueued": enqueued,
                                    "sent_count": 0,
                                    "pending_count": len(batch),
                                    "attempts": attempts,
                                    "error": last_error,
                                }

                        mark_outbox_sent(ids, timestamp=_now_iso(), db_path=self.db_path)
                        return {
                            "ok": True,
                            "status": "imported",
                            "status_code": resp.status_code,
                            "enqueued": enqueued,
                            "sent_count": len(batch),
                            "pending_count": 0,
                            "attempts": attempts,
                            "response": parsed_body,
                            "error": None,
                        }

                    last_error = f"HTTP {resp.status_code}: {(resp.text or '').strip()[:300]}"
                    if resp.status_code in TRANSIENT_HTTP_CODES and attempt < self.max_retries:
                        if self.backoff_seconds > 0:
                            time.sleep(self.backoff_seconds * (2**attempt))
                        continue
                    break

                except (requests.Timeout, requests.ConnectionError) as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    if attempt < self.max_retries:
                        if self.backoff_seconds > 0:
                            time.sleep(self.backoff_seconds * (2**attempt))
                        continue
                    break
                except requests.RequestException as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    break
        finally:
            if owns_session:
                http_client.close()

        mark_outbox_failed(ids, error_message=last_error, timestamp=_now_iso(), db_path=self.db_path)
        return {
            "ok": False,
            "status": "delivery_failed_kept_in_outbox",
            "status_code": last_status_code,
            "enqueued": enqueued,
            "sent_count": 0,
            "pending_count": len(batch),
            "attempts": attempts,
            "error": last_error,
        }
