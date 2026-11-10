# gmat-mcp

MCP (Model Context Protocol) server that lets an AI assistant drive GMAT (General
Mission Analysis Tool, NASA) to build and analyze space missions in conversation. The
tools build a declarative Mission Spec; every state they return comes from that mission,
compiled to a GMAT script and run in an isolated worker process.

![LEO to GEO Hohmann transfer, 3D view](docs/hohmann_leo_geo_3d.png)

- **Missions**: spacecraft (Keplerian, Cartesian or TLE), force models (Jn harmonics, third
  bodies, drag, SRP), impulsive and finite burns, GMAT differential-corrector targeting,
  about 50 GMAT quantities usable as outputs, stop conditions or targets.
- **Two central bodies**: Earth and Moon (LP165P / GRGM900C gravity). A 91-day lunar
  frozen orbit (LRO-like) agrees with JPL Horizons to 0.7 km.
- **Long runs**: a run that outlasts the client's timeout keeps going in the background;
  the session is saved to disk.
- **Plots and exports**: interactive 3D trajectory, orbital elements, ground track, GMAT
  script and Python export.

**Status**: alpha (0.1.0). Developed and tested on Windows 10 with GMAT R2026a; a Linux
worker is available through Docker. GMAT is not included: install it separately.

## Example
Without any MCP client, a complete mission (LEO to GEO Hohmann with GMAT targeting) runs from
the command line:
```
python -m core.runner core/spec/examples/hohmann_leo_geo_target.json --job-dir jobs/h1
```
Through an MCP client, the same mission is built by conversation, for instance: *"Create a
400 km circular orbit, plan a Hohmann transfer to GEO, apply both burns with the
differential corrector and show me the 3D trajectory."*

## Requirements
- **GMAT** installed (tested with R2026a), with its shipped data: gravity
  coefficients (`data/gravity/earth/`, and `data/gravity/luna/` for lunar
  missions), DE421 ephemerides (`data/planetary_ephem/`) and atmosphere models
  (`data/atmosphere/earth/`) — needed for spherical harmonics, third bodies
  and drag.
- **Python 3.10+** compatible with the GMAT binding (see `bin/gmatpy/` in your
  GMAT installation).
- **Python dependencies**: `pip install -r requirements.txt` in the venv
  (`mcp`, `matplotlib`, `plotly`, `numpy`, `sgp4`).
- **Local install files** (not versioned, machine-specific — see `.gitignore`):
  `load_gmat.py` and `api_startup_file.txt`, which point to the GMAT install
  path. Generate them locally during setup.

## Setup

