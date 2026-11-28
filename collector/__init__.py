"""Módulo recolector de comunicados oficiales y avisos ciudadanos de Tarija (AVISOVIVO)."""

from __future__ import annotations

from typing import Any

__all__ = [
    "AvisoV1",
    "BackendClient",
    "adapt_comunicado_to_v1",
    "collect_notices",
    "collect_notices_detailed",
    "get_demo_avisos_v1",
    "get_demo_notices",
]


def __getattr__(name: str) -> Any:
    if name in ("collect_notices", "collect_notices_detailed", "get_demo_notices", "get_demo_avisos_v1"):
        from collector import collector as _collector

        return getattr(_collector, name)
    if name in ("AvisoV1", "adapt_comunicado_to_v1"):
        from collector import adapter as _adapter

        return getattr(_adapter, name)
    if name == "BackendClient":
        from collector import backend_client as _backend_client

        return getattr(_backend_client, name)
    raise AttributeError(f"module 'collector' has no attribute {name!r}")
