# tests/test_compiler.py
"""Mission Spec -> GMAT script, without GMAT: reference scripts and one test per block."""
import copy
import os

import pytest

from core.compiler import compile_mission
from core.compiler.__main__ import compile_file, golden_pairs
from core.compiler.gmat_names import fmt, stop_condition
from core.spec import load_mission, spec_hash

GOLDEN = list(golden_pairs())

TLE_ISS = (
    "1 25544U 98067A   26001.50000000  .00016717  00000-0  10270-3 0  9005",
    "2 25544  51.6400 208.9163 0006317  69.9862  25.2906 15.49560000400000",
)

BASE = {
    "name": "Base",
    "spacecraft": [{
        "name": "Sat1",
        "state": {"type": "keplerian", "sma_km": 7000, "ecc": 0.001, "inc_deg": 28.5},
        "tanks": [{"name": "Tank1", "fuel_mass_kg": 10}],
        "thrusters": [{"name": "Thr1", "tank": "Tank1"}],
    }],
    "force_models": [{"name": "FM"}],
    "propagators": [{"name": "Prop", "force_model": "FM"}],
    "sequence": [
        {"type": "propagate", "propagator": "Prop", "spacecraft": ["Sat1"],
         "stop": {"type": "duration", "seconds": 600}},
    ],
}

PROP = BASE["sequence"][0]


def compiled(output_dir=None, **patch):
    data = copy.deepcopy(BASE)
    data.update(patch)
    return compile_mission(load_mission(data), output_dir=output_dir)


def script(**patch) -> str:
    return compiled(**patch).script


def sat(**patch):
    data = copy.deepcopy(BASE["spacecraft"][0])
    data.update(patch)
    return data


def burn(**patch):
    data = {"type": "finite_burn", "spacecraft": "Sat1", "thruster": "Thr1",
            "propagator": "Prop", "duration_s": 10}
    data.update(patch)
    return data


def target(achieve, **vary):
    return {"type": "target", "name": "DC",
            "body": [{"type": "impulsive_burn", "name": "B", "spacecraft": "Sat1",
                      "delta_v_km_s": [0, 0, 0]}],
            "vary": [{"burn": "B", **vary}], "achieve": achieve}


# --- Reference scripts and determinism --------------------------------------------

@pytest.mark.parametrize("spec, golden", GOLDEN, ids=lambda p: os.path.basename(p))
def test_examples_match_reference_scripts(spec, golden):
    with open(golden, encoding="utf-8") as f:
        assert compile_file(spec) == f.read(), "run: python -m core.compiler --update-golden"


def test_compilation_is_deterministic_and_carries_the_hash():
    a, b = compiled(), compiled()
    assert a.script == b.script
    assert f"% spec_hash: {spec_hash(load_mission(BASE))}" in a.script
    assert a.spec_hash == a.manifest["spec_hash"]


def test_mission_name_cannot_break_the_comment():
    assert "% Mission: Two lines ?" in script(name="Two\nlines \u2713")


def test_numbers_round_trip():
    assert fmt(600) == "600" and fmt(600.0) == "600.0" and fmt(1e-12) == "1e-12"
    assert float(fmt(0.1 + 0.2)) == 0.1 + 0.2
    with pytest.raises(TypeError):
        fmt(True)


# --- Spacecraft ---------------------------------------------------------------------

def test_keplerian_state_and_physical_properties():
    s = script(spacecraft=[sat(dry_mass_kg=12.5, cd=2.0)])
    for line in ("Sat1.Epoch = '01 Jan 2026 00:00:00.000';", "Sat1.DisplayStateType = Keplerian;",
                 "Sat1.SMA = 7000.0;", "Sat1.INC = 28.5;", "Sat1.DryMass = 12.5;", "Sat1.Cd = 2.0;",
                 "Sat1.SRPArea = 1.0;"):
        assert line in s
    assert "GMCP_TEME" not in s


