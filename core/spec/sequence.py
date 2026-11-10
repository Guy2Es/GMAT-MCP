# core/spec/sequence.py
"""Mission sequence: the commands GMAT runs, in order."""
import math
from typing import Annotated, Literal, Optional, Union

from pydantic import BeforeValidator, Field, model_validator

from .common import BODIES, BaseSpec, Epoch, Name, Vec3, normalize_body
from .quantities import StopQuantity, TargetQuantity, parse_quantity


# --- Stopping conditions --------------------------------------------------------

class StopDuration(BaseSpec):
    type: Literal["duration"]
    seconds: float = Field(gt=0)


class StopElapsedDays(BaseSpec):
    type: Literal["elapsed_days"]
    days: float = Field(gt=0)


class StopApsis(BaseSpec):
    """Stops at the next apoapsis or periapsis."""
    type: Literal["apsis"]
    apsis: Literal["apoapsis", "periapsis"]
    body: Optional[Annotated[Literal[BODIES], BeforeValidator(normalize_body)]] = Field(
        None, description="Apsis of the orbit around this body; defaults to the "
                          "mission's central body.")
    spacecraft: Optional[Name] = Field(
        None, description="Whose apsis; defaults to the first propagated spacecraft.")


class StopAltitude(BaseSpec):
    """Stops when the altitude above the central body's ellipsoid crosses a value."""
    type: Literal["altitude"]
    altitude_km: float
    spacecraft: Optional[Name] = Field(
        None, description="Whose altitude; defaults to the first propagated spacecraft.")


class StopParameter(BaseSpec):
    """Stops when a quantity crosses a value (latitude_deg = 0: next equator crossing)."""
    type: Literal["parameter"]
    quantity: StopQuantity
    value: float
    spacecraft: Optional[Name] = Field(
        None, description="Whose quantity; defaults to the first propagated spacecraft.")


class StopEpoch(BaseSpec):
    """Stops at a UTC epoch (propagate backward to reach an earlier one)."""
    type: Literal["epoch"]
    epoch: Epoch


StopCondition = Annotated[
    Union[StopDuration, StopElapsedDays, StopApsis, StopAltitude, StopParameter, StopEpoch],
    Field(discriminator="type")]

# Stops that may never happen: the compiler adds the max_days guard.
EVENT_STOPS = ("apsis", "altitude", "parameter", "epoch")


# --- Commands -------------------------------------------------------------------

class Propagate(BaseSpec):
    type: Literal["propagate"]
    propagator: Name
    spacecraft: list[Name] = Field(min_length=1)
    stop: Union[StopCondition, list[StopCondition]] = Field(
        description="One stopping condition, or a list: GMAT stops on the first one met.")
    direction: Literal["forward", "backward"] = "forward"
    max_days: float = Field(
        60.0, gt=0, description="Safety bound for event stops (apsis, altitude, parameter, "
                                "epoch) that may never happen; ignored for duration stops.")

    @property
    def stops(self) -> list:
        return self.stop if isinstance(self.stop, list) else [self.stop]

    @model_validator(mode="after")
    def _stop_target(self):
        if not self.stops:
            raise ValueError("stop: give at least one stopping condition.")
        for stop in self.stops:
            who = getattr(stop, "spacecraft", None)
            if who is not None and who not in self.spacecraft:
                raise ValueError(f"stop.spacecraft '{who}' is not propagated by this command "
                                 f"({self.spacecraft}).")
        if len(set(self.spacecraft)) != len(self.spacecraft):
            raise ValueError(f"Duplicate spacecraft in {self.spacecraft}.")
        return self


class ImpulsiveBurn(BaseSpec):
    type: Literal["impulsive_burn"]
    name: Optional[Name] = Field(None, description="Defaults to Burn<n>; required "
                                                   "when a target varies this burn.")
    spacecraft: Name
    frame: Literal["VNB", "LVLH", "MJ2000Eq", "Inertial"] = Field(
        "VNB", description="VNB, LVLH and MJ2000Eq axes are local frames centered on the "
                           "mission's central body; Inertial is its MJ2000Eq "
                           "(EarthMJ2000Eq, LunaMJ2000Eq).")
    delta_v_km_s: Vec3


