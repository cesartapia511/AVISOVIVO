"""Almacenamiento SQLite local con cierre seguro, deduplicación, outbox y lock de ejecución."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "output" / "collector_state.db"
HISTORICAL_TEST_DB_PATH = REPO_ROOT / "output" / "historical_test_state.db"
DEMO_DB_PATH = REPO_ROOT / "output" / "demo_collector_state.db"
DEFAULT_LOCK_PATH = REPO_ROOT / "output" / ".collector.lock"


class CollectorLockError(RuntimeError):
    """Error lanzado cuando ya existe una ejecución activa del recolector."""


def compute_content_hash(text: str) -> str:
    """Genera un hash SHA-256 estable sobre el Markdown normalizado."""
    normalized = re.sub(r"\s+", " ", text or "").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def compute_notice_fingerprint(
    *,
    source_id: str,
    institucion: str,
    titulo: str,
    fecha_publicacion: str,
    fecha_evento: str | None,
    hora_inicio: str | None,
    fuente_url: str,
) -> str:
    """Genera huella determinista para evitar duplicados entre ejecuciones."""
    parts = [
        source_id.strip().lower(),
        institucion.strip().lower(),
        re.sub(r"\s+", " ", titulo.strip().lower()),
        (fecha_publicacion or "").strip().lower(),
        (fecha_evento or "").strip().lower(),
        (hora_inicio or "").strip().lower(),
        fuente_url.strip().lower(),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


@contextmanager
def _open_connection(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    """Abre conexión SQLite con timeout/WAL y garantiza commit/rollback + cierre real."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=15.0)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def _is_pid_running(pid: int) -> bool:
    """Verifica si un PID sigue activo en el sistema operativo."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


@contextmanager
def execution_lock(
    lock_path: str | Path = DEFAULT_LOCK_PATH,
    *,
    stale_after_seconds: int = 1800,
) -> Iterator[Path]:
    """Evita ejecuciones simultáneas innecesarias mediante lock atómico con recuperación."""
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    acquired = False

    for _ in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                payload = json.dumps({"pid": os.getpid(), "created_at": time.time()})
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            acquired = True
            break
        except FileExistsError:
            stale = False
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                owner_pid = int(raw.get("pid", -1))
                age = time.time() - float(raw.get("created_at", 0.0))
                if not _is_pid_running(owner_pid) or age > stale_after_seconds:
                    stale = True
            except Exception:
                try:
                    age = time.time() - path.stat().st_mtime
                    stale = age > stale_after_seconds
                except FileNotFoundError:
                    stale = True

            if stale:
                try:
                    path.unlink()
                    continue
                except FileNotFoundError:
                    continue
            raise CollectorLockError(
                f"Ya existe una ejecución activa del recolector (lock: {path})."
            )

    if not acquired:
        raise CollectorLockError(f"No fue posible adquirir el lock de ejecución: {path}.")

    try:
        yield path
    finally:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> Path:
    """Crea la base SQLite local y sus tablas si no existen."""
    path = Path(db_path)
    with _open_connection(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS source_snapshots (
                source_id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                chars INTEGER NOT NULL,
                last_checked_at TEXT NOT NULL,
                last_changed_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS notices (
                id TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL UNIQUE,
                source_id TEXT NOT NULL,
                institucion TEXT NOT NULL,
                categoria TEXT NOT NULL,
                titulo TEXT NOT NULL,
                descripcion TEXT NOT NULL,
                fecha_publicacion TEXT NOT NULL,
                fecha_evento TEXT,
                hora_inicio TEXT,
                hora_fin TEXT,
                zonas_afectadas_json TEXT NOT NULL,
                fuente_url TEXT NOT NULL,
                estado TEXT NOT NULL,
                vigencia TEXT NOT NULL,
                evidencia_textual TEXT NOT NULL,
                is_historical_source INTEGER NOT NULL,
                first_seen_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS backend_outbox (
                notice_id TEXT PRIMARY KEY,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                sent_at TEXT
            )
            """
        )
    return path


def get_source_hash(source_id: str, db_path: str | Path = DEFAULT_DB_PATH) -> str | None:
    """Devuelve el último content_hash almacenado para una fuente."""
    with _open_connection(db_path) as conn:
        row = conn.execute(
            "SELECT content_hash FROM source_snapshots WHERE source_id = ?",
            (source_id,),
        ).fetchone()
    return row[0] if row else None