def test_cartesian_state():
    s = script(spacecraft=[sat(state={"type": "cartesian", "position_km": [7000, 0, 0],
                                      "velocity_km_s": [0, 7.5, 0]})])
    assert "Sat1.CoordinateSystem = EarthMJ2000Eq;" in s
    assert "Sat1.DisplayStateType = Cartesian;" in s and "Sat1.VY = 7.5;" in s


def test_tle_state_goes_through_a_teme_frame():
    s = script(spacecraft=[sat(state={"type": "tle", "line1": TLE_ISS[0], "line2": TLE_ISS[1]})])
    assert "Create CoordinateSystem GMCP_TEME;" in s and "GMCP_TEME.Axes = TEME;" in s
    assert "Sat1.CoordinateSystem = GMCP_TEME;" in s
    assert "Sat1.Epoch = '01 Jan 2026 12:00:00.000';" in s


# --- Forces and propagators -----------------------------------------------------------

def test_point_mass_with_third_bodies():
    s = script(force_models=[{"name": "FM", "third_bodies": ["Moon"]}])
    assert "FM.PointMasses = {Earth, Luna};" in s and "PrimaryBodies" not in s


def test_harmonics_with_third_bodies():
    s = script(force_models=[{"name": "FM", "gravity": {"degree": 30, "order": 10,
                                                        "file": "EGM96"},
                              "third_bodies": ["Luna", "Sun"]}])
    for line in ("FM.PrimaryBodies = {Earth};", "FM.PointMasses = {Luna, Sun};",
                 "FM.GravityField.Earth.Degree = 30;", "FM.GravityField.Earth.Order = 10;",
                 "FM.GravityField.Earth.PotentialFile = 'EGM96.cof';"):
        assert line in s


def test_drag_alone_needs_earth_as_primary_body():
    s = script(force_models=[{"name": "FM", "drag": {"model": "JacchiaRoberts", "f107": 90,
                                                     "kp": 5}, "srp": True}])
    for line in ("FM.PrimaryBodies = {Earth};", "FM.GravityField.Earth.Degree = 0;",
                 "FM.Drag.AtmosphereModel = JacchiaRoberts;", "FM.Drag.F107 = 90.0;",
                 "FM.Drag.F107A = 150.0;", "FM.Drag.MagneticIndex = 5.0;", "FM.SRP = On;"):
        assert line in s
    assert "PotentialFile" not in s


def test_propagator_settings():
    s = script(propagators=[{"name": "Prop", "force_model": "FM", "integrator": "RungeKutta89",
                             "initial_step_s": 30, "max_step_s": 600}])
    for line in ("Prop.FM = FM;", "Prop.Type = RungeKutta89;", "Prop.InitialStepSize = 30.0;",
                 "Prop.MaxStep = 600.0;"):
        assert line in s
    assert "LowerError" not in s


def test_predictor_corrector_error_bounds_sit_below_the_accuracy():
    s = script(propagators=[{"name": "Prop", "force_model": "FM", "accuracy": 1e-10,
                             "integrator": "AdamsBashforthMoulton"}])
    assert "Prop.Accuracy = 1e-10;\nProp.MinStep" in s
    assert "Prop.LowerError = 1e-12;\nProp.TargetError = 1e-11;" in s


# --- Stopping conditions ---------------------------------------------------------------

