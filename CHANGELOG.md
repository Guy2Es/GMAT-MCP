# Changelog

## 0.2.0
Fixes for the traps found by replaying benchmark episodes.
- `propagate`: the `max_days` default goes from 30 to 60 days. A `duration_sec` given with an
  event stop is the horizon, and the bound no longer cuts it. The answer starts with `stop_met` and
  `stop_reason`: when the bound ends the flight, `stop_met` is false and `stop_reason` is
  `"max_days"`. It also gives `elapsed_total_sec` (since creation), `initial_epoch` and the
  propagator used. `duration_sec` stays the time flown by the call.
- A run still going after ~45 s returns `{"status": "running", "retry_same_call": true}`. This
  is a normal answer, not an error.
- `GMCP_PLOT_IMAGES=0`: the `plot_*` tools return their JSON summary only, for models or
  providers without image input. The PNG is still written.
- `propagate` and the other propagator tools accept a spacecraft's name for its only
  propagator. An unknown name suggests the closest one.
- `create_propagator` takes `propagator_name`. When `create_spacecraft` or
  `create_propagator` is called twice with the same values, the call returns the existing
  object (`reused`). `replace=True` recreates the object and removes the commands that flew
  the spacecraft.
- Around Luna, a gravity field (degree >= 2) needs an explicit `gravity_file` (`GRGM900C` or
  `LP165P`). The tool no longer picks LP165P silently.
- `epoch` is accepted for `epoch_utc`. `set_mission` falls back to the default folder when
  `base_path` cannot be written. `run_mission` and `create_spacecraft` show call examples.

## 0.1.0
- Declarative Mission Spec (Pydantic) compiled to GMAT scripts and run in an isolated worker (local or Docker).
- 38 MCP tools: spacecraft, propagation (Jn harmonics, third bodies, drag, SRP), impulsive and finite burns, GMAT differential-corrector targeting, about 50 GMAT quantities, event stops, plots, exports, analytic calculations.
- Central body Earth or Luna (LP165P / GRGM900C gravity).
- Long runs continue in the background; the mission being built is saved to disk; each command only flies what it adds.
