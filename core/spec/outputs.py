# core/spec/outputs.py
"""Files a run writes into its job folder."""
from typing import Annotated, Literal, Optional, Union

from pydantic import Field, model_validator

from .common import BaseSpec, Name, RelFile
from .quantities import ReportQuantity


class Report(BaseSpec):
    """Text table: one row per integrator step, or a single row at the end."""
    type: Literal["report"]
    name: Name
    spacecraft: Name
    fields: list[ReportQuantity] = Field(
        ["epoch_utc", "sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg"],
        min_length=1, description="Quantities, one column each (see core/spec/quantities.py).")
    at: Literal["steps", "end"] = Field(
        "steps", description="steps: a row per integrator step while the spacecraft "
                             "propagates; end: one row at the end of the sequence.")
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
    """CCSDS OEM ephemeris, in the MJ2000Eq of the central body (EarthMJ2000Eq, LunaMJ2000Eq)."""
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