@pytest.mark.parametrize("stop, expected", [
    ({"type": "duration", "seconds": 600}, "Sat1.ElapsedSecs = 600.0"),
    ({"type": "elapsed_days", "days": 2}, "Sat1.ElapsedDays = 2.0"),
    ({"type": "apsis", "apsis": "periapsis"}, "Sat1.Periapsis, Sat1.ElapsedDays = 60.0"),
    ({"type": "apsis", "apsis": "apoapsis", "spacecraft": "Sat2"},
     "Sat2.Apoapsis, Sat2.ElapsedDays = 60.0"),
    ({"type": "altitude", "altitude_km": 200}, "Sat1.Earth.Altitude = 200.0, Sat1.ElapsedDays = 60.0"),
    ({"type": "apsis", "apsis": "periapsis", "body": "Moon"},
     "Sat1.Luna.Periapsis, Sat1.ElapsedDays = 60.0"),
    ({"type": "parameter", "quantity": "latitude_deg", "value": 0, "spacecraft": "Sat2"},
     "Sat2.Earth.Latitude = 0.0, Sat2.ElapsedDays = 60.0"),
    ({"type": "parameter", "quantity": "radius_km@Luna", "value": 66000},
     "Sat1.Luna.RMAG = 66000.0, Sat1.ElapsedDays = 60.0"),
    ({"type": "parameter", "quantity": "fuel_kg@Tank1", "value": 1},
     "Sat1.Tank1.FuelMass = 1.0, Sat1.ElapsedDays = 60.0"),
    # GMAT's ModJulian is JD - 2430000: 01 Jan 2026 12:00 UTC is 31042.
    ({"type": "epoch", "epoch": "01 Jan 2026 18:00:00"},
     "Sat1.UTCModJulian = 31042.25, Sat1.ElapsedDays = 60.0"),
    ([{"type": "duration", "seconds": 600}, {"type": "apsis", "apsis": "apoapsis"},
      {"type": "parameter", "quantity": "ta_deg", "value": 90, "spacecraft": "Sat2"}],
     "Sat1.ElapsedSecs = 600.0, Sat1.Apoapsis, Sat2.Earth.TA = 90.0, Sat1.ElapsedDays = 60.0"),
    ([{"type": "duration", "seconds": 600}, {"type": "elapsed_days", "days": 1}],
     "Sat1.ElapsedSecs = 600.0, Sat1.ElapsedDays = 1.0"),
])
def test_stop_conditions(stop, expected):
    from core.spec.mission import Mission
    cmd = Mission.model_validate({**BASE, "spacecraft": [sat(), sat(name="Sat2", tanks=[],
                                                                    thrusters=[])],
                                  "sequence": [{**PROP, "spacecraft": ["Sat1", "Sat2"],
                                                "stop": stop}]}).sequence[0]
    assert stop_condition(cmd) == expected


def test_epoch_stop_keeps_the_millisecond():
    from core.compiler.gmat_names import gmat_mjd
    assert gmat_mjd("01 Jan 2026 00:00:00.000") == 31041.5
    # A double near 31041 resolves 0.3 microsecond.
    assert (gmat_mjd("01 Jan 2026 00:00:00.001") - 31041.5) * 86400 == pytest.approx(1e-3,
                                                                                      abs=1e-6)


def test_backward_propagation_negates_durations_and_the_guard():
    s = script(sequence=[{**PROP, "direction": "backward",
                          "stop": [{"type": "duration", "seconds": 600},
                                   {"type": "apsis", "apsis": "periapsis"}]}])
    assert ("Propagate BackProp Prop(Sat1) {Sat1.ElapsedSecs = -600.0, Sat1.Periapsis, "
            "Sat1.ElapsedDays = -60.0};") in s


def test_propagate_several_spacecraft_with_a_guard():
    s = script(spacecraft=[sat(), sat(name="Sat2", tanks=[], thrusters=[])],
               sequence=[{**PROP, "spacecraft": ["Sat1", "Sat2"], "max_days": 2,
                          "stop": {"type": "apsis", "apsis": "apoapsis"}}])
    assert "Propagate Prop(Sat1, Sat2) {Sat1.Apoapsis, Sat1.ElapsedDays = 2.0};" in s


# --- Finite burns -------------------------------------------------------------------------

