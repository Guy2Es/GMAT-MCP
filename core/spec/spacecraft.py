# core/spec/spacecraft.py
"""Spacecraft: initial state, physical properties, tanks and thrusters."""
import math
from typing import Annotated, Literal, Optional, Union

from pydantic import Field, model_validator

from core.astro import GMAT_THRUSTER_G0_M_S2, tle_state_teme
from .common import BaseSpec, Epoch, Name, Vec3


class KeplerianState(BaseSpec):
    """Osculating Keplerian elements around the mission's central body, in its MJ2000Eq."""
    type: Literal["keplerian"]
    sma_km: float = Field(description="Semi-major axis (km); negative for a hyperbola.")
    ecc: float = Field(ge=0, description="Eccentricity (1 = parabola, not supported).")
    inc_deg: float = Field(ge=0, le=180, description="Inclination (deg).")
    raan_deg: float = Field(0.0, description="Right ascension of the ascending node (deg).")
    aop_deg: float = Field(0.0, description="Argument of periapsis (deg).")
    ta_deg: float = Field(0.0, description="True anomaly (deg).")

    @model_validator(mode="after")
    def _conic(self):
        if abs(self.ecc - 1.0) < 1e-9:
            raise ValueError("ecc = 1 (parabola) is not supported: use a Cartesian state.")
        if self.ecc < 1 and self.sma_km <= 0:
            raise ValueError(f"An elliptical orbit (ecc={self.ecc}) needs sma_km > 0.")
        if self.ecc > 1 and self.sma_km >= 0:
            raise ValueError(f"A hyperbolic orbit (ecc={self.ecc}) needs sma_km < 0.")
        return self


class CartesianState(BaseSpec):
    """Position and velocity, centered on the mission's central body."""
    type: Literal["cartesian"]
    position_km: Vec3
    velocity_km_s: Vec3
    frame: Optional[Literal["EarthMJ2000Eq", "LunaMJ2000Eq", "TEME"]] = Field(
        None, description="Defaults to the MJ2000Eq of the mission's central body; "
                          "TEME is Earth only.")

    @model_validator(mode="after")
    def _not_at_center(self):
        if math.hypot(*self.position_km) == 0:
            raise ValueError("position_km cannot be the center of the central body.")
        return self


class TleState(BaseSpec):
    """
    Two-line element set. Kept as given (traceability); the SGP4 state at
    the TLE epoch is computed by resolve_state() and the TLE epoch is used.
    """
    type: Literal["tle"]
    line1: str
    line2: str

    @model_validator(mode="after")
    def _readable(self):
        if not (self.line1.strip().startswith("1 ") and self.line2.strip().startswith("2 ")):
            raise ValueError("A TLE needs line1 starting with '1 ' and line2 with '2 '.")
        tle_state_teme(self.line1, self.line2)  # raises on a corrupt set
        return self


State = Annotated[Union[KeplerianState, CartesianState, TleState],
                  Field(discriminator="type")]


class Tank(BaseSpec):
    name: Name
    fuel_mass_kg: float = Field(gt=0)


class Thruster(BaseSpec):
    """Chemical thruster, constant thrust and Isp, fed by one tank."""
    name: Name
    tank: Name = Field(description="Name of a tank of the same spacecraft.")
    thrust_n: float = Field(440.0, gt=0)
    isp_s: float = Field(320.0, gt=0)

    @property
    def mass_flow_kg_s(self) -> float:
        """thrust / (Isp * g0), with the g0 GMAT burns propellant with."""
        return self.thrust_n / (self.isp_s * GMAT_THRUSTER_G0_M_S2)


class Spacecraft(BaseSpec):
    name: Name
    epoch: Optional[Epoch] = Field(
        None, description="Initial epoch (UTC); defaults to the mission epoch. "
                          "Not allowed with a TLE, which carries its own epoch.")
    state: State
    dry_mass_kg: float = Field(850.0, gt=0)
    cd: float = Field(2.2, gt=0, description="Drag coefficient.")
    drag_area_m2: float = Field(15.0, ge=0)
    cr: float = Field(1.8, ge=0, le=2, description="Reflectivity coefficient (SRP).")
    srp_area_m2: float = Field(1.0, ge=0)
    tanks: list[Tank] = []
    thrusters: list[Thruster] = []

    @model_validator(mode="after")
    def _consistent(self):
        if self.epoch is not None and self.state.type == "tle":
            raise ValueError(f"Spacecraft '{self.name}': a TLE carries its own epoch, "
                             f"remove 'epoch'.")
        tanks = [t.name for t in self.tanks]
        for i, thr in enumerate(self.thrusters):
            if thr.tank not in tanks:
                raise ValueError(f"Spacecraft '{self.name}', thrusters[{i}]: unknown tank "
                                 f"'{thr.tank}' (tanks of this spacecraft: {tanks}).")
        return self

    def thruster(self, name: str) -> Optional[Thruster]:
        return next((t for t in self.thrusters if t.name == name), None)

    def resolve_state(self, mission_epoch: str, central_body: str = "Earth") -> dict:
        """
        Initial state ready for the compiler: {"epoch", "type", ...} where type
        is "keplerian" (elements) or "cartesian" (with its frame, the central
        body's MJ2000Eq when the state gives none). A TLE becomes its SGP4
        state at the TLE epoch, in TEME.
        """
        st = self.state
        if st.type == "tle":
            sgp = tle_state_teme(st.line1, st.line2)
            return {"epoch": sgp["epoch"], "type": "cartesian", "frame": "TEME",
                    "position_km": sgp["position_km"],
                    "velocity_km_s": sgp["velocity_km_s"]}
        resolved = {"epoch": self.epoch or mission_epoch, **st.model_dump()}
        if st.type == "cartesian" and st.frame is None:
            resolved["frame"] = f"{central_body}MJ2000Eq"
        return resolved