FINITE_BURN_DIRECTIONS = {
    "prograde": (1.0, 0.0, 0.0),
    "retrograde": (-1.0, 0.0, 0.0),
    "normal": (0.0, 1.0, 0.0),
    "antinormal": (0.0, -1.0, 0.0),
}


class FiniteBurn(BaseSpec):
    """
    Continuous thrust for duration_s, propagated with the given propagator.
    The burn stops early when the tank runs dry (see checks.fuel_plan).
    """
    type: Literal["finite_burn"]
    name: Optional[Name] = Field(None, description="Defaults to FiniteBurn<n>.")
    spacecraft: Name
    thruster: Name
    propagator: Name
    duration_s: float = Field(gt=0)
    direction: Union[Literal["prograde", "retrograde", "normal", "antinormal"], Vec3] = Field(
        "prograde", description="A named VNB direction, or a VNB vector.")

    @model_validator(mode="after")
    def _direction(self):
        if not isinstance(self.direction, str) and math.hypot(*self.direction) == 0:
            raise ValueError("direction vector cannot be zero.")
        return self

    @property
    def direction_vnb(self) -> tuple:
        if isinstance(self.direction, str):
            return FINITE_BURN_DIRECTIONS[self.direction]
        norm = math.hypot(*self.direction)
        return tuple(c / norm for c in self.direction)


# --- Targeting ------------------------------------------------------------------

class Vary(BaseSpec):
    """One delta-v component of a burn of the target body, as a control."""
    burn: Name = Field(description="Name of an impulsive burn in this target's body.")
    component: Literal[1, 2, 3] = Field(1, description="Element1/2/3 of the burn frame "
                                                       "(VNB: velocity/normal/binormal).")
    initial_km_s: float = 0.1
    perturbation_km_s: float = Field(1e-5, gt=0)
    max_step_km_s: float = Field(0.5, gt=0)
    lower_km_s: Optional[float] = None
    upper_km_s: Optional[float] = None

    @model_validator(mode="after")
    def _bounds(self):
        lo = -math.inf if self.lower_km_s is None else self.lower_km_s
        hi = math.inf if self.upper_km_s is None else self.upper_km_s
        if not lo < hi:
            raise ValueError("lower_km_s must be below upper_km_s.")
        if not lo <= self.initial_km_s <= hi:
            raise ValueError(f"initial_km_s={self.initial_km_s} is outside "
                             f"[{self.lower_km_s}, {self.upper_km_s}].")
        return self


class Achieve(BaseSpec):
    spacecraft: Name
    quantity: TargetQuantity
    value: float
    tolerance: Optional[float] = Field(None, gt=0, description="Defaults per unit of the "
                                                               "quantity (km: 1e-3, deg: 1e-5...).")

    @property
    def effective_tolerance(self) -> float:
        if self.tolerance is not None:
            return self.tolerance
        return parse_quantity(self.quantity).quantity.tolerance


BodyCommand = Annotated[Union[Propagate, ImpulsiveBurn], Field(discriminator="type")]


class Target(BaseSpec):
    """
    Differential corrector: varies burn components until every Achieve goal
    is met at the end of the body, then keeps the converged burns.
    """
    type: Literal["target"]
    name: Optional[Name] = Field(None, description="Solver name; defaults to DC<n>.")
    max_iterations: int = Field(60, ge=1, le=1000)
    body: list[BodyCommand] = Field(min_length=1)
    vary: list[Vary] = Field(min_length=1)
    achieve: list[Achieve] = Field(min_length=1)

    @model_validator(mode="after")
    def _vary_in_body(self):
        burns = [c.name for c in self.body if c.type == "impulsive_burn" and c.name]
        for i, v in enumerate(self.vary):
            if v.burn not in burns:
                raise ValueError(f"vary[{i}].burn '{v.burn}' is not a named impulsive burn "
                                 f"of this target's body (named burns: {burns}).")
        keys = [(v.burn, v.component) for v in self.vary]
        if len(set(keys)) != len(keys):
            raise ValueError("The same burn component is varied twice.")
        return self


Command = Annotated[Union[Propagate, ImpulsiveBurn, FiniteBurn, Target],
                    Field(discriminator="type")]