def upsert_source_snapshot(
    *,
    source_id: str,
    url: str,
    content_hash: str,
    chars: int,
    timestamp: str,
    changed: bool,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> None:
    """Registra o actualiza el hash de contenido de una fuente procesada correctamente."""
    with _open_connection(db_path) as conn:
        if changed:
            conn.execute(
                """
                INSERT INTO source_snapshots (source_id, url, content_hash, chars, last_checked_at, last_changed_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    url = excluded.url,
                    content_hash = excluded.content_hash,
                    chars = excluded.chars,
                    last_checked_at = excluded.last_checked_at,
                    last_changed_at = excluded.last_changed_at
                """,
                (source_id, url, content_hash, chars, timestamp, timestamp),
            )
        else:
            conn.execute(
                """
                UPDATE source_snapshots
                SET last_checked_at = ?
                WHERE source_id = ?
                """,
                (timestamp, source_id),
            )


def insert_notice_if_new(
    *,
    notice_dict: dict[str, Any],
    fingerprint: str,
    source_id: str,
    vigencia: str,
    evidencia_textual: str,
    is_historical_source: bool,
    first_seen_at: str,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> bool:
    """Inserta un comunicado validado si su huella no existe. Devuelve True si es nuevo."""
    with _open_connection(db_path) as conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO notices (
                id, fingerprint, source_id, institucion, categoria, titulo, descripcion,
                fecha_publicacion, fecha_evento, hora_inicio, hora_fin,
                zonas_afectadas_json, fuente_url, estado, vigencia,
                evidencia_textual, is_historical_source, first_seen_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                notice_dict["id"],
                fingerprint,
                source_id,
                notice_dict["institucion"],
                notice_dict["categoria"],
                notice_dict["titulo"],
                notice_dict["descripcion"],
                notice_dict["fecha_publicacion"],
                notice_dict.get("fecha_evento"),
                notice_dict.get("hora_inicio"),
                notice_dict.get("hora_fin"),
                json.dumps(notice_dict.get("zonas_afectadas", []), ensure_ascii=False),
                notice_dict["fuente_url"],
                notice_dict["estado"],
                vigencia,
                evidencia_textual,
                1 if is_historical_source else 0,
                first_seen_at,
            ),
        )
        return cur.rowcount == 1


def list_stored_notices(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    vigencia: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Recupera comunicados almacenados en SQLite para auditoría o recuperación tras fallos."""
    if not Path(db_path).exists():
        return []
    with _open_connection(db_path) as conn:
        conn.row_factory = sqlite3.Row
        if vigencia:
            rows = conn.execute(
                """
                SELECT * FROM notices
                WHERE vigencia = ?
                ORDER BY first_seen_at DESC
                LIMIT ?
                """,
                (vigencia, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT * FROM notices
                ORDER BY first_seen_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        results.append(
            {
                "id": row["id"],
                "institucion": row["institucion"],
                "categoria": row["categoria"],
                "titulo": row["titulo"],
                "descripcion": row["descripcion"],
                "fecha_publicacion": row["fecha_publicacion"],
                "fecha_evento": row["fecha_evento"],
                "hora_inicio": row["hora_inicio"],
                "hora_fin": row["hora_fin"],
                "zonas_afectadas": json.loads(row["zonas_afectadas_json"]),
                "fuente_url": row["fuente_url"],
                "estado": row["estado"],
                "vigencia": row["vigencia"],
                "evidencia_textual": row["evidencia_textual"],
                "source_id": row["source_id"],
                "is_historical_source": bool(row["is_historical_source"]),
                "first_seen_at": row["first_seen_at"],
            }
        )
    return results


def enqueue_outbox_avisos(
    avisos_dicts: list[dict[str, Any]],
    *,
    timestamp: str,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    """Guarda avisos V1 pendientes de envío al backend de forma idempotente (sin pérdida)."""
    if not avisos_dicts:
        return 0
    init_db(db_path)
    inserted = 0
    with _open_connection(db_path) as conn:
        for item in avisos_dicts:
            notice_id = str(item["id"])
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO backend_outbox (
                    notice_id, payload_json, status, attempts, last_error, created_at, updated_at, sent_at
                )
                VALUES (?, ?, 'pending', 0, NULL, ?, ?, NULL)
                """,
                (notice_id, json.dumps(item, ensure_ascii=False), timestamp, timestamp),
            )
            if cur.rowcount == 1:
                inserted += 1
    return inserted


def get_pending_outbox_avisos(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """Devuelve avisos V1 pendientes o fallidos temporalmente listos para reintento."""
    if not Path(db_path).exists():
        return []
    init_db(db_path)
    with _open_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT payload_json FROM backend_outbox
            WHERE status IN ('pending', 'failed')
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [json.loads(row[0]) for row in rows]


def mark_outbox_sent(
    notice_ids: list[str],
    *,
    timestamp: str,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    """Marca avisos como enviados correctamente al backend."""
    if not notice_ids:
        return 0
    with _open_connection(db_path) as conn:
        placeholders = ",".join("?" for _ in notice_ids)
        cur = conn.execute(
            f"""
            UPDATE backend_outbox
            SET status = 'sent', attempts = attempts + 1, last_error = NULL,
                updated_at = ?, sent_at = ?
            WHERE notice_id IN ({placeholders})
            """,
            [timestamp, timestamp, *notice_ids],
        )
        return cur.rowcount


def mark_outbox_failed(
    notice_ids: list[str],
    *,
    error_message: str,
    timestamp: str,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    """Registra un intento fallido manteniendo los avisos en cola para entrega posterior."""
    if not notice_ids:
        return 0
    with _open_connection(db_path) as conn:
        placeholders = ",".join("?" for _ in notice_ids)
        cur = conn.execute(
            f"""
            UPDATE backend_outbox
            SET status = 'failed', attempts = attempts + 1, last_error = ?, updated_at = ?
            WHERE notice_id IN ({placeholders})
            """,
            [error_message[:500], timestamp, *notice_ids],
        )
        return cur.rowcount


def update_notice_vigencia(
    notice_id: str,
    vigencia: str,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    """Actualiza el campo vigencia de un aviso existente sin perder ni borrar registros."""
    if not Path(db_path).exists():
        return 0
    with _open_connection(db_path) as conn:
        cur = conn.execute(
            "UPDATE notices SET vigencia = ? WHERE id = ?",
            (vigencia, notice_id),
        )
        return cur.rowcount


def migrate_pending_outbox_payloads(
    migrator: Any,
    *,
    timestamp: str,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> int:
    """Actualiza payloads pendientes/fallidos en backend_outbox al contrato vigente sin borrar filas."""
    if not Path(db_path).exists():
        return 0
    init_db(db_path)
    updated = 0
    with _open_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT notice_id, payload_json FROM backend_outbox WHERE status IN ('pending', 'failed')"
        ).fetchall()
        for notice_id, payload_json in rows:
            current = json.loads(payload_json)
            migrated = migrator(notice_id, current)
            if migrated is not None and migrated != current:
                conn.execute(
                    "UPDATE backend_outbox SET payload_json = ?, updated_at = ? WHERE notice_id = ?",
                    (json.dumps(migrated, ensure_ascii=False), timestamp, notice_id),
                )
                updated += 1
    return updated


def find_potential_semantic_duplicates(
    db_path: str | Path = DEFAULT_DB_PATH,
    *,
    similarity_threshold: float = 0.75,
) -> list[dict[str, Any]]:
    """Detecta posibles duplicados semánticos (solo auditoría; nunca fusiona automáticamente)."""
    notices = list_stored_notices(db_path, limit=500)

    def _tokens(text: str) -> set[str]:
        return {
            t
            for t in re.findall(r"[a-z0-9áéíóúñ]{3,}", (text or "").lower())
            if t not in {"del", "las", "los", "por", "para", "con", "una", "este", "esta", "tarija"}
        }

    flagged: list[dict[str, Any]] = []
    for i in range(len(notices)):
        for j in range(i + 1, len(notices)):
            a, b = notices[i], notices[j]
            if a["institucion"].lower() != b["institucion"].lower():
                continue
            # Solo comparar si comparten fecha de evento o fecha de publicación
            same_event = a.get("fecha_evento") and a.get("fecha_evento") == b.get("fecha_evento")
            same_pub = (
                a.get("fecha_publicacion") not in (None, "", "desconocida")
                and a.get("fecha_publicacion") == b.get("fecha_publicacion")
            )
            if not (same_event or same_pub):
                continue
            ta = _tokens(f"{a['titulo']} {a['descripcion']}")
            tb = _tokens(f"{b['titulo']} {b['descripcion']}")
            if not ta or not tb:
                continue
            jaccard = len(ta & tb) / len(ta | tb)
            if jaccard >= similarity_threshold:
                flagged.append(
                    {
                        "id_a": a["id"],
                        "id_b": b["id"],
                        "institucion": a["institucion"],
                        "similarity": round(jaccard, 3),
                        "titulo_a": a["titulo"],
                        "titulo_b": b["titulo"],
                    }
                )
    return flagged
