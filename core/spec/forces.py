# core/spec/forces.py
"""Force models and propagators (a propagator is not tied to a spacecraft)."""
from typing import Annotated, Literal, Optional

from pydantic import BeforeValidator, Field, model_validator

from .common import BODIES, BaseSpec, Name, normalize_body

# Coefficient files shipped with GMAT (data/gravity/<body>/): model -> (file, max degree).
GRAVITY_FILES = {
    "Earth": {
        "JGM2": ("JGM2.cof", 70),
        "JGM3": ("JGM3.cof", 70),
        "EGM96": ("EGM96.cof", 360),
    },
    "Luna": {
        "LP165P": ("LP165P.cof", 165),
        "GRGM900C": ("grgm900c.cof", 360),   # GRAIL, truncated to 360x360 by GMAT
    },
}
DEFAULT_GRAVITY_FILE = {"Earth": "JGM3", "Luna": "LP165P"}
# Bodies whose field model must be named (the default is only used for a point mass).
EXPLICIT_MODEL_BODIES = ("Luna",)

ThirdBody = Annotated[Literal[BODIES], BeforeValidator(normalize_body)]

INTEGRATORS = ("PrinceDormand78", "RungeKutta89", "RungeKutta68", "RungeKutta56",
               "PrinceDormand45", "PrinceDormand853", "AdamsBashforthMoulton")


class Gravity(BaseSpec):
    """Gravity of the mission's central body: degree 0 is the point mass."""
    degree: int = Field(0, ge=0)
    order: Optional[int] = Field(None, ge=0, description="Defaults to the degree.")
    file: Optional[Literal["JGM2", "JGM3", "EGM96", "LP165P", "GRGM900C"]] = Field(
        None, description="Potential model. Earth: JGM2, JGM3 (default) or EGM96; "
                          "Luna: GRGM900C or LP165P, required for degree >= 2.")

    @model_validator(mode="after")
    def _order(self):
        if self.order is not None and self.order > self.degree:
            raise ValueError(f"order={self.order} cannot exceed degree={self.degree}.")
        return self

    @property
    def effective_order(self) -> int:
        return self.degree if self.order is None else self.order

    def model_for(self, central_body: str) -> str:
        """The model name, the central body's default when none is given."""
        return self.file or DEFAULT_GRAVITY_FILE[central_body]

    def check_for(self, central_body: str) -> None:
        """ValueError when the model does not exist for the body or the degree is too high."""
        models = GRAVITY_FILES[central_body]
        if central_body in EXPLICIT_MODEL_BODIES and self.file is None and self.degree >= 2:
            # The two lunar fields differ enough to change a lifetime by weeks:
            # never pick one silently.
            raise ValueError(
                f"gravity_file is required around {central_body} for a field (degree >= 2): "
                + " or ".join(f"'{m}' (up to degree {models[m][1]})"
                              for m in sorted(models, key=lambda m: -models[m][1])) + ".")
        name = self.model_for(central_body)
        if name not in models:
            raise ValueError(f"The {name} model is not a {central_body} model "
                             f"({central_body}: {', '.join(models)}).")
        if self.degree > models[name][1]:
            raise ValueError(f"degree={self.degree} exceeds the maximum ({models[name][1]}) "
                             f"of the {name} model.")

    def potential_file(self, central_body: str) -> str:
        return GRAVITY_FILES[central_body][self.model_for(central_body)][0]


class Drag(BaseSpec):
    """Atmospheric drag, constant solar and geomagnetic flux."""
    model: Literal["MSISE90", "JacchiaRoberts", "Exponential"] = "MSISE90"
    f107: float = Field(150.0, gt=0, description="Daily F10.7 solar flux (sfu).")
    f107a: float = Field(150.0, gt=0, description="81-day average F10.7 (sfu).")
    kp: float = Field(3.0, ge=0, le=9, description="Geomagnetic index Kp.")


class ForceModel(BaseSpec):
    name: Name
    gravity: Gravity = Field(default_factory=Gravity)
    third_bodies: list[ThirdBody] = Field([], description="Point-mass third bodies (DE405).")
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
    integrator: Literal[INTEGRATORS] = "PrinceDormand78"
    initial_step_s: float = Field(60.0, gt=0)
    accuracy: float = Field(1e-12, gt=0)
    min_step_s: float = Field(0.0, ge=0)
    max_step_s: float = Field(2700.0, gt=0)

    @model_validator(mode="after")
    def _steps(self):
        if self.min_step_s > self.max_step_s:
            raise ValueError(f"Propagator '{self.name}': min_step_s > max_step_s.")
        return self
