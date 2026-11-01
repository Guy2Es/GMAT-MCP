# gmat_session.py
"""
The MCP session: a Mission Spec built tool call by tool call.

Nothing here talks to GMAT. Every tool that returns a state compiles the
whole mission and runs it in an isolated worker (core.runner); results are
cached by spec hash, so reading a state twice runs GMAT once. A command is
kept only if its run succeeds: a failed run leaves the session as it was.
"""
import copy
import math
import os
import tempfile
from collections import OrderedDict

from core.astro import (
    EARTH_RADIUS_KM, EARTH_ROTATION_RAD_S, cartesian_to_keplerian, epoch_to_jd, gmst_rad,
    parse_tle, subpoint, time_to_event, tle_state_teme, wrap360,
)
from core.compiler import compile_mission
from core.runner import run_mission
from core.spec import dump_mission, fuel_plan, load_mission, spec_hash

# Project base folder (where gmat_session.py itself lives), used to resolve
# relative export paths reliably, independently of the working directory
# (cwd) of the process that launches the MCP server (Claude Desktop does not
# guarantee a specific cwd).
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_MISSION_NAME = "MCP session"
# Per propagated spacecraft, the run adds this report (not the exported spec):
# the raw material of get_history, the ground track and the plots.
HISTORY_PREFIX = "History_"
HISTORY_FIELDS = ["epoch_utc", "x_km", "y_km", "z_km", "vx_km_s", "vy_km_s", "vz_km_s"]
# get_parameters adds a one-row report, written at the end of the sequence.
QUERY_PREFIX = "Query_"
CACHE_SIZE = 32
LOG_LINES = 15

_TARGET_CONTROL_AXIS = {"prograde": 1, "normal": 2, "binormal": 3}
_FINITE_BURN_DIRECTIONS = ("prograde", "retrograde", "normal", "antinormal")
_IMPULSIVE_FRAMES = ("VNB", "LVLH", "MJ2000Eq", "Inertial")


def _elements(final) -> dict:
    """Elements as GMAT computed them, angles in [0, 360)."""
    return {
        "sma_km": final.sma_km,
        "ecc": final.ecc,
        "inc_deg": final.inc_deg,
        "raan_deg": wrap360(final.raan_deg),
        "aop_deg": wrap360(final.aop_deg),
        "ta_deg": wrap360(final.ta_deg),
    }


def _cartesian(final) -> list:
    return list(final.position_km) + list(final.velocity_km_s)


