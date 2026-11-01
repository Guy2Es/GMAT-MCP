# core/compiler/compile.py
"""
Mission Spec -> GMAT .script. A pure, deterministic function: the same spec
always gives the same text (no timestamp), so scripts can be compared with
reference files and cached by spec hash.

Besides the outputs the spec asks for, every script writes two internal
files the result parsers rely on, whatever runs it (API, GmatConsole, GUI):
  GMCP_final.txt    one row per spacecraft at the end of the sequence;
  GMCP_targets.txt  after each Target, the converged controls and the
                    values reached (only when the mission targets).
Their columns are listed in the manifest, they carry no header.
"""
from dataclasses import dataclass, field

from core.spec import check, fuel_plan, spec_hash
from core.spec.common import RESERVED_PREFIX
from core.spec.mission import Mission, iter_commands
from core.spec.quantities import parse_quantity
from .gmat_names import FINAL_FIELDS, UNBOUNDED, fmt, parameter, stop_condition

COMPILER_VERSION = "2"

TEME_CS = f"{RESERVED_PREFIX}TEME"
FINAL_REPORT = f"{RESERVED_PREFIX}Final"
FINAL_FILE = f"{RESERVED_PREFIX}final.txt"
TARGETS_REPORT = f"{RESERVED_PREFIX}Targets"
TARGETS_FILE = f"{RESERVED_PREFIX}targets.txt"


@dataclass
class CompiledMission:
    script: str
    spec_hash: str
    manifest: dict
    warnings: list = field(default_factory=list)
    fuel_plan: list = field(default_factory=list)


def _comment(text: str) -> str:
    """One-line, ASCII-only text for a % comment."""
    return " ".join(text.split()).encode("ascii", "replace").decode("ascii")


