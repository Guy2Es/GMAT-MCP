# gmat_session.py
"""
The MCP session: a Mission Spec built tool call by tool call.

Nothing here talks to GMAT. Every tool that returns a state compiles the
whole mission and runs it in an isolated worker (core.runner); results are
cached by spec hash, so reading a state twice runs GMAT once. A command is
kept only if its run succeeds: a failed run leaves the session as it was.
"""
import bisect
import copy
import difflib
import functools
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout

from core.astro import (
    EARTH_RADIUS_KM, EARTH_ROTATION_RAD_S, MU, cartesian_to_keplerian, epoch_to_jd, gmst_rad,
    parse_tle, subpoint, time_to_event, tle_state_teme, wrap360,
)
from core.compiler import compile_mission
from core.results import FinalState
from core.runner import run_mission
from core.spec import dump_mission, fuel_plan, load_mission, spec_hash
from core.spec.common import CENTRAL_BODIES, DEFAULT_CENTRAL_BODY, normalize_body
from core.spec.quantities import GMAT_RADIUS_KM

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
JOBS_KEPT = 20

# A tool call must answer well before the 60 s the client (and the bridge to the
# user's computer) allow: a run still going after WAIT_S keeps running in the
# background and the call ends with RunPending; repeating the same call joins it.
# The GMAT worker itself may take up to RUN_TIMEOUT_S.
WAIT_S = 45.0
# Safety bound of the event stops (apsis, quantity) that may never happen.
DEFAULT_MAX_DAYS = 60.0
RUN_TIMEOUT_S = 900.0
STATE_VERSION = 1


def _env_seconds(name: str, default: float) -> float:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


class RunPending(RuntimeError):
    """The run is not finished: it goes on in the background, ask again."""

    def __init__(self, job: dict):
        self.job = job
        super().__init__(
            f"The GMAT run (job {job['id']}) is still going after {job['elapsed_s']:.0f} s. "
            f"It continues in the background (up to {job['limit_s']:.0f} s) and nothing was "
            f"changed yet. Repeat exactly the same call to collect the result: do not change "
            f"its arguments and do not start another computation meanwhile (get_job_status "
            f"tells whether it is still running). Job folder: {job['job_dir']}")


class _Job:
    """A run in the background; `consumed` once a call has been given its outcome."""

    def __init__(self, key: str, mission_name: str, job_dir: str, future):
        self.key, self.mission_name, self.job_dir, self.future = key, mission_name, job_dir, future
        self.started = time.monotonic()
        self.finished = None
        self.consumed = False
        future.add_done_callback(self._done)

    def _done(self, _future):
        self.finished = time.monotonic()

    def info(self, limit_s: float) -> dict:
        elapsed = (self.finished or time.monotonic()) - self.started
        if not self.future.done():
            status = "running"
        elif self.future.exception() is not None:
            status = "failed"
        else:
            status = "done" if self.future.result().run.ok else "failed"
        return {"id": self.key[:12], "mission": self.mission_name, "status": status,
                "elapsed_s": round(elapsed, 1), "limit_s": limit_s, "job_dir": self.job_dir}


