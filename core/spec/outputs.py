# core/spec/outputs.py
"""Files a run writes into its job folder."""
from typing import Annotated, Literal, Optional, Union

from pydantic import Field, model_validator

from .common import BaseSpec, Name, RelFile

ReportField = Literal[
    "epoch_utc", "elapsed_s",
    "x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s",
    "sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg",
    "altitude_km", "total_mass_kg",
]


class Report(BaseSpec):
    """Text table, one row per integrator step."""
    type: Literal["report"]
    name: Name
    spacecraft: Name
    fields: list[ReportField] = Field(
        ["epoch_utc", "sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg"],
        min_length=1)
    file: Optional[RelFile] = Field(None, description="Defaults to <name>.txt.")

    @model_validator(mode="after")
    def _unique_fields(self):
        if len(set(self.fields)) != len(self.fields):
            raise ValueError(f"Report '{self.name}': duplicate fields.")
        return self

    @property
    def filename(self) -> str:
        return self.file or f"{self.name}.txt"


class Ephemeris(BaseSpec):
    """CCSDS OEM ephemeris, EarthMJ2000Eq."""
    type: Literal["ephemeris"]
    name: Name
    spacecraft: Name
    format: Literal["CCSDS-OEM"] = "CCSDS-OEM"
    step_s: Optional[float] = Field(None, gt=0, description="Fixed output step; "
                                                           "defaults to integrator steps.")
    file: Optional[RelFile] = Field(None, description="Defaults to <name>.oem.")

    @property
    def filename(self) -> str:
        return self.file or f"{self.name}.oem"


Output = Annotated[Union[Report, Ephemeris], Field(discriminator="type")]