class GmatSession:
    """
    Represents a single MCP session, living for the entire lifetime of the
    server process. `runner` (run_mission by default) is replaceable for tests.
    """

    def __init__(self, runner=None, jobs_dir: str = None, backend=None):
        self._runner = runner or run_mission
        self._jobs_dir = jobs_dir
        self._backend = backend
        self._cache = OrderedDict()   # spec hash -> MissionRun
        self.mission_name = None
        self.output_dir = None  # None until set_mission() has been called
        self._clear()

    def _clear(self):
        self._draft = {"spacecraft": [], "force_models": [], "propagators": [], "sequence": []}
        # MCP-side metadata: which spacecraft a propagator flies, what was done.
        self.propagators = {}
        self._epochs = {}   # spacecraft -> initial epoch (UTCGregorian)

    # --- Mission folder ---------------------------------------------------------

    def set_mission(self, name: str, base_path: str = None) -> dict:
        """
        Sets the current mission name and its output folder.
        All subsequent exports (export_script, export_python, export_data,
        plot_*) resolved via resolve_path() will go into this folder.
        """
        if not name or not name.strip():
            raise ValueError("The mission name cannot be empty.")

        # Sanitize: basename only, forbidden Windows characters removed --
        # the mission name feeds a folder path, we don't want it to be able
        # to escape it (path traversal) or break under Windows.
        sanitized = name.strip()
        for ch in '<>:"/\\|?*':
            sanitized = sanitized.replace(ch, "_")
        sanitized = os.path.basename(sanitized)
        if not sanitized or sanitized in (".", ".."):
            raise ValueError(f"Invalid mission name: '{name}'.")

        base = base_path or PROJECT_DIR
        output_dir = os.path.join(base, "output", sanitized)
        os.makedirs(output_dir, exist_ok=True)

        self.mission_name = sanitized
        self.output_dir = output_dir

        return {"mission_name": sanitized, "output_dir": output_dir}

    def resolve_path(self, filename: str) -> str:
        """
        Resolves an export file name to an absolute path.

        If a mission is active (set_mission() already called): only the file
        name (basename) is kept -- any path/folder provided by the caller is
        ignored -- and the file is placed in the current mission's folder,
        whatever was passed.

        Otherwise (legacy behavior, no mission defined): a relative path is
        resolved against PROJECT_DIR rather than the process cwd (not
        guaranteed under Claude Desktop); an absolute path is kept as-is.
        """
        if self.output_dir is not None:
            path = os.path.join(self.output_dir, os.path.basename(filename))
        elif os.path.isabs(filename):
            path = filename
        else:
            path = os.path.join(PROJECT_DIR, filename)

        os.makedirs(os.path.dirname(path), exist_ok=True)
        return path

    def reset(self) -> dict:
        """
        Resets the session: removes every spacecraft, propagator and
        command, to start from a fresh mission without having to restart the
        server. The mission name and output folder are KEPT (a mission reset
        is a distinct action, via set_mission()).
        """
        n_sats = len(self._draft["spacecraft"])
        n_props = len(self.propagators)
        self._clear()
        self._cache.clear()
        return {
            "reset": True,
            "spacecraft_cleared": n_sats,
            "propagators_cleared": n_props,
            "mission_name": self.mission_name,
            "output_dir": self.output_dir,
        }

    # --- Spec and runs ----------------------------------------------------------

    def _mission_dict(self, draft: dict, history: bool = False, extra_outputs=()) -> dict:
        spec = {"name": self.mission_name or DEFAULT_MISSION_NAME, **copy.deepcopy(draft)}
        if history:
            # GMAT writes a report while propagating only: no file for a
            # spacecraft that was never propagated.
            flown = []
            for cmd in draft["sequence"]:
                if cmd["type"] == "propagate":
                    flown += [s for s in cmd["spacecraft"] if s not in flown]
                elif cmd["type"] == "finite_burn" and cmd["spacecraft"] not in flown:
                    flown.append(cmd["spacecraft"])
            spec["outputs"] = [{"type": "report", "name": f"{HISTORY_PREFIX}{sat}",
                                "spacecraft": sat, "fields": HISTORY_FIELDS} for sat in flown]
            spec["outputs"] += list(extra_outputs)
        return spec

    def mission(self):
        """The current spec, validated (what export_script compiles)."""
        if not self._draft["spacecraft"]:
            raise ValueError("No spacecraft in the session — call create_spacecraft() first.")
        return load_mission(self._mission_dict(self._draft))

    def _validate(self, draft: dict):
        return load_mission(self._mission_dict(draft))

    def new_job_dir(self, key: str) -> str:
        """A new, empty job folder: $GMCP_JOBS_DIR, else output/_jobs/ (kept)."""
        root = self._jobs_dir or os.environ.get("GMCP_JOBS_DIR") or \
            os.path.join(PROJECT_DIR, "output", "_jobs")
        os.makedirs(root, exist_ok=True)
        return tempfile.mkdtemp(prefix=key[:12] + "-", dir=root)

    def _run(self, draft: dict, extra_outputs=()):
        """Runs a draft (cached by spec hash); raises if GMAT did not finish."""
        mission = load_mission(self._mission_dict(draft, history=True,
                                                  extra_outputs=extra_outputs))
        key = spec_hash(mission)
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        mr = self._runner(mission, self.new_job_dir(key), backend=self._backend)
        if not mr.run.ok:
            tail = "\n".join(mr.run.log_tail.splitlines()[-LOG_LINES:])
            raise RuntimeError(f"GMAT run {mr.run.status.value} ({mr.run.reason}); "
                               f"nothing was changed. Job folder: {mr.run.job_dir}\n{tail}")
        self._cache[key] = mr
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)
        return mr

    def _results(self):
        return self._run(self._draft).results

    def _try(self, change):
        """
        Applies change(draft) to a copy, validates and runs it. The caller
        adopts the draft (self._draft = draft) once it accepts the result.
        """
        draft = copy.deepcopy(self._draft)
        change(draft)
        self._validate(draft)
        return draft, self._run(draft).results

    def _sat(self, draft: dict, name: str) -> dict:
        return next(sc for sc in draft["spacecraft"] if sc["name"] == name)

    def _entry(self, propagator_name: str) -> dict:
        if propagator_name not in self.propagators:
            raise ValueError(f"No propagator named '{propagator_name}' in this session.")
        return self.propagators[propagator_name]

    def _elapsed(self, sat_name: str) -> float:
        """Time flown by a spacecraft so far, all its propagators together."""
        return sum(t["duration_sec"] for e in self.propagators.values()
                   if e["spacecraft_name"] == sat_name
                   for t in e["timeline"] if t["type"] in ("propagate", "finite_burn"))

    def _record(self, entry: dict, event: dict, source: str):
        if event["type"] in ("propagate", "finite_burn"):
            entry["total_propagated_sec"] += event["duration_sec"]
        entry["timeline"].append(event)
        entry["last_state_source"] = source

    # --- Spacecraft -------------------------------------------------------------

    def _add_spacecraft(self, sat: dict) -> None:
        if any(sc["name"] == sat["name"] for sc in self._draft["spacecraft"]):
            raise ValueError(
                f"A spacecraft named '{sat['name']}' already exists in this session."
            )
        draft = copy.deepcopy(self._draft)
        draft["spacecraft"].append(sat)
        self._validate(draft)
        self._draft = draft

    def create_spacecraft(self, name: str, sma_km: float = None, ecc: float = None,
                          inc_deg: float = None, raan_deg: float = 0.0,
                          aop_deg: float = 0.0, ta_deg: float = 0.0,
                          epoch: str = "01 Jan 2026 00:00:00.000",
                          cartesian_state: list = None) -> dict:
        """
        Creates a spacecraft, either from Keplerian elements (sma_km/ecc/inc_deg...)
        or from a cartesian state [x, y, z, vx, vy, vz] (km, km/s) in the
        inertial EarthMJ2000Eq frame. The two modes are mutually exclusive.
        """
        if cartesian_state is not None:
            if sma_km is not None or ecc is not None or inc_deg is not None:
                raise ValueError(
                    "cartesian_state and the Keplerian elements (sma_km/ecc/inc_deg) "
                    "are mutually exclusive."
                )
            if len(cartesian_state) != 6:
                raise ValueError(
                    "cartesian_state must contain 6 values [x, y, z, vx, vy, vz]."
                )
            state = {"type": "cartesian", "position_km": list(cartesian_state[:3]),
                     "velocity_km_s": list(cartesian_state[3:])}
            kep = cartesian_to_keplerian(cartesian_state)
            creation = {k: kep[k] for k in
                        ("sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg")}
        elif sma_km is None or ecc is None or inc_deg is None:
            raise ValueError(
                "Provide either the Keplerian elements (sma_km, ecc, inc_deg), "
                "or a cartesian_state."
            )
        else:
            creation = {"sma_km": sma_km, "ecc": ecc, "inc_deg": inc_deg,
                        "raan_deg": raan_deg, "aop_deg": aop_deg, "ta_deg": ta_deg}
            state = {"type": "keplerian", **creation}

        self._add_spacecraft({"name": name, "epoch": epoch, "state": state})
        self._epochs[name] = epoch
        return {"name": name, **creation, "epoch": epoch}

    @staticmethod
    def parse_tle(line1: str, line2: str) -> dict:
        """
        Reads a TLE (2 lines) and returns its mean elements (SGP4), without
        creating anything. The semi-major axis is derived from the mean motion.
        """
        return parse_tle(line1, line2)

    def create_spacecraft_from_tle(self, name: str, line1: str, line2: str) -> dict:
        """
        Creates a spacecraft from a TLE. The spec keeps the TLE; the compiled
        script declares its SGP4 state at the TLE epoch in a TEME frame and
        GMAT converts it to EarthMJ2000Eq (one run reads that state back).
        """
        self._add_spacecraft({"name": name, "state": {"type": "tle", "line1": line1,
                                                      "line2": line2}})
        try:
            final = self._results().final[name]
        except Exception:
            self._draft["spacecraft"].pop()
            raise
        self._epochs[name] = tle_state_teme(line1, line2)["epoch"]
        kep = cartesian_to_keplerian(_cartesian(final))
        return {
            "name": name,
            **{k: kep[k] for k in ("sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg")},
            "epoch": final.epoch_utc,
            "norad_id": parse_tle(line1, line2)["norad_id"],
            "source": "TLE/SGP4",
        }

    def get_spacecraft_state(self, name: str) -> dict:
        if name not in self._epochs:
            raise ValueError(f"No spacecraft named '{name}' in this session.")
        final = self._results().final[name]
        return {"name": name, "epoch": final.epoch_utc, **_elements(final)}

    def list_spacecraft(self) -> list:
        return [sc["name"] for sc in self._draft["spacecraft"]]

    # --- Propagators --------------------------------------------------------------

    def create_propagator(self, spacecraft_name: str,
                          propagator_name: str = None,
                          step_size_sec: float = 60.0,
                          integrator: str = "PrinceDormand78",
                          gravity_degree: int = 0,
                          gravity_order: int = None,
                          gravity_file: str = "JGM3",
                          third_bodies: list = None,
                          enable_drag: bool = False,
                          atmosphere_model: str = "MSISE90",
                          enable_srp: bool = False,
                          dry_mass_kg: float = 850.0,
                          cd: float = 2.2,
                          drag_area_m2: float = 15.0,
                          cr: float = 1.8,
                          srp_area_m2: float = 1.0) -> dict:
        """
        Adds a force model and a propagator for an existing spacecraft.

        By default (gravity_degree=0), the force model is a simple Earth
        point-mass. Pass parameters to enrich the model (harmonics,
        third-bodies, drag, SRP). The integrator's maximum step is the step
        size, so the state history is sampled at least that often.
        """
        if spacecraft_name not in self._epochs:
            raise ValueError(f"No spacecraft named '{spacecraft_name}' in this session.")
        prop_name = propagator_name or f"Prop_{spacecraft_name}"
        if prop_name in self.propagators:
            raise ValueError(
                f"A propagator named '{prop_name}' already exists in this session."
            )
        gravity_order = gravity_degree if gravity_order is None else gravity_order
        fm_name = f"FM_{prop_name}"

        draft = copy.deepcopy(self._draft)
        sat = self._sat(draft, spacecraft_name)
        if enable_drag or enable_srp:
            sat["dry_mass_kg"] = dry_mass_kg
        if enable_drag:
            sat.update(cd=cd, drag_area_m2=drag_area_m2)
        if enable_srp:
            sat.update(cr=cr, srp_area_m2=srp_area_m2)
        fm = {"name": fm_name,
              "gravity": {"degree": gravity_degree, "order": gravity_order, "file": gravity_file},
              "third_bodies": list(third_bodies or []), "srp": enable_srp}
        if enable_drag:
            fm["drag"] = {"model": atmosphere_model}
        draft["force_models"].append(fm)
        draft["propagators"].append({"name": prop_name, "force_model": fm_name,
                                     "integrator": integrator,
                                     "initial_step_s": step_size_sec,
                                     "max_step_s": step_size_sec})
        mission = self._validate(draft)
        self._draft = draft

        force_config = {
            "gravity_degree": gravity_degree,
            "gravity_order": gravity_order,
            "gravity_file": gravity_file,
            "third_bodies": next(f.third_bodies for f in mission.force_models
                                 if f.name == fm_name),
            "enable_drag": enable_drag,
            "atmosphere_model": atmosphere_model,
            "enable_srp": enable_srp,
            "dry_mass_kg": dry_mass_kg,
            "cd": cd,
            "drag_area_m2": drag_area_m2,
            "cr": cr,
            "srp_area_m2": srp_area_m2,
        }
        self.propagators[prop_name] = {
            "spacecraft_name": spacecraft_name,
            "step_size_sec": step_size_sec,
            "force_config": force_config,
            "timeline": [],
            "total_propagated_sec": 0.0,
        }
        return {
            "propagator_name": prop_name,
            "spacecraft_name": spacecraft_name,
            "step_size_sec": step_size_sec,
            "integrator": integrator,
            "force_model": force_config,
        }

    def propagate(self, propagator_name: str, duration_sec: float = None,
                  stop_quantity: str = None, stop_value: float = None,
                  stop_apsis: str = None, stop_epoch: str = None,
                  backward: bool = False, max_days: float = 30.0) -> dict:
        """
        Propagates the spacecraft of this propagator until the first of the
        given stopping conditions (a duration, a quantity crossing a value,
        the next apsis, an epoch), and returns its final orbital state.
        """
        entry = self._entry(propagator_name)
        sat_name = entry["spacecraft_name"]
        stops = []
        if duration_sec is not None:
            if duration_sec <= 0:
                raise ValueError("duration_sec must be strictly positive (use backward=True "
                                 "to go back in time).")
            stops.append({"type": "duration", "seconds": duration_sec})
        if stop_quantity is not None:
            if stop_value is None:
                raise ValueError("stop_quantity needs a stop_value.")
            stops.append({"type": "parameter", "quantity": stop_quantity, "value": stop_value})
        if stop_apsis is not None:
            stops.append({"type": "apsis", "apsis": stop_apsis})
        if stop_epoch is not None:
            stops.append({"type": "epoch", "epoch": stop_epoch})
        if not stops:
            raise ValueError("Give duration_sec, or a stop condition (stop_quantity and "
                             "stop_value, stop_apsis, stop_epoch).")
        cmd = {"type": "propagate", "propagator": propagator_name, "spacecraft": [sat_name],
               "stop": stops[0] if len(stops) == 1 else stops}
        if backward:
            cmd["direction"] = "backward"
        timed = len(stops) == 1 and stops[0]["type"] == "duration"
        if not timed:
            cmd["max_days"] = max_days
            # How long it flies is only known after the run.
            start = epoch_to_jd(self._results().final[sat_name].epoch_utc)
        draft, results = self._try(lambda d: d["sequence"].append(cmd))
        final = results.final[sat_name]
        if timed:
            flown = -duration_sec if backward else duration_sec
        else:
            flown = round((epoch_to_jd(final.epoch_utc) - start) * 86400.0, 3)
        self._draft = draft
        self._record(entry, {"type": "propagate", "duration_sec": flown}, "propagated")
        return {"name": sat_name, "duration_sec": flown, "epoch": final.epoch_utc,
                **cartesian_to_keplerian(_cartesian(final))}

    # --- Maneuvers ----------------------------------------------------------------

    def _burn_name(self, propagator_name: str, kind: str) -> str:
        entry = self.propagators[propagator_name]
        n = sum(1 for t in entry["timeline"] if t["type"] == kind)
        prefix = "Burn" if kind == "maneuver" else "FiniteBurn"
        return f"{prefix}_{propagator_name}_{n + 1}"

    def apply_impulsive_burn(self, propagator_name: str, delta_v1_km_s: float,
                             delta_v2_km_s: float = 0.0, delta_v3_km_s: float = 0.0,
                             frame: str = "VNB") -> dict:
        """
        Applies an impulsive maneuver (instantaneous delta-v) to the
        spacecraft associated with this propagator, in the requested frame,
        and returns the resulting orbital state.

        Args:
            frame: "VNB" (prograde/normal/binormal, default), "LVLH",
                "MJ2000Eq" (these three in an Earth-centered local frame), or
                "Inertial" (delta-v expressed directly in EarthMJ2000Eq).
        """
        entry = self._entry(propagator_name)
        if frame not in _IMPULSIVE_FRAMES:
            raise ValueError(f"Frame '{frame}' unknown — expected one of "
                             f"{sorted(_IMPULSIVE_FRAMES[:3])} or 'Inertial'.")
        sat_name = entry["spacecraft_name"]
        burn_name = self._burn_name(propagator_name, "maneuver")
        dv = [delta_v1_km_s, delta_v2_km_s, delta_v3_km_s]
        draft, results = self._try(lambda d: d["sequence"].append({
            "type": "impulsive_burn", "name": burn_name, "spacecraft": sat_name,
            "frame": frame, "delta_v_km_s": dv}))
        self._draft = draft
        self._record(entry, {"type": "maneuver", "burn_name": burn_name, "frame": frame,
                             "delta_v_km_s": dv, "at_elapsed_sec": self._elapsed(sat_name)},
                     "maneuvered")
        return {"name": sat_name, "burn_name": burn_name, "frame": frame,
                "delta_v_km_s": dv, **_elements(results.final[sat_name])}

    def create_thruster(self, spacecraft_name: str, thruster_name: str = None,
                        thrust_n: float = 440.0, isp_s: float = 320.0,
                        fuel_mass_kg: float = 200.0,
                        tank_name: str = None) -> dict:
        """
        Declares a chemical thruster (constant thrust) and its tank on a
        spacecraft, in view of a finite-burn maneuver (apply_finite_burn).
        """
        if spacecraft_name not in self._epochs:
            raise ValueError(f"No spacecraft named '{spacecraft_name}' in this session.")
        if thrust_n <= 0 or isp_s <= 0 or fuel_mass_kg <= 0:
            raise ValueError("thrust_n, isp_s and fuel_mass_kg must be strictly positive.")
        thr_name = thruster_name or f"Thruster_{spacecraft_name}"
        tnk_name = tank_name or f"Tank_{spacecraft_name}"
        for sc in self._draft["spacecraft"]:
            if any(t["name"] == thr_name for t in sc.get("thrusters", [])):
                raise ValueError(f"A thruster named '{thr_name}' already exists in this session.")
            if any(t["name"] == tnk_name for t in sc.get("tanks", [])):
                raise ValueError(f"A tank named '{tnk_name}' already exists in this session "
                                 f"— give another tank_name.")
        draft = copy.deepcopy(self._draft)
        sat = self._sat(draft, spacecraft_name)
        sat.setdefault("tanks", []).append({"name": tnk_name, "fuel_mass_kg": fuel_mass_kg})
        sat.setdefault("thrusters", []).append({"name": thr_name, "tank": tnk_name,
                                                "thrust_n": thrust_n, "isp_s": isp_s})
        self._validate(draft)
        self._draft = draft
        return {
            "thruster_name": thr_name,
            "tank_name": tnk_name,
            "spacecraft_name": spacecraft_name,
            "thrust_n": thrust_n,
            "isp_s": isp_s,
            "fuel_mass_kg": fuel_mass_kg,
        }

    def apply_finite_burn(self, propagator_name: str, duration_sec: float,
                          direction: str = "prograde",
                          thruster_name: str = None,
                          segment_sec: float = None) -> dict:
        """
        Applies a finite-burn maneuver (continuous thrust) for duration_sec,
        integrated by GMAT (BeginFiniteBurn/EndFiniteBurn). The burn stops
        early if the tank runs dry. segment_sec is ignored (kept for
        compatibility: the thrust is no longer discretized).
        """
        entry = self._entry(propagator_name)
        if duration_sec <= 0:
            raise ValueError("duration_sec must be strictly positive.")
        if direction not in _FINITE_BURN_DIRECTIONS:
            raise ValueError(
                f"Direction '{direction}' unknown — expected one of "
                f"{sorted(_FINITE_BURN_DIRECTIONS)}."
            )
        sat_name = entry["spacecraft_name"]
        owner = {t["name"]: sc["name"] for sc in self._draft["spacecraft"]
                 for t in sc.get("thrusters", [])}
        if thruster_name is None:
            candidates = [n for n, s in owner.items() if s == sat_name]
            if not candidates:
                raise ValueError(
                    f"No thruster for '{sat_name}' — call create_thruster() first."
                )
            if len(candidates) > 1:
                raise ValueError(
                    f"Several thrusters for '{sat_name}' — specify thruster_name "
                    f"among {candidates}."
                )
            thruster_name = candidates[0]
        elif thruster_name not in owner:
            raise ValueError(f"No thruster named '{thruster_name}' in this session.")
        elif owner[thruster_name] != sat_name:
            raise ValueError(
                f"The thruster '{thruster_name}' belongs to '{owner[thruster_name]}', "
                f"not to '{sat_name}'."
            )

        burn_name = self._burn_name(propagator_name, "finite_burn")
        draft = copy.deepcopy(self._draft)
        draft["sequence"].append({
            "type": "finite_burn", "name": burn_name, "spacecraft": sat_name,
            "thruster": thruster_name, "propagator": propagator_name,
            "duration_s": duration_sec, "direction": direction})
        mission = self._validate(draft)
        plan = fuel_plan(mission)[-1]
        if plan["effective_s"] == 0:
            raise ValueError(f"The tank of thruster '{thruster_name}' is empty.")
        results = self._run(draft).results
        self._draft = draft

        thr = mission.spacecraft_named(sat_name).thruster(thruster_name)
        final = results.final[sat_name]
        fuel_used = plan["effective_s"] * thr.mass_flow_kg_s
        m1 = final.total_mass_kg
        # Ideal rocket equation, exact for constant thrust and Isp, with the
        # g0 GMAT burns propellant with (thr.mass_flow_kg_s).
        dv = thr.thrust_n / thr.mass_flow_kg_s * math.log((m1 + fuel_used) / m1) / 1000.0
        self._record(entry, {
            "type": "finite_burn", "burn_name": burn_name, "thruster_name": thruster_name,
            "tank_name": thr.tank, "direction": direction, "duration_sec": plan["effective_s"],
            "at_elapsed_sec": self._elapsed(sat_name),
            "fuel_exhausted": plan["effective_s"] < duration_sec}, "finite_burn")
        result = {
            "name": sat_name,
            "burn_name": burn_name,
            "thruster_name": thruster_name,
            "direction": direction,
            "duration_sec": plan["effective_s"],
            "delta_v_total_km_s": dv,
            "fuel_used_kg": fuel_used,
            "fuel_remaining_kg": final.fuel_kg[thr.tank],
            "final_mass_kg": m1,
            **cartesian_to_keplerian(_cartesian(final)),
        }
        if plan["effective_s"] < duration_sec:
            result["warning"] = (
                "Tank exhausted before the end of the requested duration — "
                "burn interrupted."
            )
        return result

    def target_maneuver(self, propagator_name: str, goal_type: str,
                        goal_value: float, control: str = "prograde",
                        initial_guess_km_s: float = 0.1,
                        tolerance: float = None,
                        max_iterations: int = 60) -> dict:
        """
        GMAT differential corrector (Target/Vary/Achieve): searches for the
        delta-v along one VNB axis that drives an orbital quantity, right
        after the burn, to a target value. The converged burn stays in the
        mission (and in the exported script) as a Target sequence.
        """
        entry = self._entry(propagator_name)
        if control not in _TARGET_CONTROL_AXIS:
            raise ValueError(
                f"control '{control}' unknown — expected one of "
                f"{sorted(_TARGET_CONTROL_AXIS)}."
            )
        sat_name = entry["spacecraft_name"]
        axis = _TARGET_CONTROL_AXIS[control]
        burn_name = self._burn_name(propagator_name, "maneuver")
        achieve = {"spacecraft": sat_name, "quantity": goal_type, "value": goal_value}
        if tolerance is not None:
            achieve["tolerance"] = tolerance
        draft, results = self._try(lambda d: d["sequence"].append({
            "type": "target", "max_iterations": max_iterations,
            "body": [{"type": "impulsive_burn", "name": burn_name, "spacecraft": sat_name,
                      "frame": "VNB", "delta_v_km_s": [0.0, 0.0, 0.0]}],
            "vary": [{"burn": burn_name, "component": axis,
                      "initial_km_s": initial_guess_km_s}],
            "achieve": [achieve]}))
        target = results.targets[-1]
        goal = target.goals[0]
        dv = target.controls[f"{burn_name}.{axis}"]
        if not target.converged:
            return {
                "error": (
                    f"Targeting did not converge in {max_iterations} iterations "
                    f"(residual {goal.reached - goal_value:.3e}). Last delta-v = {dv:.6f} "
                    f"km/s. Try a different initial_guess_km_s or check that the target "
                    f"is reachable with control '{control}'. Nothing was applied."
                ),
                "converged": False,
                "best_delta_v_km_s": dv,
                "best_residual": abs(goal.reached - goal_value),
            }
        self._draft = draft
        dv_components = [0.0, 0.0, 0.0]
        dv_components[axis - 1] = dv
        self._record(entry, {"type": "maneuver", "burn_name": burn_name, "frame": "VNB",
                             "delta_v_km_s": dv_components,
                             "at_elapsed_sec": self._elapsed(sat_name)}, "maneuvered")
        return {
            "name": sat_name,
            "converged": True,
            "goal_type": goal.quantity,
            "goal_value": goal_value,
            "achieved_value": goal.reached,
            "residual": goal.reached - goal_value,
            "delta_v_km_s": dv,
            "control": control,
            "burn_name": burn_name,
            **_elements(results.final[sat_name]),
        }

    # --- Analysis -------------------------------------------------------------------

    def time_to_apsis(self, propagator_name: str, apsis: str = "periapsis") -> dict:
        """
        Time remaining until the next periapsis/apoapsis/node from the
        spacecraft's current state (two-body Keplerian resolution).
        """
        sat_name = self._entry(propagator_name)["spacecraft_name"]
        final = self._results().final[sat_name]
        return {"propagator_name": propagator_name, **time_to_event(_cartesian(final), apsis)}

    def get_parameters(self, spacecraft_name: str, quantities: list) -> dict:
        """
        Values of any GMAT quantities (see list_parameters) for a spacecraft
        at the end of the current mission, as GMAT computes them.
        """
        if spacecraft_name not in self._epochs:
            raise ValueError(f"No spacecraft named '{spacecraft_name}' in this session.")
        if not quantities:
            raise ValueError("Give at least one quantity, e.g. ['latitude_deg', "
                             "'beta_angle_deg'].")
        query = {"type": "report", "name": f"{QUERY_PREFIX}{spacecraft_name}",
                 "spacecraft": spacecraft_name, "fields": list(quantities), "at": "end"}
        results = self._run(self._draft, extra_outputs=[query]).results
        columns = results.reports[query["name"]].columns
        return {"name": spacecraft_name, "epoch": results.final[spacecraft_name].epoch_utc,
                "values": {q: v[0] for q, v in columns.items()}}

    def get_history(self, propagator_name: str) -> list:
        """
        Returns the sampled state history of the propagator's spacecraft
        (one point per integrator step, at most step_size_sec apart),
        enriched with derived quantities: altitude, scalar speed, Keplerian
        elements.
        """
        entry = self._entry(propagator_name)
        sat_name = entry["spacecraft_name"]
        report = self._results().reports.get(f"{HISTORY_PREFIX}{sat_name}") \
            if entry["timeline"] else None
        if report is None:
            raise ValueError(
                f"No history for '{propagator_name}' — call propagate() first."
            )
        cols = report.columns
        jd0 = epoch_to_jd(self._epochs[sat_name])
        samples = []
        for i, epoch in enumerate(cols["epoch_utc"]):
            state = [cols[c][i] for c in HISTORY_FIELDS[1:]]
            r = math.sqrt(sum(x * x for x in state[:3]))
            samples.append({
                "elapsed_sec": round((epoch_to_jd(epoch) - jd0) * 86400.0, 3),
                "position_km": state[:3],
                "velocity_km_s": state[3:],
                "altitude_km": r - EARTH_RADIUS_KM,
                "speed_km_s": math.sqrt(sum(v * v for v in state[3:])),
                **cartesian_to_keplerian(state),
            })
        return samples

    def get_ground_track(self, propagator_name: str) -> list:
        """
        Ground track (geocentric latitude/longitude) computed from the state
        history, rotating the Earth at the GMST.

        Assumed approximation: uniform rotation at the sidereal rate from the
        GMST of the creation epoch (no nutation or polar motion, geocentric
        and not geodetic latitude), error ~ tenths of a degree.
        """
        samples = self.get_history(propagator_name)
        sat_name = self.propagators[propagator_name]["spacecraft_name"]
        gmst0 = gmst_rad(epoch_to_jd(self._epochs[sat_name]))
        track = []
        for s in samples:
            theta = gmst0 + EARTH_ROTATION_RAD_S * s["elapsed_sec"]
            lat, lon = subpoint(s["position_km"], theta)
            track.append({"elapsed_sec": s["elapsed_sec"], "lat_deg": lat, "lon_deg": lon})
        return track

    def get_report(self) -> dict:
        results = self._results()
        satellites_report = []
        for name in self.list_spacecraft():
            final = results.final[name]
            source = None
            for entry in self.propagators.values():
                if entry["spacecraft_name"] == name and entry["timeline"]:
                    source = entry["last_state_source"]
            if source:
                state = cartesian_to_keplerian(_cartesian(final))
            else:
                source, state = "creation", _elements(final)
            satellites_report.append({"name": name, "epoch": final.epoch_utc,
                                      "source": source, **state})

        propagators_report = []
        for prop_name, entry in self.propagators.items():
            maneuvers = []
            for t in entry["timeline"]:
                if t["type"] == "maneuver":
                    maneuvers.append({"burn_name": t["burn_name"], "frame": t["frame"],
                                      "delta_v_km_s": t["delta_v_km_s"]})
                elif t["type"] == "finite_burn":
                    maneuvers.append({"burn_name": t["burn_name"], "type": "finite_burn",
                                      "direction": t["direction"],
                                      "duration_sec": t["duration_sec"]})
            propagators_report.append({
                "propagator_name": prop_name,
                "spacecraft_name": entry["spacecraft_name"],
                "step_size_sec": entry["step_size_sec"],
                "total_propagated_sec": entry["total_propagated_sec"],
                "maneuvers": maneuvers,
            })

        return {
            "satellites": satellites_report,
            "propagators": propagators_report,
            "satellite_count": len(satellites_report),
            "propagator_count": len(propagators_report),
        }

    # --- Exports --------------------------------------------------------------------

    def get_mission_spec(self) -> str:
        """The current Mission Spec as JSON (what export_script compiles)."""
        return dump_mission(self.mission())

    def export_script(self, filename: str) -> dict:
        """
        Writes the GMAT .script of the current mission: the very script the
        runs execute (minus the internal history reports), openable in
        desktop GMAT. Output files it writes land next to it.
        """
        mission = self.mission()
        compiled = compile_mission(mission)
        filename = self.resolve_path(filename)
        with open(filename, "w", encoding="utf-8", newline="\n") as f:
            f.write(compiled.script)
        return {
            "filename": filename,
            "satellites_exported": self.list_spacecraft(),
            "propagators_exported": list(self.propagators),
            "spec_hash": compiled.spec_hash,
            "warnings": compiled.warnings,
        }

    def export_python(self, filename: str) -> dict:
        """
        Writes a standalone Python script that replays the whole mission
        through the GMAT API (load_gmat): it loads the compiled .script and
        runs it, then prints the final semi-major axis of each spacecraft.
        """
        script = compile_mission(self.mission()).script
        if '"""' in script:   # cannot happen with the compiler's output
            raise ValueError("The compiled script cannot be embedded in Python.")
        sats = self.list_spacecraft()
        content = (
            "# Python script generated automatically by gmat-mcp\n"
            "# Replays the mission with the GMAT API (load_gmat / gmatpy).\n"
            "import os\n"
            "import tempfile\n\n"
            "import load_gmat  # noqa: F401  (runs the GMAT bootstrap)\n"
            "from load_gmat import gmat\n\n"
            f'SCRIPT = r"""{script}"""\n\n'
            'path = os.path.join(tempfile.mkdtemp(), "mission.script")\n'
            'with open(path, "w") as f:\n'
            "    f.write(SCRIPT)\n"
            "if not (gmat.LoadScript(path) and gmat.RunScript()):\n"
            '    raise SystemExit("GMAT could not run the mission")\n'
            f"for sat in {sats!r}:\n"
            '    print(sat, "SMA =", gmat.GetRuntimeObject(sat).GetField("SMA"), "km")\n'
        )
        filename = self.resolve_path(filename)
        with open(filename, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        return {"filename": filename, "satellites_exported": sats}


# Single instance shared across the whole server (singleton).
session = GmatSession()