class _Compiler:
    def __init__(self, mission: Mission, output_dir):
        self.m = mission
        self.central = mission.central_body
        self.inertial = f"{self.central}MJ2000Eq"
        self.out = []
        if output_dir is not None:
            output_dir = str(output_dir).replace("\\", "/").rstrip("/")
            if "'" in output_dir:
                raise ValueError(f"output_dir cannot contain a quote: {output_dir!r}")
        self.output_dir = output_dir
        self.plan = {e["path"]: e for e in fuel_plan(mission)}
        # (spacecraft, thruster, direction) -> GMAT thruster object, in order of use.
        self.thrusters = {}
        self.burning = set()   # (spacecraft, tank) of the burns that fire
        for path, cmd in iter_commands(mission.sequence):
            if cmd.type != "finite_burn":
                continue
            if self.plan[path]["effective_s"] > 0:
                self.burning.add((cmd.spacecraft, self.plan[path]["tank"]))
                key = (cmd.spacecraft, cmd.thruster, cmd.direction_vnb)
                if key not in self.thrusters:
                    n = sum(1 for k in self.thrusters if k[:2] == key[:2]) + 1
                    self.thrusters[key] = f"{RESERVED_PREFIX}{cmd.thruster}_{n}"
        self.targets = [c for c in mission.sequence if c.type == "target"]
        self.toggle_on = self._late_ephemerides()
        self.goal_vars = {}   # (target name, achieve index) -> variable
        self.manifest = {"spec_hash": spec_hash(mission), "compiler": COMPILER_VERSION,
                         "files": []}

    def _late_ephemerides(self) -> dict:
        """
        A fixed-step ephemeris whose spacecraft maneuvers before it first
        propagates gets a one-point segment, which GMAT refuses ("not enough
        data"): it is toggled off at the start and on right before that first
        propagation. Returns {command path: [ephemeris names to switch on]}.
        """
        late = {}
        for out in self.m.outputs:
            if out.type != "ephemeris" or out.step_s is None:
                continue
            maneuvered = False
            for path, cmd in iter_commands(self.m.sequence):
                if cmd.type == "impulsive_burn" and cmd.spacecraft == out.spacecraft:
                    maneuvered = True
                elif (cmd.type == "propagate" and out.spacecraft in cmd.spacecraft) or (
                        cmd.type == "finite_burn" and cmd.spacecraft == out.spacecraft
                        and self.plan[path]["effective_s"] > 0):
                    # BeginFiniteBurn starts a segment too, before its propagation.
                    if maneuvered or cmd.type == "finite_burn":
                        late.setdefault(path, []).append(out.name)
                    break
        return late

    def add(self, *lines):
        self.out.extend(lines)

    def path(self, filename: str) -> str:
        return filename if self.output_dir is None else f"{self.output_dir}/{filename}"

    # --- Resources ----------------------------------------------------------------

    def header(self):
        m = self.m
        self.add("% GMAT script compiled by gmat-mcp from a Mission Spec: edit the spec, not this file.",
                 f"% Mission: {_comment(m.name)}",
                 f"% spec_version: {m.spec_version}, compiler: {COMPILER_VERSION}",
                 f"% spec_hash: {self.manifest['spec_hash']}", "")

    def frames(self):
        """The central body's coordinate systems: GMAT only has the Earth's built in."""
        if self.central == "Luna":
            self.add("Create CoordinateSystem LunaMJ2000Eq;", "LunaMJ2000Eq.Origin = Luna;",
                     "LunaMJ2000Eq.Axes = MJ2000Eq;", "",
                     "Create CoordinateSystem LunaFixed;", "LunaFixed.Origin = Luna;",
                     "LunaFixed.Axes = BodyFixed;", "")

    def spacecraft(self):
        if any(self.state(sc).get("frame") == "TEME" for sc in self.m.spacecraft):
            self.add(f"Create CoordinateSystem {TEME_CS};",
                     f"{TEME_CS}.Origin = Earth;", f"{TEME_CS}.Axes = TEME;", "")
        for sc in self.m.spacecraft:
            n, st = sc.name, self.state(sc)
            self.add(f"Create Spacecraft {n};", f"{n}.DateFormat = UTCGregorian;",
                     f"{n}.Epoch = '{st['epoch']}';")
            if st["type"] == "keplerian":
                self.add(f"{n}.CoordinateSystem = {self.inertial};",
                         f"{n}.DisplayStateType = Keplerian;",
                         f"{n}.SMA = {fmt(st['sma_km'])};", f"{n}.ECC = {fmt(st['ecc'])};",
                         f"{n}.INC = {fmt(st['inc_deg'])};", f"{n}.RAAN = {fmt(st['raan_deg'])};",
                         f"{n}.AOP = {fmt(st['aop_deg'])};", f"{n}.TA = {fmt(st['ta_deg'])};")
            else:
                cs = TEME_CS if st["frame"] == "TEME" else st["frame"]
                self.add(f"{n}.CoordinateSystem = {cs};", f"{n}.DisplayStateType = Cartesian;")
                for axis, v in zip(("X", "Y", "Z"), st["position_km"]):
                    self.add(f"{n}.{axis} = {fmt(v)};")
                for axis, v in zip(("VX", "VY", "VZ"), st["velocity_km_s"]):
                    self.add(f"{n}.{axis} = {fmt(v)};")
            self.add(f"{n}.DryMass = {fmt(sc.dry_mass_kg)};", f"{n}.Cd = {fmt(sc.cd)};",
                     f"{n}.DragArea = {fmt(sc.drag_area_m2)};", f"{n}.Cr = {fmt(sc.cr)};",
                     f"{n}.SRPArea = {fmt(sc.srp_area_m2)};", "")
            self.hardware(sc)

    def state(self, sc) -> dict:
        return sc.resolve_state(self.m.epoch, self.central)

    def hardware(self, sc):
        n = sc.name
        for tank in sc.tanks:
            self.add(f"Create ChemicalTank {tank.name};",
                     f"{tank.name}.FuelMass = {fmt(tank.fuel_mass_kg)};")
            # The integrator tries steps past the end of a burn before it
            # settles on the stop: GMAT aborts the run as soon as such a trial
            # state has a negative fuel mass. fuel_plan already stops every
            # burn at zero fuel, so the final mass is never negative.
            if (n, tank.name) in self.burning:
                self.add(f"{tank.name}.AllowNegativeFuelMass = true;")
        used = [(key, obj) for key, obj in self.thrusters.items() if key[0] == n]
        for (_, thr_name, (d1, d2, d3)), obj in used:
            thr = sc.thruster(thr_name)
            self.add(f"Create ChemicalThruster {obj};", f"{obj}.C1 = {fmt(thr.thrust_n)};",
                     f"{obj}.K1 = {fmt(thr.isp_s)};", f"{obj}.DecrementMass = true;",
                     f"{obj}.Tank = {{{thr.tank}}};", f"{obj}.CoordinateSystem = Local;",
                     f"{obj}.Origin = {self.central};", f"{obj}.Axes = VNB;",
                     f"{obj}.ThrustDirection1 = {fmt(d1)};", f"{obj}.ThrustDirection2 = {fmt(d2)};",
                     f"{obj}.ThrustDirection3 = {fmt(d3)};")
        if sc.tanks:
            self.add(f"{n}.Tanks = {{{', '.join(t.name for t in sc.tanks)}}};")
        if used:
            self.add(f"{n}.Thrusters = {{{', '.join(obj for _, obj in used)}}};")
        if sc.tanks or used:
            self.add("")

    def force_models(self):
        for fm in self.m.force_models:
            n, g, body = fm.name, fm.gravity, self.central
            self.add(f"Create ForceModel {n};", f"{n}.CentralBody = {body};")
            # Harmonics and drag hang off the central body as a primary body (GMAT
            # rejects them otherwise); a primary body of degree 0 is a point mass.
            if g.degree > 0 or fm.drag:
                self.add(f"{n}.PrimaryBodies = {{{body}}};")
                if fm.third_bodies:
                    self.add(f"{n}.PointMasses = {{{', '.join(fm.third_bodies)}}};")
                self.add(f"{n}.GravityField.{body}.Degree = {g.degree};",
                         f"{n}.GravityField.{body}.Order = {g.effective_order};")
                if g.degree > 0:
                    self.add(f"{n}.GravityField.{body}.PotentialFile = "
                             f"'{g.potential_file(body)}';")
            else:
                self.add(f"{n}.PointMasses = {{{', '.join([body, *fm.third_bodies])}}};")
            if fm.drag:
                d = fm.drag
                self.add(f"{n}.Drag.AtmosphereModel = {d.model};",
                         f"{n}.Drag.HistoricWeatherSource = 'ConstantFluxAndGeoMag';",
                         f"{n}.Drag.PredictedWeatherSource = 'ConstantFluxAndGeoMag';",
                         f"{n}.Drag.F107 = {fmt(d.f107)};", f"{n}.Drag.F107A = {fmt(d.f107a)};",
                         f"{n}.Drag.MagneticIndex = {fmt(d.kp)};")
            if fm.srp:
                self.add(f"{n}.SRP = On;")
            self.add("")

    def propagators(self):
        for p in self.m.propagators:
            n = p.name
            self.add(f"Create Propagator {n};", f"{n}.FM = {p.force_model};",
                     f"{n}.Type = {p.integrator};", f"{n}.InitialStepSize = {fmt(p.initial_step_s)};",
                     f"{n}.Accuracy = {fmt(p.accuracy)};", f"{n}.MinStep = {fmt(p.min_step_s)};",
                     f"{n}.MaxStep = {fmt(p.max_step_s)};")
            if p.integrator == "AdamsBashforthMoulton":
                # A predictor-corrector needs LowerError < TargetError < Accuracy.
                lower, target = (float(f"{p.accuracy / k:.15g}") for k in (100, 10))
                self.add(f"{n}.LowerError = {fmt(lower)};", f"{n}.TargetError = {fmt(target)};")
            self.add("")

    def burns(self):
        for path, cmd in iter_commands(self.m.sequence):
            if cmd.type == "impulsive_burn":
                n = cmd.name
                self.add(f"Create ImpulsiveBurn {n};")
                if cmd.frame == "Inertial":
                    self.add(f"{n}.CoordinateSystem = {self.inertial};")
                else:
                    self.add(f"{n}.CoordinateSystem = Local;", f"{n}.Origin = {self.central};",
                             f"{n}.Axes = {cmd.frame};")
                for k, dv in enumerate(cmd.delta_v_km_s, 1):
                    self.add(f"{n}.Element{k} = {fmt(dv)};")
                self.add("")
            elif cmd.type == "finite_burn" and self.plan[path]["effective_s"] > 0:
                obj = self.thrusters[(cmd.spacecraft, cmd.thruster, cmd.direction_vnb)]
                self.add(f"Create FiniteBurn {cmd.name};", f"{cmd.name}.Thrusters = {{{obj}}};", "")

    def solvers(self):
        for t in self.targets:
            self.add(f"Create DifferentialCorrector {t.name};",
                     f"{t.name}.MaximumIterations = {t.max_iterations};",
                     f"{t.name}.DerivativeMethod = ForwardDifference;",
                     # Its progress file goes to GMAT's output folder otherwise.
                     f"{t.name}.ReportFile = '{self.path(f'{RESERVED_PREFIX}{t.name}.data')}';", "")
            for i, goal in enumerate(t.achieve):
                if parse_quantity(goal.quantity, self.central).quantity.derived:
                    var = f"{RESERVED_PREFIX}{t.name}_Goal{i + 1}"
                    self.goal_vars[(t.name, i)] = var
                    self.add(f"Create Variable {var};")
        if self.goal_vars:
            self.add("")

    def report_file(self, name, filename, params=None, headers=True):
        self.add(f"Create ReportFile {name};", f"{name}.Filename = '{self.path(filename)}';",
                 f"{name}.SolverIterations = None;", f"{name}.Precision = 16;",
                 f"{name}.WriteHeaders = {'true' if headers else 'false'};",
                 f"{name}.FixedWidth = false;", f"{name}.Delimiter = ',';",
                 f"{name}.LeftJustify = On;", f"{name}.ZeroFill = Off;")
        if params:
            self.add(f"{name}.Add = {{{', '.join(params)}}};")
        self.add("")

    def outputs(self):
        for out in self.m.outputs:
            if out.type == "report":
                # A report "at the end" is written by a Report command, whose
                # header is not delimited: it has none.
                steps = out.at == "steps"
                params = ([parameter(f, out.spacecraft, self.central) for f in out.fields]
                          if steps else None)
                self.report_file(out.name, out.filename, params, headers=steps)
                self.manifest["files"].append({"kind": "report", "name": out.name,
                                               "file": out.filename, "spacecraft": out.spacecraft,
                                               "columns": list(out.fields), "header": steps})
            else:
                n = out.name
                self.add(f"Create EphemerisFile {n};", f"{n}.Spacecraft = {out.spacecraft};",
                         f"{n}.Filename = '{self.path(out.filename)}';",
                         f"{n}.FileFormat = CCSDS-OEM;", f"{n}.EpochFormat = UTCGregorian;",
                         f"{n}.CoordinateSystem = {self.inertial};",
                         f"{n}.StepSize = {fmt(out.step_s) if out.step_s else 'IntegratorSteps'};",
                         f"{n}.Interpolator = Lagrange;", f"{n}.InterpolationOrder = 7;", "")
                self.manifest["files"].append({"kind": "ephemeris", "name": n,
                                               "file": out.filename, "spacecraft": out.spacecraft,
                                               "format": out.format})
        self.report_file(FINAL_REPORT, FINAL_FILE, headers=False)
        if self.targets:
            self.report_file(TARGETS_REPORT, TARGETS_FILE, headers=False)

    # --- Mission sequence -----------------------------------------------------------

    def switch_on(self, path, indent=""):
        for name in self.toggle_on.get(path, []):
            self.add(f"{indent}Toggle {name} On;")

    def propagate(self, path, cmd, indent=""):
        self.switch_on(path, indent)
        sats = ", ".join(cmd.spacecraft)
        back = "BackProp " if cmd.direction == "backward" else ""
        self.add(f"{indent}Propagate {back}{cmd.propagator}({sats}) {{{stop_condition(cmd, self.central)}}};")

    def sequence(self):
        self.add("BeginMissionSequence;", "")
        for name in sorted({n for names in self.toggle_on.values() for n in names}):
            self.add(f"Toggle {name} Off;")
        for path, cmd in ((f"sequence[{i}]", c) for i, c in enumerate(self.m.sequence)):
            if cmd.type == "propagate":
                self.propagate(path, cmd)
            elif cmd.type == "impulsive_burn":
                self.add(f"Maneuver '{cmd.name}' {cmd.name}({cmd.spacecraft});")
            elif cmd.type == "finite_burn":
                self.finite_burn(path, cmd)
            elif cmd.type == "target":
                self.target(path, cmd)
        self.add("")
        rows = []
        for sc in self.m.spacecraft:
            columns = FINAL_FIELDS + [f"fuel_kg@{t.name}" for t in sc.tanks]
            names = (parameter(c, sc.name, self.central) for c in columns)
            self.add(f"Report {FINAL_REPORT} {' '.join(names)};")
            rows.append({"spacecraft": sc.name, "columns": columns})
        self.manifest["files"].append({"kind": "final", "file": FINAL_FILE, "rows": rows})
        for out in self.m.outputs:
            if out.type == "report" and out.at == "end":
                params = " ".join(parameter(f, out.spacecraft, self.central)
                                  for f in out.fields)
                self.add(f"Report {out.name} {params};")

    def finite_burn(self, path, cmd):
        entry = self.plan[path]
        n, s = cmd.name, cmd.spacecraft
        if entry["effective_s"] <= 0:
            self.add(f"% {n}: tank '{entry['tank']}' is already empty, burn skipped.")
            return
        if entry["effective_s"] < entry["requested_s"]:
            self.add(f"% {n}: tank '{entry['tank']}' runs dry, {fmt(entry['effective_s'])} s "
                     f"instead of {fmt(entry['requested_s'])} s.")
        self.add(f"BeginFiniteBurn '{n}' {n}({s});")
        self.switch_on(path)
        self.add(f"Propagate {cmd.propagator}({s}) {{{s}.ElapsedSecs = {fmt(entry['effective_s'])}}};",
                 f"EndFiniteBurn '{n}' {n}({s});")

    def target(self, path, t):
        n = t.name
        self.add(f"Target {n} {{SolveMode = Solve, ExitMode = SaveAndContinue}};")
        burns = {c.name: c for c in t.body if c.type == "impulsive_burn"}
        for v in t.vary:
            lo = -UNBOUNDED if v.lower_km_s is None else v.lower_km_s
            hi = UNBOUNDED if v.upper_km_s is None else v.upper_km_s
            self.add(f"   Vary {n}({v.burn}.Element{v.component} = {fmt(v.initial_km_s)}, "
                     f"{{Perturbation = {fmt(v.perturbation_km_s)}, Lower = {fmt(lo)}, "
                     f"Upper = {fmt(hi)}, MaxStep = {fmt(v.max_step_km_s)}}});")
        switched = []
        for j, cmd in enumerate(t.body):
            if cmd.type == "propagate":
                switched += self.toggle_on.get(f"{path}.body[{j}]", [])
                self.propagate(f"{path}.body[{j}]", cmd, "   ")
            else:
                self.add(f"   Maneuver '{cmd.name}' {cmd.name}({burns[cmd.name].spacecraft});")
        # Every pass must start like the first one, ephemeris off; it is
        # switched on for good after the target.
        for name in switched:
            self.add(f"   Toggle {name} Off;")
        reached = self.goal_assignments(t, "   ")
        for i, goal in enumerate(t.achieve):
            self.add(f"   Achieve {n}({reached[i]} = {fmt(goal.value)}, "
                     f"{{Tolerance = {fmt(goal.effective_tolerance)}}});")
        self.add("EndTarget;")
        for name in switched:
            self.add(f"Toggle {name} On;")
        # The state is the end of the converged body: report what was reached.
        reached = self.goal_assignments(t, "")
        controls = [f"{v.burn}.Element{v.component}" for v in t.vary]
        self.add(f"Report {TARGETS_REPORT} {' '.join(controls + reached)};")
        entry = next((f for f in self.manifest["files"] if f["kind"] == "targets"), None)
        if entry is None:
            entry = {"kind": "targets", "file": TARGETS_FILE, "rows": []}
            self.manifest["files"].append(entry)
        entry["rows"].append({
            "target": n,
            "columns": [f"vary:{v.burn}.{v.component}" for v in t.vary]
                       + [f"achieve:{i}" for i in range(len(t.achieve))],
            "achieve": [{"spacecraft": g.spacecraft, "quantity": g.quantity, "value": g.value,
                         "tolerance": g.effective_tolerance} for g in t.achieve],
        })

    def goal_assignments(self, t, indent) -> list:
        """GMAT expression of each Achieve goal; altitude variables are (re)computed."""
        reached = []
        for i, goal in enumerate(t.achieve):
            var = self.goal_vars.get((t.name, i))
            expr = parameter(goal.quantity, goal.spacecraft, self.central)
            if var:
                self.add(f"{indent}{var} = {expr};")
                reached.append(var)
            else:
                reached.append(expr)
        return reached

    def compile(self) -> CompiledMission:
        self.header()
        self.frames()
        self.spacecraft()
        self.force_models()
        self.propagators()
        self.burns()
        self.solvers()
        self.outputs()
        self.sequence()
        return CompiledMission(script="\n".join(self.out) + "\n",
                               spec_hash=self.manifest["spec_hash"], manifest=self.manifest,
                               warnings=check(self.m), fuel_plan=list(self.plan.values()))


def compile_mission(mission: Mission, output_dir=None) -> CompiledMission:
    """
    Compiles a validated mission. With output_dir=None the output files are
    bare names (portable script, GMAT writes them to its output folder);
    the runner passes the job folder so that nothing is written elsewhere.
    """
    return _Compiler(mission, output_dir).compile()
