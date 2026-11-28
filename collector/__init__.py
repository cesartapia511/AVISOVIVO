"""Módulo recolector de comunicados oficiales de Tarija (Firecrawl + Gemini)."""

from __future__ import annotations

from typing import Any

__all__ = ["collect_notices", "collect_notices_detailed"]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from collector import collector as _collector

        return getattr(_collector, name)
    raise AttributeError(f"module 'collector' has no attribute {name!r}")