def test_finite_burn_is_cut_when_the_tank_runs_dry():
    c = compiled(sequence=[burn(), burn(duration_s=2000), burn()])
    s = c.script
    mdot = 440 / (320 * 9.81)
    assert f"Propagate Prop(Sat1) {{Sat1.ElapsedSecs = {fmt(10 / mdot - 10)}}};" in s
    assert "% FiniteBurn3: tank 'Tank1' is already empty, burn skipped." in s
    assert "Create FiniteBurn FiniteBurn3" not in s and s.count("BeginFiniteBurn") == 2
    assert any("runs dry" in w for w in c.warnings)


def test_burning_tanks_may_go_negative_during_trial_steps():
    s = script(spacecraft=[sat(), sat(name="Sat2", tanks=[{"name": "Tank2", "fuel_mass_kg": 1}],
                                      thrusters=[])],
               sequence=[burn()])
    assert "Tank1.AllowNegativeFuelMass = true;" in s
    assert "Tank2.AllowNegativeFuelMass" not in s
    assert "Sat2.Tanks = {Tank2};" in s and "Sat2.Thrusters" not in s


def test_one_thruster_object_per_direction():
    s = script(sequence=[burn(), burn(direction="normal"), burn(direction=[0, 0, 2])])
    assert "Sat1.Thrusters = {GMCP_Thr1_1, GMCP_Thr1_2, GMCP_Thr1_3};" in s
    assert "GMCP_Thr1_3.ThrustDirection3 = 1.0;" in s
    assert "FiniteBurn2.Thrusters = {GMCP_Thr1_2};" in s
    assert "BeginFiniteBurn 'FiniteBurn1' FiniteBurn1(Sat1);" in s


def test_same_direction_reuses_the_thruster_object():
    s = script(sequence=[burn(), burn()])
    assert "Sat1.Thrusters = {GMCP_Thr1_1};" in s


# --- Targeting ------------------------------------------------------------------------------

def test_vary_bounds_are_always_written():
    s = script(sequence=[target([{"spacecraft": "Sat1", "quantity": "sma_km", "value": 8000}])])
    assert ("Vary DC(B.Element1 = 0.1, {Perturbation = 1e-05, Lower = -1e+30, Upper = 1e+30, "
            "MaxStep = 0.5});") in s
    s = script(sequence=[target([{"spacecraft": "Sat1", "quantity": "sma_km", "value": 8000}],
                                component=2, initial_km_s=0.5, lower_km_s=0, upper_km_s=1)])
    assert "Vary DC(B.Element2 = 0.5, {Perturbation = 1e-05, Lower = 0.0, Upper = 1.0," in s


@pytest.mark.parametrize("quantity, param", [
    ("apoapsis_radius_km", "Sat1.Earth.RadApo"), ("periapsis_radius_km", "Sat1.Earth.RadPer"),
    ("sma_km", "Sat1.Earth.SMA"), ("ecc", "Sat1.Earth.ECC"),
    ("period_sec", "Sat1.Earth.OrbitPeriod"), ("inc_deg", "Sat1.EarthMJ2000Eq.INC"),
])
def test_achieve_quantities(quantity, param):
    s = script(sequence=[target([{"spacecraft": "Sat1", "quantity": quantity, "value": 1}])])
    assert f"Achieve DC({param} = 1.0, {{Tolerance = " in s
    assert f"Report GMCP_Targets B.Element1 {param};" in s


def test_achieve_any_quantity_with_its_qualifier():
    s = script(sequence=[target([{"spacecraft": "Sat1", "quantity": "raan_deg@EarthFixed",
                                  "value": 10},
                                 {"spacecraft": "Sat1", "quantity": "radius_km@Luna",
                                  "value": 4e5}])])
    assert "Achieve DC(Sat1.EarthFixed.RAAN = 10.0, {Tolerance = 1e-05});" in s
    assert "Achieve DC(Sat1.Luna.RMAG = 400000.0, {Tolerance = 0.001});" in s
    assert "Variable" not in s


