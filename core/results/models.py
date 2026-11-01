# core/results/models.py
"""Typed results of a run, JSON-serializable (API, MCP, UI)."""
from typing import Union

from pydantic import BaseModel, ConfigDict


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ReportSeries(_Model):
    """A ReportFile, column by column (spec quantity names, Gregorian epochs as text)."""
    name: str
    spacecraft: str
    file: str
    columns: dict[str, list[Union[float, str]]]


class OemSegment(_Model):
    metadata: dict[str, str]
    epochs: list[str]            # ISO UTC, as written in the file
    states: list[list[float]]    # [x, y, z, vx, vy, vz], km and km/s, central body MJ2000Eq


class Ephemeris(_Model):
    name: str
    spacecraft: str
    file: str
    header: dict[str, str]
    segments: list[OemSegment]


class FinalState(_Model):
    """State at the end of the sequence, elements as GMAT computes them."""
    spacecraft: str
    epoch_utc: str
    position_km: list[float]
    velocity_km_s: list[float]
    sma_km: float
    ecc: float
    inc_deg: float
    raan_deg: float
    aop_deg: float
    ta_deg: float
    total_mass_kg: float
    fuel_kg: dict[str, float]    # per tank


class GoalResult(_Model):
    spacecraft: str
    quantity: str
    value: float
    tolerance: float
    reached: float
    converged: bool              # |reached - value| <= tolerance


class TargetResult(_Model):
    """
    GMAT goes on after a Target that did not converge (ExitMode =
    SaveAndContinue): `converged` is the only place where that shows.
    """
    name: str
    controls: dict[str, float]   # "<burn>.<component>" -> km/s
    goals: list[GoalResult]
    converged: bool


class MissionResults(_Model):
    spec_hash: str
    final: dict[str, FinalState]
    targets: list[TargetResult]
    reports: dict[str, ReportSeries]
    ephemerides: dict[str, Ephemeris]
    warnings: list[str]
