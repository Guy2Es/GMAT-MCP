# core/results/__init__.py
"""Typed results read from a job folder, guided by the compiler's manifest. Pure Python."""
from .models import (
    Ephemeris, FinalState, GoalResult, MissionResults, OemSegment, ReportSeries, TargetResult,
)
from .parsers import (
    ResultFileError, load_results, parse_final, parse_oem, parse_report, parse_targets,
)
