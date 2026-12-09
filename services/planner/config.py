"""Cargador de configuración externa para planner-service."""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, model_validator

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "constellation.yaml"


class SatelliteConfig(BaseModel):
    """Parámetros orbitales iniciales de un satélite."""

    satellite_id: str = Field(min_length=1)
    start_theta: float = Field(ge=0.0, lt=360.0)


class DemoRequestConfig(BaseModel):
    """Solicitud de captura de ejemplo cargada desde el archivo externo."""

    request_id: str = Field(min_length=1)
    target_name: str = Field(min_length=1)
    target_theta: float = Field(ge=0.0, lt=360.0)
    priority: int = Field(ge=1)


class ConstellationConfig(BaseModel):
    """Parámetros validados de la constelación y la simulación."""

    omega: float = Field(default=1.0, gt=0.0)
    capture_tolerance: float = Field(default=2.0, ge=0.0)
    slew_distance: float = Field(default=15.0, ge=0.0)
    failure_probability: float = Field(default=0.15, ge=0.0, le=1.0)
    random_seed: int = 42
    satellites: list[SatelliteConfig] = Field(min_length=1)
    demo_requests: list[DemoRequestConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def ensure_unique_satellite_ids(self) -> "ConstellationConfig":
        ids = [sat.satellite_id for sat in self.satellites]
        if len(ids) != len(set(ids)):
            raise ValueError("Satellite IDs must be unique.")
        return self


def load_constellation_config(path: Path | str = DEFAULT_CONFIG_PATH) -> ConstellationConfig:
    """Carga y valida la configuración de la constelación desde un archivo YAML (o JSON)."""
    config_path = Path(path)
    with config_path.open("r", encoding="utf-8") as file:
        raw_data = yaml.safe_load(file)
    return ConstellationConfig.model_validate(raw_data)
