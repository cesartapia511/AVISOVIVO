"""Almacenamiento SQLite local para deduplicación y control de cambios."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = REPO_ROOT / "output" / "collector_state.db"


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


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> Path:
    """Crea la base SQLite local y sus tablas si no existen."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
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
        conn.commit()
    return path


def get_source_hash(source_id: str, db_path: str | Path = DEFAULT_DB_PATH) -> str | None:
    """Devuelve el último content_hash almacenado para una fuente."""
    with sqlite3.connect(db_path) as conn:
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
    """Registra o actualiza el hash de contenido de una fuente."""
    with sqlite3.connect(db_path) as conn:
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
        conn.commit()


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
    with sqlite3.connect(db_path) as conn:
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
        conn.commit()
        return cur.rowcount == 1