def test_altitude_goal_goes_through_a_variable():
    s = script(sequence=[target([{"spacecraft": "Sat1", "quantity": "sma_km", "value": 8000},
                                 {"spacecraft": "Sat1", "quantity": "periapsis_altitude_km",
                                  "value": 500, "tolerance": 0.01}])])
    assert "Create Variable GMCP_DC_Goal2;" in s and "GMCP_DC_Goal1" not in s
    # Computed before the Achieve in the body, and again for the report.
    assert s.count("GMCP_DC_Goal2 = Sat1.Earth.RadPer - 6378.1363;") == 2
    assert "Achieve DC(GMCP_DC_Goal2 = 500.0, {Tolerance = 0.01});" in s
    assert "Report GMCP_Targets B.Element1 Sat1.Earth.SMA GMCP_DC_Goal2;" in s


def test_target_body_order():
    t = target([{"spacecraft": "Sat1", "quantity": "apoapsis_radius_km", "value": 9000}])
    t["body"].append({**PROP, "stop": {"type": "apsis", "apsis": "apoapsis"}})
    lines = script(sequence=[t]).splitlines()
    start = lines.index("Target DC {SolveMode = Solve, ExitMode = SaveAndContinue};")
    assert [l.split()[0].rstrip(";") for l in lines[start:start + 6]] == [
        "Target", "Vary", "Maneuver", "Propagate", "Achieve", "EndTarget"]


# --- Outputs ----------------------------------------------------------------------------------

def test_report_skips_solver_iterations():
    s = script(outputs=[{"type": "report", "name": "R", "spacecraft": "Sat1",
                         "fields": ["epoch_utc", "altitude_km", "total_mass_kg"]}])
    assert "R.Filename = 'R.txt';" in s and "R.SolverIterations = None;" in s
    assert "R.Add = {Sat1.UTCGregorian, Sat1.Earth.Altitude, Sat1.TotalMass};" in s
    assert "R.Delimiter = ',';" in s and "R.WriteHeaders = true;" in s


def test_report_of_qualified_quantities():
    s = script(outputs=[{"type": "report", "name": "R", "spacecraft": "Sat1",
                         "fields": ["mjd_utc", "latitude_deg", "radius_km@Sun", "x_km@EarthFixed",
                                    "fuel_kg@Tank1", "periapsis_radius_km"]}])
    assert ("R.Add = {Sat1.UTCModJulian, Sat1.Earth.Latitude, Sat1.Sun.RMAG, "
            "Sat1.EarthFixed.X, Sat1.Tank1.FuelMass, Sat1.Earth.RadPer};") in s


def test_report_at_the_end_is_one_report_command():
    c = compiled(outputs=[{"type": "report", "name": "R", "spacecraft": "Sat1", "at": "end",
                           "fields": ["epoch_utc", "beta_angle_deg"]}])
    s = c.script
    assert "R.WriteHeaders = false;" in s and "R.Add" not in s
    assert s.endswith("Report R Sat1.UTCGregorian Sat1.Earth.BetaAngle;\n")
    assert c.manifest["files"][0]["header"] is False


def test_ephemeris():
    s = script(outputs=[{"type": "ephemeris", "name": "E", "spacecraft": "Sat1"},
                        {"type": "ephemeris", "name": "F", "spacecraft": "Sat1", "step_s": 30,
                         "file": "f.oem"}])
    for line in ("E.FileFormat = CCSDS-OEM;", "E.CoordinateSystem = EarthMJ2000Eq;",
                 "E.StepSize = IntegratorSteps;", "F.StepSize = 30.0;", "F.Filename = 'f.oem';"):
        assert line in s


def test_output_dir_is_prefixed():
    s = compiled(output_dir="C:\\jobs\\42\\",
                 outputs=[{"type": "report", "name": "R", "spacecraft": "Sat1"}]).script
    assert "R.Filename = 'C:/jobs/42/R.txt';" in s
    assert "GMCP_Final.Filename = 'C:/jobs/42/GMCP_final.txt';" in s
    with pytest.raises(ValueError, match="quote"):
        compiled(output_dir="/tmp/it's")