1. **Virtual environment** (Python version compatible with your GMAT `bin/gmatpy/`):
   ```
   python -m venv gmat-mcp-env
   gmat-mcp-env\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. **GMAT API startup file** — once per GMAT install, from the GMAT `api/` folder:
   ```
   cd <GMAT>\api
   python BuildApiStartupFile.py
   ```
   This writes `bin/api_startup_file.txt`.
3. **Local loader** — copy the template, then either edit the default path or
   set the `GMAT_INSTALL` environment variable to your GMAT folder:
   ```
   copy load_gmat.example.py load_gmat.py
   ```
4. **Check**: `gmat-mcp-env\Scripts\python.exe test_import.py` must print
   `GMAT loaded successfully`.
5. **Claude Desktop** — add to `claude_desktop_config.json`:
   ```json
   {
     "mcpServers": {
       "gmat-mcp": {
         "command": "C:/path/to/GMAT-MCP/gmat-mcp-env/Scripts/python.exe",
         "args": ["C:/path/to/GMAT-MCP/server.py"],
         "env": {"GMAT_INSTALL": "C:/GMAT"}
       }
     }
   }
   ```

## Tests
```
gmat-mcp-env\Scripts\python.exe -m pip install pytest
gmat-mcp-env\Scripts\python.exe -m pytest              # all tests
gmat-mcp-env\Scripts\python.exe -m pytest -m "not gmat" # pure-Python only
```
Tests marked `gmat` need a working GMAT install; GMAT always runs in a worker
process, so a crash fails one run, not the test session.


## Linux worker (Docker)
`docker/worker/` builds a headless GMAT R2026a image (Ubuntu 24.04, Python 3.12,
~720 MB: GUI libraries, MATLAB/OpenFrames plugins, docs and samples are left
out). Its entry point is `core/runner/worker.py`, which runs `/job/mission.script`
from a mounted job folder. Build it from the repository root:
```
docker build -t gmat-worker -f docker/worker/Dockerfile .
python -m core.runner core/spec/examples/hohmann_leo_geo_target.json --job-dir jobs/h1 --backend docker
```
Checked against the Windows install on the same scripts: identical to ~1e-9
(relative), about 3 s per cold job.

## Structure
- `core/spec/` — Mission Spec v1 (Pydantic): the declarative mission description
  the engine runs; `central_body` (`Earth` by default, or `Luna`) is the body the whole
  mission orbits (elements, gravity field, default frames, altitudes and burn frames); JSON schema in `core/spec/schema.json` (regenerate with
  `python -m core.spec.schema`), reference missions in `core/spec/examples/`; the
  quantities it can report, stop on or target, and the GMAT parameter behind each, are
  in `core/spec/quantities.py`
- `core/astro/` — pure astrodynamics, no GMAT import: time scales and sub-satellite point
  (`timescales`), element conversions and time to apsis or node (`elements`), Hohmann,
  bi-elliptic, plane change, escape velocity and Lambert (`transfers`), Tsiolkovsky
  (`propulsion`), orbit sanity checks (`checks`), body constants (`bodies`), TLE (`tle`);
  the analytic MCP tools are thin wrappers around it
- `core/compiler/` — Mission Spec → GMAT `.script` (pure, deterministic): `python -m core.compiler
  spec.json -o mission.script`; reference scripts in `tests/golden/` (regenerate with
  `python -m core.compiler --update-golden`)
- `core/runner/` — runs a compiled mission in an isolated worker process, `local` (child
  process) or `docker` (`GMCP_BACKEND`), with a timeout and a memory limit (not enforced by
  the local backend on Windows); status `ok`, `failed`, `timeout` or `crashed`:
  `python -m core.runner spec.json --job-dir <new folder>`
- `core/results/` — typed results read from a job folder through the compiler's manifest
  (final states, targets and their convergence, reports, OEM ephemerides)
- `gmat_session.py` — the MCP session: builds a Mission Spec tool call by tool call and
  runs it with `core.runner` (never imports GMAT itself); runs are cached by spec hash and
  their job folders kept in `output/_jobs/` (`GMCP_JOBS_DIR`)
- `server.py` — MCP server entry point (stdio)
- `tools/` — MCP tool definitions

## Python dependencies
Installed in the `gmat-mcp-env` venv: `mcp`, `matplotlib`, `plotly`, `numpy`,
and `sgp4` (TLE import). Reinstall if needed:
`gmat-mcp-env\Scripts\python.exe -m pip install -r requirements.txt`.

## Available tools (38)
- **Session**: `set_mission` (name, output folder and `central_body`: Earth or Luna),
  `get_mission_info`, `reset_session`, `get_job_status` (the latest GMAT runs)
- **Mission Spec**: `get_mission_spec` (the session as a spec), `run_mission` (runs a
  complete spec on its own)
- **Spacecraft**: `create_spacecraft` (Keplerian *or* Cartesian state),
  `get_spacecraft_state`, `list_spacecraft`,
  `create_spacecraft_from_tle`, `parse_tle`
- **Propagation**: `create_propagator` (point-mass by default; optional Jn
  harmonics, Sun/Moon/planet third bodies, drag, SRP; seven integrators), `propagate`
  (for a duration, until a quantity crosses a value, the next apsis or an epoch,
  forward or backward)
- **Maneuvers**: `apply_impulsive_burn`, `create_thruster`,
  `apply_finite_burn` (GMAT finite burn), `target_maneuver` (GMAT differential
  corrector, Target/Vary/Achieve, on any numeric quantity)
- **GMAT quantities**: `list_parameters` (about 50 quantities: elements, time scales,
  latitude/longitude, beta angle, C3, distance to a body, fuel per tank...),
  `get_parameters` (their values at the end of the mission, computed by GMAT)
- **Analysis / viz**: `plot_trajectory_3d`, `plot_orbital_elements`,
  `plot_ground_track` (PNG shown in the chat; `GMCP_PLOT_IMAGES=0` returns the JSON summary
  only, for models without image input), `export_data`, `get_report`
- **Export**: `export_script` (GMAT `.script`), `export_python`
- **Analytic calculations**: `suggest_hohmann_transfer`,
  `suggest_bielliptic_transfer`, `combined_plane_change`, `solve_lambert`,
  `time_to_apsis`, `convert_time`, `keplerian_to_equinoctial`,
  `equinoctial_to_keplerian`, `tsiolkovsky`, `calculate_escape_velocity`,
  `validate_orbit`, `get_gravitational_parameters`

## Known limitations
- **One central body per mission**: Earth (default) or Luna, chosen with `central_body`
  (`set_mission` tool, or the field of a spec given to `run_mission`). Around the Moon the
  gravity models are `LP165P` (degree up to 165) and `GRGM900C` (GRAIL, up to 360), to be
  named in `gravity_file` for any field (degree >= 2): the tool does not pick one;
  the Earth and Sun go in `third_bodies`. There is no drag, TLE, TEME frame or ground track
  around the Moon, and the analytic tools (Hohmann, Lambert, `validate_orbit`...) stay
  Earth-based. An Earth-to-Moon transfer in a single mission is not supported yet.
- **Each command runs alone**: `propagate`, the burns and `target_maneuver` run on a copy of
  the mission that starts from the final state already known, so a command costs what it flies,
  not what was flown before; so do `get_spacecraft_state`, `time_to_apsis` and `get_parameters`.
  The whole mission is replayed (once, then cached) for what needs its history: plots,
  `export_data`, `get_report`, the ground track. A command restarts from an epoch written to the
  millisecond, so after an event stop (apsis, quantity) the state can differ from a one-run
  replay by under a metre (at most ~4 m in low orbit); whole-second durations agree to the
  millimetre. A mission that measures `elapsed_s` or has an empty tank is replayed whole.
- **`max_days`** (60 days by default) only bounds the stops that may never happen (apsis,
  quantity crossing). `stop_epoch` reaches its date whatever it is, and a `duration_sec` given
  with an event stop is the horizon. A bound that cuts a propagation leads the answer with
  `stop_met: false` and `stop_reason: "max_days"`, and adds a `warning`. Every `propagate`
  continues from the current state. `duration_sec` is the time flown by the call, and
  `elapsed_total_sec` the total since the spacecraft's creation.
- **Starting over**: calling `create_spacecraft` or `create_propagator` again with the same
  values returns the existing object. `replace=True` recreates it, removes the commands that
  flew the spacecraft, and the spacecraft starts again from its creation state.
  `reset_session` empties everything. `propagate` accepts a spacecraft's name for its only
  propagator (`Prop_<name>` by default).
- **Long simulations**: MCP clients give up on a tool call after about 60 s (that limit is
  the client's, or the bridge to your computer's: the server cannot raise it). A run still
  going after 45 s (`GMCP_WAIT_S`) keeps running in the background, up to 15 min
  (`GMCP_RUN_TIMEOUT_S`), and the call returns `{"status": "running", "retry_same_call": true}`
  (a normal answer, not an error). Repeating exactly the same call joins that run and returns
  its result; `get_job_status` tells whether it is still
  running. Only one run goes at a time. For weeks around the Moon, propagate in shorter
  steps or with a lower gravity degree. A harness whose client waits longer (an agent
  benchmark, for instance) can raise `GMCP_WAIT_S`, e.g. to 600, so that calls simply wait.
- **Saved session**: the mission being built is written to `output/_session.json` after
  each change and reloaded when the server starts, so a server restarted by its client finds
  its spacecraft again (`get_mission_info` then says `restored_from_disk`).
  `GMCP_SESSION_FILE` changes the path; set it empty to turn saving off. Computed results
  are not saved: the next call replays the mission. Two servers that share one `output/`
  folder read each other's session: give each one its own `GMCP_SESSION_FILE`, or an empty
  one, as an agent benchmark should.
- **`target_maneuver`** measures the goal right after the burn. A periapsis-radius goal
  from below is ill-posed (past circularization the current point becomes the
  periapsis): target `sma_km` or `ecc` to circularize.
- **State history** (plots, `export_data`, ground track): one sample per integrator
  step, at most `step_size_sec` apart; no extra sample right after an impulsive burn.
- **Drag / SRP**: constant solar and geomagnetic flux (F10.7 = 150), with no
  date dependence and no space-weather files.
- A TLE provides *mean* elements: the osculating SMA read back can differ by
  ~10 km from the TLE's, which is expected.

## License
MIT — see [LICENSE](LICENSE).
