# core/spec/forces.py
"""Force models and propagators (a propagator is not tied to a spacecraft)."""
from typing import Annotated, Literal, Optional

from pydantic import BeforeValidator, Field, model_validator

from .common import BaseSpec, Name

# Coefficient files shipped with GMAT (data/gravity/earth/) and their max degree.
GRAVITY_FILES = {
    "JGM2": ("JGM2.cof", 70),
    "JGM3": ("JGM3.cof", 70),
    "EGM96": ("EGM96.cof", 360),
}

# Usual spellings (LLMs write "Moon" or "SUN") mapped to GMAT body names.
THIRD_BODY_ALIASES = {
    "MOON": "Luna", "LUNA": "Luna",
    "SUN": "Sun", "SOL": "Sun",
    "JUPITER": "Jupiter", "MARS": "Mars", "VENUS": "Venus",
}


def _normalize_body(body):
    if isinstance(body, str):
        return THIRD_BODY_ALIASES.get(body.strip().upper(), body)
    return body


ThirdBody = Annotated[Literal["Luna", "Sun", "Jupiter", "Mars", "Venus"],
                      BeforeValidator(_normalize_body)]


class Gravity(BaseSpec):
    """Earth gravity: degree 0 is the point mass."""
    degree: int = Field(0, ge=0)
    order: Optional[int] = Field(None, ge=0, description="Defaults to the degree.")
    file: Literal["JGM2", "JGM3", "EGM96"] = "JGM3"

    @model_validator(mode="after")
    def _within_file(self):
        max_degree = GRAVITY_FILES[self.file][1]
        if self.degree > max_degree:
            raise ValueError(f"degree={self.degree} exceeds the maximum ({max_degree}) "
                             f"of the {self.file} model.")
        if self.order is not None and self.order > self.degree:
            raise ValueError(f"order={self.order} cannot exceed degree={self.degree}.")
        return self

    @property
    def effective_order(self) -> int:
        return self.degree if self.order is None else self.order


class Drag(BaseSpec):
    """Atmospheric drag, constant solar and geomagnetic flux."""
    model: Literal["MSISE90", "JacchiaRoberts", "Exponential"] = "MSISE90"
    f107: float = Field(150.0, gt=0, description="Daily F10.7 solar flux (sfu).")
    f107a: float = Field(150.0, gt=0, description="81-day average F10.7 (sfu).")
    kp: float = Field(3.0, ge=0, le=9, description="Geomagnetic index Kp.")


class ForceModel(BaseSpec):
    name: Name
    gravity: Gravity = Field(default_factory=Gravity)
    third_bodies: list[ThirdBody] = Field([], description="Point-mass third bodies (DE421).")
    drag: Optional[Drag] = None
    srp: bool = Field(False, description="Solar radiation pressure (spherical model).")

    @model_validator(mode="after")
    def _unique_bodies(self):
        if len(set(self.third_bodies)) != len(self.third_bodies):
            raise ValueError(f"Force model '{self.name}': duplicate third bodies "
                             f"{self.third_bodies}.")
        return self


class Propagator(BaseSpec):
    name: Name
    force_model: Name = Field(description="Name of a force model of this mission.")
    integrator: Literal["PrinceDormand78", "RungeKutta89"] = "PrinceDormand78"
    initial_step_s: float = Field(60.0, gt=0)
    accuracy: float = Field(1e-12, gt=0)
    min_step_s: float = Field(0.0, ge=0)
    max_step_s: float = Field(2700.0, gt=0)

    @model_validator(mode="after")
    def _steps(self):
        if self.min_step_s > self.max_step_s:
            raise ValueError(f"Propagator '{self.name}': min_step_s > max_step_s.")
        return self