def test_ephemeris_is_off_until_the_first_propagation_after_a_burn():
    eph = [{"type": "ephemeris", "name": "E", "spacecraft": "Sat1", "step_s": 60},
           {"type": "ephemeris", "name": "EI", "spacecraft": "Sat1"}]
    t = target([{"spacecraft": "Sat1", "quantity": "apoapsis_radius_km", "value": 9000}])
    t["body"].append(PROP)
    s = script(sequence=[t, PROP], outputs=eph)
    body = s[s.index("Target DC"):s.index("EndTarget;")]
    assert "BeginMissionSequence;\n\nToggle E Off;\nTarget DC" in s
    # Each solver pass starts with the ephemeris off, as the first one did.
    assert "   Toggle E On;\n   Propagate" in body and "   Toggle E Off;\n   Achieve" in body
    assert "EndTarget;\nToggle E On;" in s
    assert "Toggle EI" not in s                       # integrator steps: no one-point issue
    s = script(sequence=[burn(), PROP], outputs=eph)
    assert "Toggle E Off;\nBeginFiniteBurn 'FiniteBurn1' FiniteBurn1(Sat1);\nToggle E On;" in s
    assert "Toggle" not in script(sequence=[PROP, target(
        [{"spacecraft": "Sat1", "quantity": "sma_km", "value": 8000}])], outputs=eph)


# --- Manifest -----------------------------------------------------------------------------------

def test_manifest_lists_every_file_and_its_columns():
    c = compiled(sequence=[PROP, target([{"spacecraft": "Sat1", "quantity": "ecc", "value": 0}])],
                 outputs=[{"type": "report", "name": "R", "spacecraft": "Sat1",
                           "fields": ["elapsed_s", "sma_km"]},
                          {"type": "ephemeris", "name": "E", "spacecraft": "Sat1"}])
    files = c.manifest["files"]
    assert [(f["kind"], f["file"]) for f in files] == [
        ("report", "R.txt"), ("ephemeris", "E.oem"), ("targets", "GMCP_targets.txt"),
        ("final", "GMCP_final.txt")]
    assert files[0]["columns"] == ["elapsed_s", "sma_km"]
    assert files[2]["rows"] == [{"target": "DC", "columns": ["vary:B.1", "achieve:0"],
                                 "achieve": [{"spacecraft": "Sat1", "quantity": "ecc",
                                              "value": 0.0, "tolerance": 1e-7}]}]
    final = files[3]["rows"][0]
    assert final["spacecraft"] == "Sat1" and final["columns"][0] == "epoch_utc"
    assert final["columns"][-1] == "fuel_kg@Tank1"
    assert "Create ReportFile GMCP_Targets;" in c.script


def test_no_targets_file_without_targets():
    c = compiled()
    assert "GMCP_Targets" not in c.script
    assert [f["kind"] for f in c.manifest["files"]] == ["final"]


# --- Central body ---------------------------------------------------------------------

def lunar_script(**patch) -> str:
    data = dict(
        central_body="Luna",
        spacecraft=[sat(state={"type": "keplerian", "sma_km": 1843.2, "ecc": 0.04,
                               "inc_deg": 90})],
        force_models=[{"name": "FM", "gravity": {"degree": 50, "file": "LP165P"},
                       "third_bodies": ["Earth", "Sun"],
                       "srp": True}])
    data.update(patch)
    return script(**data)


def test_lunar_frames_are_defined_and_used():
    s = lunar_script()
    for line in ("Create CoordinateSystem LunaMJ2000Eq;", "LunaMJ2000Eq.Origin = Luna;",
                 "LunaMJ2000Eq.Axes = MJ2000Eq;", "Create CoordinateSystem LunaFixed;",
                 "LunaFixed.Axes = BodyFixed;", "Sat1.CoordinateSystem = LunaMJ2000Eq;"):
        assert line in s
    # defined before the spacecraft that uses them
    assert s.index("Create CoordinateSystem LunaMJ2000Eq;") < s.index("Create Spacecraft")
    assert "Luna" not in script()