def _persisted(method):
    """A method that changes the session: the session is saved once it succeeded."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        out = method(self, *args, **kwargs)
        self._save()
        return out
    return wrapper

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

    Runs happen in the background (one at a time): a call waits `wait_s` for
    its run and raises RunPending after that. With a `state_file`, the session
    is saved after every change and reloaded by the next process, so a server
    restarted by its client finds the mission again.
    """

    def __init__(self, runner=None, jobs_dir: str = None, backend=None, state_file: str = None,
                 wait_s: float = None, run_timeout_s: float = None):
        self._runner = runner or run_mission
        self._jobs_dir = jobs_dir
        self._backend = backend
        self._state_file = state_file or None
        self._wait_s = _env_seconds("GMCP_WAIT_S", WAIT_S) if wait_s is None else wait_s
        self._run_timeout_s = (_env_seconds("GMCP_RUN_TIMEOUT_S", RUN_TIMEOUT_S)
                               if run_timeout_s is None else run_timeout_s)
        self._cache = OrderedDict()   # spec hash -> MissionRun (successful runs only)
        self._lock = threading.RLock()   # the cache is also filled by the run thread
        self._jobs = OrderedDict()    # spec hash -> _Job, the latest runs
        self._head = None             # {key, final}: final states of the current mission
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="gmat-run")
        self.mission_name = None
        self.output_dir = None  # None until set_mission() has been called
        self.restored = False   # True when the session was reloaded from the state file
        self._clear()
        self._load()

    def _clear(self):
        self._draft = {"spacecraft": [], "force_models": [], "propagators": [], "sequence": []}
        # MCP-side metadata: which spacecraft a propagator flies, what was done.
        self.propagators = {}
        self._epochs = {}   # spacecraft -> initial epoch (UTCGregorian)
        self._head = None   # final states of the current mission (see _current_final)

    # --- Saved state ------------------------------------------------------------

    def _save(self) -> None:
        """Writes the session to the state file; a failure never fails a tool."""
        if not self._state_file:
            return
        state = {"version": STATE_VERSION, "mission_name": self.mission_name,
                 "output_dir": self.output_dir, "draft": self._draft,
                 "propagators": self.propagators, "epochs": self._epochs,
                 "head": None if self._head is None else {
                     "key": self._head["key"],
                     "final": {n: f.model_dump() for n, f in self._head["final"].items()}}}
        try:
            os.makedirs(os.path.dirname(self._state_file), exist_ok=True)
            tmp = self._state_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(state, f)
            os.replace(tmp, self._state_file)
        except (OSError, TypeError, ValueError):
            pass

    def _load(self) -> None:
        """Takes the saved session back, if there is one and it is still a valid mission."""
        if not self._state_file or not os.path.exists(self._state_file):
            return
        try:
            with open(self._state_file, encoding="utf-8") as f:
                state = json.load(f)
            if state.get("version") != STATE_VERSION:
                return
            if state["draft"]["spacecraft"]:
                self._validate(state["draft"])
            self.mission_name = state["mission_name"]
            self.output_dir = state["output_dir"]
            if self.output_dir:
                os.makedirs(self.output_dir, exist_ok=True)
            self._draft = state["draft"]
            self.propagators = state["propagators"]
            self._epochs = state["epochs"]
            head = state.get("head")
            if head and head["key"] == self._flown_key(self._draft):
                self._head = {"key": head["key"],
                              "final": {n: FinalState(**f) for n, f in head["final"].items()}}
            self.restored = True
        except (OSError, ValueError, KeyError, TypeError):
            self.mission_name, self.output_dir = None, None
            self._clear()

    # --- Central body -----------------------------------------------------------

    @property
    def central_body(self) -> str:
        return self._draft.get("central_body", DEFAULT_CENTRAL_BODY)

    @property
    def _mu(self) -> float:
        return MU["Moon" if self.central_body == "Luna" else "Earth"]

    @property
    def central_radius_km(self) -> float:
        body = self.central_body
        return EARTH_RADIUS_KM if body == "Earth" else GMAT_RADIUS_KM[body]

    def _kep(self, state) -> dict:
        """Keplerian elements of a cartesian state around the central body."""
        return cartesian_to_keplerian(state, self._mu)

    # --- Mission folder ---------------------------------------------------------

    @_persisted
    def set_mission(self, name: str, base_path: str = None, central_body: str = None) -> dict:
        """
        Sets the current mission name and its output folder, and optionally its
        central body (Earth by default). All subsequent exports (export_script,
        export_python, export_data, plot_*) resolved via resolve_path() will go
        into this folder.
        """
        if not name or not name.strip():
            raise ValueError("The mission name cannot be empty.")
        if central_body is not None:
            central_body = normalize_body(central_body)
            if central_body not in CENTRAL_BODIES:
                raise ValueError(f"Unknown central body '{central_body}' "
                                 f"(choose from {', '.join(CENTRAL_BODIES)}).")
            if central_body != self.central_body and (
                    self._draft["spacecraft"] or self._draft["force_models"]):
                raise ValueError(
                    f"The mission already has spacecraft or propagators around the "
                    f"{self.central_body}: call reset_session() before changing the central "
                    f"body to {central_body}.")

        # Sanitize: basename only, forbidden Windows characters removed --
        # the mission name feeds a folder path, we don't want it to be able
        # to escape it (path traversal) or break under Windows.
        sanitized = name.strip()
        for ch in '<>:"/\\|?*':
            sanitized = sanitized.replace(ch, "_")
        sanitized = os.path.basename(sanitized)
        if not sanitized or sanitized in (".", ".."):
            raise ValueError(f"Invalid mission name: '{name}'.")

        warning = None
        output_dir = os.path.join(base_path or PROJECT_DIR, "output", sanitized)
        try:
            os.makedirs(output_dir, exist_ok=True)
        except OSError as e:
            if not base_path:
                raise
            fallback = os.path.join(PROJECT_DIR, "output", sanitized)
            os.makedirs(fallback, exist_ok=True)
            warning = (f"base_path '{base_path}' cannot be used ({e.strerror or e}): the "
                       f"mission folder is the default one, {fallback}.")
            output_dir = fallback

        self.mission_name = sanitized
        self.output_dir = output_dir
        if central_body is not None:
            self._set_central_body(self._draft, central_body)

        out = {"mission_name": sanitized, "output_dir": output_dir,
               "central_body": self.central_body}
        if warning:
            out["warning"] = warning
        return out

    @staticmethod
    def _set_central_body(draft: dict, central_body: str) -> None:
        """The default (Earth) is left out of the draft, as in any other spec."""
        if central_body == DEFAULT_CENTRAL_BODY:
            draft.pop("central_body", None)
        else:
            draft["central_body"] = central_body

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

    @_persisted
    def reset(self) -> dict:
        """
        Resets the session: removes every spacecraft, propagator and
        command, to start from a fresh mission without having to restart the
        server. The mission name, output folder and central body are KEPT (a
        mission reset is a distinct action, via set_mission()).
        """
        n_sats = len(self._draft["spacecraft"])
        n_props = len(self.propagators)
        central = self.central_body
        self._clear()
        self._set_central_body(self._draft, central)   # like the name: kept
        self._cache.clear()
        return {
            "reset": True,
            "central_body": central,
            "spacecraft_cleared": n_sats,
            "propagators_cleared": n_props,
            "mission_name": self.mission_name,
            "output_dir": self.output_dir,
            "note": "Nothing is left: create the spacecraft and propagators again; they "
                    "start from their creation state.",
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
        return self._checked(self.run_spec(mission))

    @staticmethod
    def _checked(mr):
        if not mr.run.ok:
            tail = "\n".join(mr.run.log_tail.splitlines()[-LOG_LINES:])
            raise RuntimeError(f"GMAT run {mr.run.status.value} ({mr.run.reason}); "
                               f"nothing was changed. Job folder: {mr.run.job_dir}\n{tail}")
        return mr

    def run_spec(self, mission):
        """
        The MissionRun of a validated mission, successful or not. A successful
        run is cached by spec hash. Otherwise it runs in the background: this
        waits `wait_s` for it and raises RunPending if it is still going, and the
        same mission asked again joins that run instead of starting another.
        """
        key = spec_hash(mission)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            job = self._jobs.get(key)
            if job is None or (job.future.done() and job.consumed):
                job = self._start(key, mission)
        try:
            mr = job.future.result(timeout=self._wait_s)
        except FutureTimeout:
            raise RunPending(job.info(self._run_timeout_s)) from None
        finally:
            if job.future.done():
                job.consumed = True
        self._store(key, job.future)   # the run thread may not have cached it yet
        return mr

    def _start(self, key: str, mission) -> _Job:
        job_dir = self.new_job_dir(key)
        future = self._pool.submit(self._runner, mission, job_dir, backend=self._backend,
                                   timeout_s=self._run_timeout_s)
        job = _Job(key, mission.name, job_dir, future)
        future.add_done_callback(lambda f, key=key: self._store(key, f))
        self._jobs[key] = job
        self._jobs.move_to_end(key)
        while len(self._jobs) > JOBS_KEPT:
            self._jobs.popitem(last=False)
        return job

    def _store(self, key: str, future) -> None:
        """Run thread: a successful run is cached even if nobody waits for it any more."""
        if future.exception() is None and future.result().run.ok:
            with self._lock:
                self._cache[key] = future.result()
                while len(self._cache) > CACHE_SIZE:
                    self._cache.popitem(last=False)

    def jobs(self) -> list:
        """The latest runs, newest first: id, status (running / done / failed), elapsed time."""
        with self._lock:
            return [j.info(self._run_timeout_s) for j in reversed(self._jobs.values())]

    def _results(self):
        """Results of the whole mission, history included (a full replay, cached)."""
        return self._run(self._draft).results

    # --- Fast path: only the new command runs ------------------------------------
    #
    # Replaying the whole mission for every command makes a long mission cost more
    # at every step. The state at the end of the current mission is known (`_head`),
    # so a new command runs on a "rebased" copy of the mission: same objects, but
    # every spacecraft starts from its final state and the sequence is that
    # command alone. The whole mission is replayed only for what needs the history.

    @staticmethod
    def _flown_key(draft: dict) -> str:
        """What decides the final states: the spacecraft and the commands that flew them."""
        state = {"central_body": draft.get("central_body", DEFAULT_CENTRAL_BODY),
                 "spacecraft": draft["spacecraft"], "sequence": draft["sequence"]}
        return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()

    def _current_final(self) -> dict:
        """Final state of every spacecraft of the current mission (a full replay if unknown)."""
        key = self._flown_key(self._draft)
        if self._head is not None and self._head["key"] == key:
            return self._head["final"]
        final = self._run(self._draft).results.final
        self._head = {"key": key, "final": final}
        return final

    def _adopt(self, draft: dict, results) -> None:
        """The draft becomes the mission; the results of its last command are its head."""
        self._draft = draft
        self._head = {"key": self._flown_key(draft), "final": results.final}

    def _rebased(self, commands: list, extra_outputs=()):
        """
        The mission that only runs `commands`, from the current final states; None
        when the current state cannot be rebased (an empty tank, no final state).
        """
        if re.search(r"elapsed_(s|days)\b", json.dumps(commands) + json.dumps(extra_outputs)):
            return None   # measured from the initial epoch: it would restart at every command
        final = self._current_final()
        spec = {"name": self.mission_name or DEFAULT_MISSION_NAME,
                **copy.deepcopy({k: v for k, v in self._draft.items() if k != "sequence"})}
        for sc in spec["spacecraft"]:
            f = final.get(sc["name"])
            if f is None:
                return None
            fuel = f.fuel_kg
            dry = f.total_mass_kg - sum(fuel.values())
            if dry <= 0 or any(fuel.get(t["name"], 0.0) <= 0 for t in sc.get("tanks", [])):
                return None
            for t in sc.get("tanks", []):
                t["fuel_mass_kg"] = fuel[t["name"]]
            sc.update(epoch=f.epoch_utc, dry_mass_kg=dry,
                      state={"type": "cartesian", "position_km": list(f.position_km),
                             "velocity_km_s": list(f.velocity_km_s)})
        spec["sequence"] = copy.deepcopy(commands)
        spec["outputs"] = list(extra_outputs)
        return load_mission(spec)

    def _advance(self, draft: dict):
        """
        MissionRun of the commands `draft` adds to the current mission, their results
        being those of the whole new mission (final states, targets). Full replay
        when the mission cannot be rebased.
        """
        commands = draft["sequence"][len(self._draft["sequence"]):]
        mission = self._rebased(commands)
        if mission is None:
            return self._run(draft)
        return self._checked(self.run_spec(mission))

    def _try(self, change):
        """
        Applies change(draft) to a copy, validates and runs the commands it adds.
        The caller adopts the draft (self._adopt) once it accepts the result.
        """
        draft = copy.deepcopy(self._draft)
        change(draft)
        self._validate(draft)
        return draft, self._advance(draft).results

    def _sat(self, draft: dict, name: str) -> dict:
        return next(sc for sc in draft["spacecraft"] if sc["name"] == name)

    def _resolve_propagator(self, name: str) -> str:
        """
        The propagator called `name`; a spacecraft name stands for its propagator
        when it has exactly one (models often pass 'Sat' for 'Prop_Sat').
        """
        if name in self.propagators:
            return name
        own = [p for p, e in self.propagators.items() if e["spacecraft_name"] == name]
        if len(own) == 1:
            return own[0]
        if own:
            hint = f" Spacecraft '{name}' has several propagators: {', '.join(own)}."
        elif self.propagators:
            hint = f" Did you mean '{difflib.get_close_matches(name, list(self.propagators), 1, 0)[0]}'? " \
                   f"(propagators: {', '.join(self.propagators)})"
        else:
            hint = " Create one with create_propagator first."
        raise ValueError(f"No propagator named '{name}' in this session.{hint}")

    # --- Replacing an object: the spacecraft starts again from its creation ------

    @staticmethod
    def _strings(obj) -> set:
        """Every string value inside a command (names of spacecraft, propagators...)."""
        if isinstance(obj, str):
            return {obj}
        if isinstance(obj, dict):
            return set().union(*map(GmatSession._strings, obj.values())) if obj else set()
        if isinstance(obj, list):
            return set().union(*map(GmatSession._strings, obj)) if obj else set()
        return set()

    def _strip_history(self, draft: dict, sat_name: str) -> int:
        """
        Removes from `draft` every command that flies `sat_name` (the spacecraft
        then starts again from its creation state); returns how many. A command
        that also flies another spacecraft cannot be split: reset_session then.
        """
        others = {sc["name"] for sc in draft["spacecraft"]} - {sat_name}
        kept, removed = [], 0
        for cmd in draft["sequence"]:
            names = self._strings(cmd)
            if sat_name not in names:
                kept.append(cmd)
                continue
            if names & others:
                raise ValueError(
                    f"A {cmd['type']} command flies '{sat_name}' together with "
                    f"{sorted(names & others)}: it cannot be undone for '{sat_name}' alone. "
                    f"Call reset_session to start over.")
            removed += 1
        draft["sequence"] = kept
        return removed

    def _forget_history(self, sat_name: str) -> None:
        """The session side of _strip_history: the propagators of `sat_name` flew nothing."""
        for e in self.propagators.values():
            if e["spacecraft_name"] == sat_name:
                e["timeline"], e["total_propagated_sec"] = [], 0.0

    @staticmethod
    def _drop_propagator(draft: dict, prop_name: str) -> None:
        fm = next((p["force_model"] for p in draft["propagators"] if p["name"] == prop_name),
                  None)
        draft["propagators"] = [p for p in draft["propagators"] if p["name"] != prop_name]
        draft["force_models"] = [f for f in draft["force_models"] if f["name"] != fm]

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

    def _add_spacecraft(self, sat: dict, replace: bool = False) -> dict:
        """
        Adds `sat` to the mission. With replace=True an existing spacecraft of
        that name is removed first, with its propagators and every command that
        flew it. Returns what was removed.
        """
        draft = copy.deepcopy(self._draft)
        removed = {"commands_removed": 0, "propagators_removed": []}
        if any(sc["name"] == sat["name"] for sc in draft["spacecraft"]):
            if not replace:
                raise ValueError(
                    f"A spacecraft named '{sat['name']}' already exists in this session, "
                    f"with other values. Pass replace=True to recreate it (its propagators "
                    f"and commands are removed), or call reset_session to start over.")
            removed["commands_removed"] = self._strip_history(draft, sat["name"])
            removed["propagators_removed"] = [p for p, e in self.propagators.items()
                                              if e["spacecraft_name"] == sat["name"]]
            for p in removed["propagators_removed"]:
                self._drop_propagator(draft, p)
            draft["spacecraft"] = [sc for sc in draft["spacecraft"] if sc["name"] != sat["name"]]
        draft["spacecraft"].append(sat)
        self._validate(draft)
        self._draft = draft
        for p in removed["propagators_removed"]:
            del self.propagators[p]
        return removed

    def _same_spacecraft(self, name: str, epoch: str, state: dict) -> bool:
        old = next((sc for sc in self._draft["spacecraft"] if sc["name"] == name), None)
        return old is not None and old.get("epoch") == epoch and old.get("state") == state

    @_persisted
    def create_spacecraft(self, name: str, sma_km: float = None, ecc: float = None,
                          inc_deg: float = None, raan_deg: float = 0.0,
                          aop_deg: float = 0.0, ta_deg: float = 0.0,
                          epoch: str = "01 Jan 2026 00:00:00.000",
                          cartesian_state: list = None, replace: bool = False) -> dict:
        """
        Creates a spacecraft, either from Keplerian elements (sma_km/ecc/inc_deg...)
        or from a cartesian state [x, y, z, vx, vy, vz] (km, km/s) in the
        inertial MJ2000Eq frame of the central body (EarthMJ2000Eq by default).
        The two modes are mutually exclusive.

        The same call made twice returns the existing spacecraft ("reused").
        replace=True recreates a spacecraft of that name: its propagators and
        every command that flew it are removed.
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
            kep = self._kep(cartesian_state)
            creation = {k: kep[k] for k in
                        ("sma_km", "ecc", "inc_deg", "raan_deg", "aop_deg", "ta_deg")}
        elif sma_km is None or ecc is None or inc_deg is None:
            raise ValueError(
                "Provide either the Keplerian elements (sma_km, ecc, inc_deg), "
                "or a cartesian_state. Examples: create_spacecraft(name='Sat', "
                "sma_km=7000, ecc=0.001, inc_deg=28.5) or create_spacecraft(name='Sat', "
                "cartesian_state=[7000, 0, 0, 0, 7.546, 0])."
            )
        else:
            creation = {"sma_km": sma_km, "ecc": ecc, "inc_deg": inc_deg,
                        "raan_deg": raan_deg, "aop_deg": aop_deg, "ta_deg": ta_deg}
            state = {"type": "keplerian", **creation}

        if not replace and self._same_spacecraft(name, epoch, state):
            return {"name": name, **creation, "epoch": epoch, "reused": True,
                    "note": "This spacecraft already existed with these values: nothing "
                            "was changed (its propagators and commands are kept)."}
        existed = name in self._epochs
        removed = self._add_spacecraft({"name": name, "epoch": epoch, "state": state},
                                       replace=replace)
        self._epochs[name] = epoch
        out = {"name": name, **creation, "epoch": epoch}
        if existed:
            out.update(replaced=True, **removed)
        return out

    @staticmethod
    def parse_tle(line1: str, line2: str) -> dict:
        """
        Reads a TLE (2 lines) and returns its mean elements (SGP4), without
        creating anything. The semi-major axis is derived from the mean motion.
        """
        return parse_tle(line1, line2)

    @_persisted
    def create_spacecraft_from_tle(self, name: str, line1: str, line2: str) -> dict:
        """
        Creates a spacecraft from a TLE. The spec keeps the TLE; the compiled
        script declares its SGP4 state at the TLE epoch in a TEME frame and
        GMAT converts it to EarthMJ2000Eq (one run reads that state back).
        """
        self._add_spacecraft({"name": name, "state": {"type": "tle", "line1": line1,
                                                      "line2": line2}})
        try:
            final = self._current_final()[name]
        except Exception:
            self._draft["spacecraft"].pop()
            raise
        self._epochs[name] = tle_state_teme(line1, line2)["epoch"]
        kep = self._kep(_cartesian(final))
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
        final = self._current_final()[name]
        return {"name": name, "epoch": final.epoch_utc, **_elements(final)}

    def list_spacecraft(self) -> list:
        return [sc["name"] for sc in self._draft["spacecraft"]]

    # --- Propagators --------------------------------------------------------------

    @_persisted
    def create_propagator(self, spacecraft_name: str,
                          propagator_name: str = None,
                          step_size_sec: float = 60.0,
                          integrator: str = "PrinceDormand78",
                          gravity_degree: int = 0,
                          gravity_order: int = None,
                          gravity_file: str = None,
                          third_bodies: list = None,
                          enable_drag: bool = False,
                          atmosphere_model: str = "MSISE90",
                          enable_srp: bool = False,
                          dry_mass_kg: float = 850.0,
                          cd: float = 2.2,
                          drag_area_m2: float = 15.0,
                          cr: float = 1.8,
                          srp_area_m2: float = 1.0,
                          replace: bool = False) -> dict:
        """
        Adds a force model and a propagator for an existing spacecraft.

        By default (gravity_degree=0), the force model is a simple point-mass
        of the mission's central body. Pass parameters to enrich the model
        (harmonics, third-bodies, drag, SRP). The integrator's maximum step is
        the step size, so the state history is sampled at least that often.
        gravity_file=None picks the Earth's default model (JGM3); around Luna a
        field (degree >= 2) needs an explicit gravity_file.

        The same call made twice returns the existing propagator ("reused").
        replace=True recreates a propagator of that name: every command that
        flew its spacecraft is removed, so the spacecraft starts again from
        its creation state.
        """
        if spacecraft_name not in self._epochs:
            raise ValueError(f"No spacecraft named '{spacecraft_name}' in this session.")
        prop_name = propagator_name or f"Prop_{spacecraft_name}"
        args = {k: v for k, v in locals().items()
                if k not in ("self", "propagator_name", "replace", "prop_name")}
        args["third_bodies"] = list(third_bodies or [])
        old = self.propagators.get(prop_name)
        if old is not None and not replace:
            if old.get("args") == args:
                return {**self._propagator_info(prop_name, old), "reused": True,
                        "note": "This propagator already existed with these values: nothing "
                                "was changed (the spacecraft keeps its current state)."}
            raise ValueError(
                f"A propagator named '{prop_name}' already exists in this session, with "
                f"other values. Pass replace=True to recreate it (the spacecraft then starts "
                f"again from its creation state), give another propagator_name, or call "
                f"reset_session to start over.")
        gravity_order = gravity_degree if gravity_order is None else gravity_order
        fm_name = f"FM_{prop_name}"

        draft = copy.deepcopy(self._draft)
        commands_removed = 0
        if old is not None:
            commands_removed = self._strip_history(draft, old["spacecraft_name"])
            if old["spacecraft_name"] != spacecraft_name:
                commands_removed += self._strip_history(draft, spacecraft_name)
            self._drop_propagator(draft, prop_name)
        sat = self._sat(draft, spacecraft_name)
        if enable_drag or enable_srp:
            sat["dry_mass_kg"] = dry_mass_kg
        if enable_drag:
            sat.update(cd=cd, drag_area_m2=drag_area_m2)
        if enable_srp:
            sat.update(cr=cr, srp_area_m2=srp_area_m2)
        gravity = {"degree": gravity_degree, "order": gravity_order}
        if gravity_file is not None:
            gravity["file"] = gravity_file
        fm = {"name": fm_name, "gravity": gravity,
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
        if old is not None:
            del self.propagators[prop_name]
            self._forget_history(old["spacecraft_name"])
            self._forget_history(spacecraft_name)

        force_config = {
            "gravity_degree": gravity_degree,
            "gravity_order": gravity_order,
            "gravity_file": gravity_file or mission.force_models[-1].gravity.model_for(
                mission.central_body),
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
            "integrator": integrator,
            "args": args,
        }
        out = self._propagator_info(prop_name, self.propagators[prop_name])
        if old is not None:
            out.update(replaced=True, commands_removed=commands_removed)
        return out

    @staticmethod
    def _propagator_info(prop_name: str, entry: dict) -> dict:
        return {
            "propagator_name": prop_name,
            "spacecraft_name": entry["spacecraft_name"],
            "step_size_sec": entry["step_size_sec"],
            "integrator": entry.get("integrator") or entry.get("args", {}).get("integrator"),
            "force_model": entry["force_config"],
        }

    @_persisted
    def propagate(self, propagator_name: str, duration_sec: float = None,
                  stop_quantity: str = None, stop_value: float = None,
                  stop_apsis: str = None, stop_epoch: str = None,
                  backward: bool = False, max_days: float = DEFAULT_MAX_DAYS) -> dict:
        """
        Propagates the spacecraft of this propagator until the first of the
        given stopping conditions (a duration, a quantity crossing a value,
        the next apsis, an epoch), and returns its final orbital state.

        The answer starts with stop_met / stop_reason: stop_met is False when
        the max_days safety bound ended the flight before any condition was
        met. duration_sec is this segment only; elapsed_total_sec is the time
        flown since the spacecraft's creation (initial_epoch).
        """
        propagator_name = self._resolve_propagator(propagator_name)
        entry = self.propagators[propagator_name]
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
        start = epoch_to_jd(self._current_final()[sat_name].epoch_utc)
        if not timed:
            if stop_epoch is not None:
                # An epoch is always reached in the right direction: the guard that
                # protects the other events must not cut the flight short.
                days = epoch_to_jd(stops[-1]["epoch"]) - start
                if days == 0 or (days < 0) != backward:
                    raise ValueError(
                        f"stop_epoch {stops[-1]['epoch']} is not "
                        f"{'before' if backward else 'after'} the spacecraft's current epoch "
                        f"{self._current_final()[sat_name].epoch_utc}"
                        f"{'' if backward else ' (backward=True goes back in time)'}.")
                max_days = max(max_days, abs(days) + 1.0)
            if duration_sec is not None:
                # The duration is the horizon asked for: the guard must not come first.
                max_days = max(max_days, duration_sec / 86400.0 + 1.0)
            cmd["max_days"] = max_days
        draft, results = self._try(lambda d: d["sequence"].append(cmd))
        final = results.final[sat_name]
        if timed:
            flown = -duration_sec if backward else duration_sec
        else:
            flown = round((epoch_to_jd(final.epoch_utc) - start) * 86400.0, 3)
        self._adopt(draft, results)
        self._record(entry, {"type": "propagate", "duration_sec": flown}, "propagated")
        epoch_hit = stop_epoch is not None and final.epoch_utc == stops[-1]["epoch"]
        if duration_sec is not None and abs(flown) >= duration_sec - 1.0:
            reason = "duration"
        elif epoch_hit:
            reason = "stop_epoch"
        elif not timed and abs(flown) >= max_days * 86400.0 - 1.0:
            reason = "max_days"
        else:
            events = [n for n, v in (("stop_quantity", stop_quantity),
                                     ("stop_apsis", stop_apsis),
                                     ("stop_epoch", stop_epoch)) if v is not None]
            reason = events[0] if len(events) == 1 else " or ".join(events)
        out = {"stop_met": reason != "max_days", "stop_reason": reason,
               "name": sat_name, "propagator_name": propagator_name,
               "duration_sec": flown,
               "elapsed_total_sec": round(self._elapsed(sat_name), 3),
               "initial_epoch": self._epochs.get(sat_name),
               "epoch": final.epoch_utc,
               **self._kep(_cartesian(final))}
        if reason == "max_days":
            out["warning"] = (
                f"STOP CONDITION NOT MET: the propagation was cut by the max_days="
                f"{max_days:g} days safety bound. The spacecraft is now at {final.epoch_utc} "
                f"({flown / 86400.0:+.3f} days in this call). Propagate again (from here) "
                f"or raise max_days.")
        return out

    # --- Maneuvers ----------------------------------------------------------------

    def _burn_name(self, propagator_name: str, kind: str) -> str:
        entry = self.propagators[propagator_name]
        n = sum(1 for t in entry["timeline"] if t["type"] == kind)
        prefix = "Burn" if kind == "maneuver" else "FiniteBurn"
        return f"{prefix}_{propagator_name}_{n + 1}"

    @_persisted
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
        propagator_name = self._resolve_propagator(propagator_name)
        entry = self.propagators[propagator_name]
        if frame not in _IMPULSIVE_FRAMES:
            raise ValueError(f"Frame '{frame}' unknown — expected one of "
                             f"{sorted(_IMPULSIVE_FRAMES[:3])} or 'Inertial'.")
        sat_name = entry["spacecraft_name"]
        burn_name = self._burn_name(propagator_name, "maneuver")
        dv = [delta_v1_km_s, delta_v2_km_s, delta_v3_km_s]
        draft, results = self._try(lambda d: d["sequence"].append({
            "type": "impulsive_burn", "name": burn_name, "spacecraft": sat_name,
            "frame": frame, "delta_v_km_s": dv}))
        self._adopt(draft, results)
        self._record(entry, {"type": "maneuver", "burn_name": burn_name, "frame": frame,
                             "delta_v_km_s": dv, "at_elapsed_sec": self._elapsed(sat_name)},
                     "maneuvered")
        return {"name": sat_name, "burn_name": burn_name, "frame": frame,
                "delta_v_km_s": dv, **_elements(results.final[sat_name])}

    @_persisted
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

    @_persisted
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
        propagator_name = self._resolve_propagator(propagator_name)
        entry = self.propagators[propagator_name]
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
        results = self._advance(draft).results
        self._adopt(draft, results)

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
            **self._kep(_cartesian(final)),
        }
        if plan["effective_s"] < duration_sec:
            result["warning"] = (
                "Tank exhausted before the end of the requested duration — "
                "burn interrupted."
            )
        return result

    @_persisted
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
        propagator_name = self._resolve_propagator(propagator_name)
        entry = self.propagators[propagator_name]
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
        self._adopt(draft, results)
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
        propagator_name = self._resolve_propagator(propagator_name)
        sat_name = self.propagators[propagator_name]["spacecraft_name"]
        final = self._current_final()[sat_name]
        return {"propagator_name": propagator_name,
                **time_to_event(_cartesian(final), apsis, self._mu)}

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
        mission = self._rebased([], extra_outputs=[query])   # from the final state: no replay
        if mission is None:
            results = self._run(self._draft, extra_outputs=[query]).results
        else:
            results = self._checked(self.run_spec(mission)).results
        columns = results.reports[query["name"]].columns
        return {"name": spacecraft_name, "epoch": results.final[spacecraft_name].epoch_utc,
                "values": {q: v[0] for q, v in columns.items()}}

    def get_history(self, propagator_name: str, max_points: int = None) -> list:
        """
        Returns the sampled state history of the propagator's spacecraft
        (one point per integrator step, at most step_size_sec apart),
        enriched with derived quantities: altitude, scalar speed, Keplerian
        elements. With max_points, evenly spaced samples (the first and the last
        kept) are computed instead of all of them: a plot of a long mission does
        not need hundreds of thousands of points.
        """
        propagator_name = self._resolve_propagator(propagator_name)
        entry = self.propagators[propagator_name]
        sat_name = entry["spacecraft_name"]
        report = self._results().reports.get(f"{HISTORY_PREFIX}{sat_name}") \
            if entry["timeline"] else None
        if report is None:
            raise ValueError(
                f"No history for '{propagator_name}' — call propagate() first."
            )
        cols = report.columns
        jd0 = epoch_to_jd(self._epochs[sat_name])
        elapsed = [round((epoch_to_jd(e) - jd0) * 86400.0, 3) for e in cols["epoch_utc"]]
        rows = range(len(elapsed))
        if max_points is not None and len(elapsed) > max_points:
            stride = math.ceil(len(elapsed) / max_points)
            keep = set(range(0, len(elapsed), stride)) | {len(elapsed) - 1}
            # The burns stay on the plots: keep the last sample at each of their instants.
            for event in entry["timeline"]:
                if "at_elapsed_sec" in event:
                    keep.add(max(bisect.bisect_right(elapsed, event["at_elapsed_sec"]) - 1, 0))
            rows = sorted(keep)
        samples = []
        for i in rows:
            epoch = cols["epoch_utc"][i]
            state = [cols[c][i] for c in HISTORY_FIELDS[1:]]
            r = math.sqrt(sum(x * x for x in state[:3]))
            samples.append({
                "elapsed_sec": elapsed[i],
                "position_km": state[:3],
                "velocity_km_s": state[3:],
                "altitude_km": r - self.central_radius_km,
                "speed_km_s": math.sqrt(sum(v * v for v in state[3:])),
                **self._kep(state),
            })
        return samples

    def get_ground_track(self, propagator_name: str, max_points: int = None) -> list:
        """
        Ground track (geocentric latitude/longitude) computed from the state
        history, rotating the Earth at the GMST.

        Assumed approximation: uniform rotation at the sidereal rate from the
        GMST of the creation epoch (no nutation or polar motion, geocentric
        and not geodetic latitude), error ~ tenths of a degree.
        """
        if self.central_body != "Earth":
            raise ValueError(f"The ground track is only computed around the Earth (the "
                             f"central body is {self.central_body}).")
        propagator_name = self._resolve_propagator(propagator_name)
        samples = self.get_history(propagator_name, max_points)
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
                state = self._kep(_cartesian(final))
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


def _default_state_file() -> str:
    """$GMCP_SESSION_FILE, else output/_session.json; an empty variable turns saving off."""
    return os.environ.get("GMCP_SESSION_FILE", os.path.join(PROJECT_DIR, "output", "_session.json"))


# Single instance shared across the whole server (singleton).
session = GmatSession(state_file=_default_state_file())
