# core/results/parsers.py
"""
Readers of the files a compiled script writes. The column order always comes
from the manifest (core/compiler), never from guessing at the file.
"""
import os

from core.spec.quantities import parse_quantity
from .models import (
    Ephemeris, FinalState, GoalResult, MissionResults, OemSegment, ReportSeries, TargetResult,
)


def _is_text(column: str) -> bool:
    """Gregorian epochs stay strings; internal columns (vary:, achieve:) are numbers."""
    try:
        return parse_quantity(column).quantity.text
    except ValueError:
        return False


class ResultFileError(ValueError):
    """A result file is missing or does not match its manifest entry."""


def _values(line: str) -> list:
    return [v.strip() for v in line.split(",")]


def _rows(text: str, columns: list, source: str, header: bool) -> list:
    """Lines of a comma-separated GMAT report as dicts of typed values."""
    lines = [(i, l) for i, l in enumerate(text.splitlines(), 1) if l.strip()]
    if header:
        if not lines:
            raise ResultFileError(f"{source}: empty, the header is missing.")
        n = len(_values(lines[0][1]))
        if n != len(columns):
            raise ResultFileError(f"{source}: the header has {n} columns, "
                                  f"the manifest {len(columns)}.")
        lines = lines[1:]
    rows = []
    for i, line in lines:
        values = _values(line)
        if len(values) != len(columns):
            raise ResultFileError(f"{source} line {i}: {len(values)} values, "
                                  f"expected {len(columns)} ({', '.join(columns)}).")
        try:
            rows.append({c: v if _is_text(c) else float(v) for c, v in zip(columns, values)})
        except ValueError as exc:
            raise ResultFileError(f"{source} line {i}: {exc}") from None
    return rows


def parse_report(text: str, columns: list, source: str = "report", header: bool = True) -> dict:
    """ReportFile, with its header line unless header=False -> {column: [values]}."""
    rows = _rows(text, columns, source, header=header)
    return {c: [r[c] for r in rows] for c in columns}


def parse_oem(text: str, source: str = "OEM") -> tuple:
    """CCSDS OEM (KVN) -> (header, [OemSegment]); covariance blocks are skipped."""
    header, segments = {}, []
    block = None   # None (header), "meta", "data" or "covariance"
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("COMMENT"):
            continue
        if line == "META_START":
            segments.append({"metadata": {}, "epochs": [], "states": []})
            block = "meta"
        elif line == "META_STOP":
            block = "data"
        elif line == "COVARIANCE_START":
            block = "covariance"
        elif line == "COVARIANCE_STOP":
            block = "data"
        elif block in (None, "meta"):
            key, sep, value = line.partition("=")
            if not sep:
                raise ResultFileError(f"{source} line {i}: expected KEY = VALUE.")
            (header if block is None else segments[-1]["metadata"])[key.strip()] = value.strip()
        elif block == "data":
            parts = line.split()
            if len(parts) not in (7, 10):   # epoch, state, optional accelerations
                raise ResultFileError(f"{source} line {i}: {len(parts)} values in a state line.")
            segments[-1]["epochs"].append(parts[0])
            segments[-1]["states"].append([float(v) for v in parts[1:7]])
    if not segments:
        raise ResultFileError(f"{source}: no META_START, not an OEM.")
    return header, [OemSegment(**s) for s in segments]


def parse_final(text: str, rows: list, source: str = "final") -> dict:
    """GMCP_final.txt -> {spacecraft: FinalState}, one line per manifest row."""
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) != len(rows):
        raise ResultFileError(f"{source}: {len(lines)} lines, expected one per spacecraft "
                              f"({len(rows)}).")
    final = {}
    for meta, line in zip(rows, lines):
        (v,) = _rows(line, meta["columns"], source, header=False)
        final[meta["spacecraft"]] = FinalState(
            spacecraft=meta["spacecraft"], epoch_utc=v["epoch_utc"],
            position_km=[v["x_km"], v["y_km"], v["z_km"]],
            velocity_km_s=[v["vx_km_s"], v["vy_km_s"], v["vz_km_s"]],
            fuel_kg={c.split("@", 1)[1]: v[c] for c in meta["columns"] if c.startswith("fuel_kg@")},
            **{k: v[k] for k in ("sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg",
                                 "total_mass_kg")},
        )
    return final


def parse_targets(text: str, rows: list, source: str = "targets") -> list:
    """GMCP_targets.txt -> [TargetResult], one line per Target, in sequence order."""
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) != len(rows):
        raise ResultFileError(f"{source}: {len(lines)} lines, expected one per target "
                              f"({len(rows)}).")
    targets = []
    for meta, line in zip(rows, lines):
        (v,) = _rows(line, meta["columns"], source, header=False)
        goals = []
        for i, goal in enumerate(meta["achieve"]):
            reached = v[f"achieve:{i}"]
            goals.append(GoalResult(**goal, reached=reached,
                                    converged=abs(reached - goal["value"]) <= goal["tolerance"]))
        targets.append(TargetResult(
            name=meta["target"],
            controls={c[len("vary:"):]: v[c] for c in meta["columns"] if c.startswith("vary:")},
            goals=goals, converged=all(g.converged for g in goals)))
    return targets


def _read(job_dir: str, name: str) -> str:
    path = os.path.join(job_dir, name)
    if not os.path.exists(path):
        raise ResultFileError(f"GMAT did not write {name}.")
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def load_results(job_dir, manifest: dict, warnings=()) -> MissionResults:
    """Every file of the manifest, read from a finished job folder."""
    job_dir = str(job_dir)
    final, targets, reports, ephemerides = {}, [], {}, {}
    for entry in manifest["files"]:
        text = _read(job_dir, entry["file"])
        kind = entry["kind"]
        if kind == "report":
            reports[entry["name"]] = ReportSeries(
                name=entry["name"], spacecraft=entry["spacecraft"], file=entry["file"],
                columns=parse_report(text, entry["columns"], entry["file"],
                                     header=entry.get("header", True)))
        elif kind == "ephemeris":
            header, segments = parse_oem(text, entry["file"])
            ephemerides[entry["name"]] = Ephemeris(
                name=entry["name"], spacecraft=entry["spacecraft"], file=entry["file"],
                header=header, segments=segments)
        elif kind == "final":
            final = parse_final(text, entry["rows"], entry["file"])
        elif kind == "targets":
            targets = parse_targets(text, entry["rows"], entry["file"])
        else:
            raise ResultFileError(f"Unknown manifest entry kind {kind!r}.")
    warnings = list(warnings)
    for t in targets:
        for g in t.goals:
            if not g.converged:
                warnings.append(f"Target '{t.name}' did not converge: {g.quantity} of "
                                f"{g.spacecraft} is {g.reached!r}, goal {g.value!r} "
                                f"(tolerance {g.tolerance!r}).")
    return MissionResults(spec_hash=manifest["spec_hash"], final=final, targets=targets,
                          reports=reports, ephemerides=ephemerides, warnings=warnings)
