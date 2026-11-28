"""Contrato común de comunicados oficiales para AVISOVIVO."""

from typing import Literal, Optional

from pydantic import BaseModel, Field

EstadoComunicado = Literal["pendiente", "aprobado", "rechazado", "publicado"]


class Comunicado(BaseModel):
    """Estructura estándar compartida entre collector, design y telegram_bot."""

    id: str = Field(..., description="Identificador único del comunicado.")
    institucion: str = Field(..., description="Institución oficial emisora (ej. COSAALT, SETAR, GAMT).")
    categoria: str = Field(..., description="Categoría del aviso (ej. agua, energia, trafico, salud).")
    titulo: str = Field(..., description="Título breve y claro del comunicado.")
    descripcion: str = Field(..., description="Detalle completo del comunicado oficial.")
    fecha_publicacion: str = Field(..., description="Fecha/hora de publicación en formato ISO 8601.")
    fecha_evento: Optional[str] = Field(
        default=None,
        description="Fecha del evento o afectación (YYYY-MM-DD).",
    )
    hora_inicio: Optional[str] = Field(
        default=None,
        description="Hora de inicio del evento (HH:MM).",
    )
    hora_fin: Optional[str] = Field(
        default=None,
        description="Hora estimada de finalización (HH:MM).",
    )
    zonas_afectadas: list[str] = Field(
        default_factory=list,
        description="Lista de barrios, distritos o zonas afectadas en Tarija.",
    )
    fuente_url: str = Field(..., description="URL oficial de origen del comunicado.")
    estado: EstadoComunicado = Field(
        default="pendiente",
        description="Estado en el flujo editorial (pendiente, aprobado, rechazado, publicado).",
    )


Notice = Comunicado
