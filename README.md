# gmat-mcp

⚠️ Note: This project is currently under development.

MCP (Model Context Protocol) server that lets Claude drive GMAT (General Mission
Analysis Tool, NASA) to build and analyze space missions. The tools build a
declarative Mission Spec; every state they return comes from that mission,
compiled to a GMAT script and run in an isolated worker process.



## Requirements
- **GMAT** installed (tested with R2026a), with its shipped data: gravity
  coefficients (`data/gravity/earth/`), DE421 ephemerides
  (`data/planetary_ephem/`) and atmosphere models (`data/atmosphere/earth/`) —
  needed for spherical harmonics, third bodies and drag.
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
  the engine runs; JSON schema in `core/spec/schema.json` (regenerate with
  `python -m core.spec.schema`), reference missions in `core/spec/examples/`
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

## Available tools (35)
- **Session**: `set_mission`, `get_mission_info`, `reset_session`
- **Mission Spec**: `get_mission_spec` (the session as a spec), `run_mission` (runs a
  complete spec on its own)
- **Spacecraft**: `create_spacecraft` (Keplerian *or* Cartesian state),
  `get_spacecraft_state`, `list_spacecraft`,
  `create_spacecraft_from_tle`, `parse_tle`
- **Propagation**: `create_propagator` (point-mass by default; optional Jn
  harmonics, Moon/Sun third bodies, drag, SRP), `propagate`
- **Maneuvers**: `apply_impulsive_burn`, `create_thruster`,
  `apply_finite_burn` (GMAT finite burn), `target_maneuver` (GMAT differential
  corrector, Target/Vary/Achieve)
- **Analysis / viz**: `plot_trajectory_3d`, `plot_orbital_elements`,
  `plot_ground_track`, `export_data`, `get_report`
- **Export**: `export_script` (GMAT `.script`), `export_python`
- **Analytic calculations**: `suggest_hohmann_transfer`,
  `suggest_bielliptic_transfer`, `combined_plane_change`, `solve_lambert`,
  `time_to_apsis`, `convert_time`, `keplerian_to_equinoctial`,
  `equinoctial_to_keplerian`, `tsiolkovsky`, `calculate_escape_velocity`,
  `validate_orbit`, `get_gravitational_parameters`

## Known limitations
- **Every call replays the mission**: a tool that returns a state compiles the whole
  mission and runs it from the start in a new worker (about 1 s for a short LEO mission,
  more for long propagations). Identical missions are cached in memory.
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