def test_lunar_force_model():
    s = lunar_script()
    for line in ("FM.CentralBody = Luna;", "FM.PrimaryBodies = {Luna};",
                 "FM.PointMasses = {Earth, Sun};", "FM.GravityField.Luna.Degree = 50;",
                 "FM.GravityField.Luna.Order = 50;",
                 "FM.GravityField.Luna.PotentialFile = 'LP165P.cof';", "FM.SRP = On;"):
        assert line in s
    assert "GravityField.Earth" not in s
    grail = lunar_script(force_models=[{"name": "FM", "gravity": {"degree": 100,
                                                                   "file": "GRGM900C"}}])
    assert "FM.GravityField.Luna.PotentialFile = 'grgm900c.cof';" in grail


def test_lunar_point_mass_is_the_moon():
    s = lunar_script(force_models=[{"name": "FM", "third_bodies": ["Earth"]}])
    assert "FM.CentralBody = Luna;" in s and "FM.PointMasses = {Luna, Earth};" in s
    assert "PrimaryBodies" not in s


def test_lunar_burns_and_ephemerides_use_the_lunar_frame():
    s = lunar_script(
        sequence=[PROP, {"type": "impulsive_burn", "name": "In", "spacecraft": "Sat1",
                         "frame": "Inertial", "delta_v_km_s": [0.01, 0, 0]},
                  {"type": "impulsive_burn", "name": "Loc", "spacecraft": "Sat1",
                   "delta_v_km_s": [0.01, 0, 0]}],
        outputs=[{"type": "ephemeris", "name": "Oem", "spacecraft": "Sat1"}])
    assert "In.CoordinateSystem = LunaMJ2000Eq;" in s
    assert "Loc.Origin = Luna;" in s and "Loc.Axes = VNB;" in s
    assert "Oem.CoordinateSystem = LunaMJ2000Eq;" in s
    assert "EarthMJ2000Eq" not in s and "Origin = Earth" not in s


def test_lunar_finite_burn_thruster_is_centered_on_the_moon():
    s = lunar_script(sequence=[PROP, burn()])
    assert ".Origin = Luna;" in s and ".Origin = Earth;" not in s


def test_lunar_parameters_and_stops_are_relative_to_the_moon():
    outputs = [{"type": "report", "name": "R", "spacecraft": "Sat1",
                "fields": ["sma_km", "inc_deg", "radius_km@Earth", "inc_deg@LunaFixed"]}]
    s = lunar_script(outputs=outputs, sequence=[
        {"type": "propagate", "propagator": "Prop", "spacecraft": ["Sat1"],
         "stop": [{"type": "apsis", "apsis": "periapsis"},
                  {"type": "apsis", "apsis": "apoapsis", "body": "Earth"},
                  {"type": "altitude", "altitude_km": 100}]}])
    assert ("R.Add = {Sat1.Luna.SMA, Sat1.LunaMJ2000Eq.INC, Sat1.Earth.RMAG, "
            "Sat1.LunaFixed.INC};") in s
    # GMAT's bare Periapsis is the Earth's: around the Moon it has to be named.
    assert "Sat1.Luna.Periapsis, Sat1.Apoapsis, Sat1.Luna.Altitude = 100" in s
    assert "Sat1.Luna.TA" in s and "Sat1.LunaMJ2000Eq.X" in s


def test_lunar_altitude_targets_use_the_lunar_radius():
    goal = {"spacecraft": "Sat1", "quantity": "periapsis_altitude_km", "value": 30}
    s = lunar_script(sequence=[target([goal])])
    assert "Sat1.Luna.RadPer - 1738.2" in s and "Earth.RadPer" not in s
    assert "Sat1.Earth.RadPer - 6378.1363" in script(sequence=[target([goal])])
