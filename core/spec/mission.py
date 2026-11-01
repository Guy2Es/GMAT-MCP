# core/spec/mission.py
"""
The Mission: root of the spec, and the checks that span several objects
(names, cross references). Error messages carry the JSON path and the
known names, so that whoever wrote the spec (often an LLM) can fix it.
"""
import hashlib
import json
from typing import Annotated, Iterator, Literal, Union

from pydantic import BeforeValidator, Field, model_validator

from .common import (
    CENTRAL_BODIES, DEFAULT_CENTRAL_BODY, DEFAULT_EPOCH, BaseSpec, Epoch, normalize_body,
)
from .forces import ForceModel, Propagator
from .outputs import Output
from .quantities import parse_quantity
from .sequence import Command, FiniteBurn, ImpulsiveBurn, Target
from .spacecraft import Spacecraft

SPEC_VERSION = "1"


def iter_commands(commands, prefix: str = "sequence") -> Iterator[tuple]:
    """(json_path, command) for every command, target bodies included."""
    for i, cmd in enumerate(commands):
        path = f"{prefix}[{i}]"
        yield path, cmd
        if cmd.type == "target":
            yield from iter_commands(cmd.body, f"{path}.body")


class Mission(BaseSpec):
    spec_version: Literal["1"] = SPEC_VERSION
    name: str = Field(min_length=1, max_length=100)
    description: str = ""
    central_body: Annotated[Literal[CENTRAL_BODIES], BeforeValidator(normalize_body)] = Field(
        DEFAULT_CENTRAL_BODY,
        description="Body the whole mission orbits: orbital elements, gravity field, "
                    "default coordinate system, altitudes and local burn frames are "
                    "relative to it. Earth or Luna.")
    epoch: Epoch = Field(DEFAULT_EPOCH, description="Default initial epoch (UTC) of "
                                                    "the spacecraft.")
    spacecraft: list[Spacecraft] = Field(min_length=1)
    force_models: list[ForceModel] = []
    propagators: list[Propagator] = []
    sequence: list[Command] = []
    outputs: list[Output] = []

    @model_validator(mode="after")
    def _cross_check(self):
        errors = self._check_names()
        if not errors:
            self._name_commands()
            errors = self._check_references() + self._check_central_body()
        if errors:
            raise ValueError("\n".join(errors))
        return self

    # GMAT has one namespace for every object a script creates.
    def _declared_names(self) -> list:
        names = []
        for i, sc in enumerate(self.spacecraft):
            names.append((sc.name, f"spacecraft[{i}]"))
            names += [(t.name, f"spacecraft[{i}].tanks[{j}]") for j, t in enumerate(sc.tanks)]
            names += [(t.name, f"spacecraft[{i}].thrusters[{j}]")
                      for j, t in enumerate(sc.thrusters)]
        names += [(fm.name, f"force_models[{i}]") for i, fm in enumerate(self.force_models)]
        names += [(p.name, f"propagators[{i}]") for i, p in enumerate(self.propagators)]
        names += [(o.name, f"outputs[{i}]") for i, o in enumerate(self.outputs)]
        names += [(cmd.name, path) for path, cmd in iter_commands(self.sequence)
                  if getattr(cmd, "name", None)]
        return names

    def _check_names(self) -> list:
        errors, seen = [], {}
        for name, path in self._declared_names():
            key = name.casefold()
            if key in seen:
                errors.append(f"{path}.name: '{name}' is already used by {seen[key]} "
                              f"(GMAT names are global and case-insensitive here).")
            else:
                seen[key] = path
        files = {}
        for i, out in enumerate(self.outputs):
            if out.filename.casefold() in files:
                errors.append(f"outputs[{i}]: file '{out.filename}' is already written by "
                              f"{files[out.filename.casefold()]}.")
            files[out.filename.casefold()] = f"outputs[{i}]"
        return errors

    def _name_commands(self) -> None:
        """Gives unnamed burns/solvers a stable name (Burn1, FiniteBurn1, DC1...)."""
        taken = {name.casefold() for name, _ in self._declared_names()}
        counters = {}
        prefixes = {ImpulsiveBurn: "Burn", FiniteBurn: "FiniteBurn", Target: "DC"}
        for _, cmd in iter_commands(self.sequence):
            prefix = prefixes.get(type(cmd))
            if prefix is None or cmd.name:
                continue
            n = counters.get(prefix, 0)
            while True:
                n += 1
                if f"{prefix}{n}".casefold() not in taken:
                    break
            counters[prefix] = n
            cmd.name = f"{prefix}{n}"
            taken.add(cmd.name.casefold())

    def _check_references(self) -> list:
        errors = []
        sats = {sc.name: sc for sc in self.spacecraft}
        fms = [fm.name for fm in self.force_models]
        props = [p.name for p in self.propagators]

        def ref(path, kind, name, known):
            if name not in known:
                errors.append(f"{path}: unknown {kind} '{name}' (known: {sorted(known)}).")
                return False
            return True

        def tank(path, quantity, sc):
            q = parse_quantity(quantity, self.central_body)
            if q.quantity.depends == "tank":
                ref(path, f"tank of '{sc.name}'", q.qualifier, [t.name for t in sc.tanks])

        for i, p in enumerate(self.propagators):
            ref(f"propagators[{i}].force_model", "force model", p.force_model, fms)

        for path, cmd in iter_commands(self.sequence):
            if cmd.type == "propagate":
                ref(f"{path}.propagator", "propagator", cmd.propagator, props)
                for j, name in enumerate(cmd.spacecraft):
                    ref(f"{path}.spacecraft[{j}]", "spacecraft", name, sats)
                for j, stop in enumerate(cmd.stops):
                    who = getattr(stop, "spacecraft", None) or cmd.spacecraft[0]
                    if stop.type == "parameter" and who in sats:
                        at = f"{path}.stop[{j}]" if isinstance(cmd.stop, list) else f"{path}.stop"
                        tank(f"{at}.quantity", stop.quantity, sats[who])
            elif cmd.type == "impulsive_burn":
                ref(f"{path}.spacecraft", "spacecraft", cmd.spacecraft, sats)
            elif cmd.type == "finite_burn":
                ref(f"{path}.propagator", "propagator", cmd.propagator, props)
                if ref(f"{path}.spacecraft", "spacecraft", cmd.spacecraft, sats):
                    own = [t.name for t in sats[cmd.spacecraft].thrusters]
                    ref(f"{path}.thruster", f"thruster of '{cmd.spacecraft}'",
                        cmd.thruster, own)
            elif cmd.type == "target":
                for j, goal in enumerate(cmd.achieve):
                    if ref(f"{path}.achieve[{j}].spacecraft", "spacecraft", goal.spacecraft,
                           sats):
                        tank(f"{path}.achieve[{j}].quantity", goal.quantity,
                             sats[goal.spacecraft])

        for i, out in enumerate(self.outputs):
            if ref(f"outputs[{i}].spacecraft", "spacecraft", out.spacecraft, sats) and \
                    out.type == "report":
                for j, field in enumerate(out.fields):
                    tank(f"outputs[{i}].fields[{j}]", field, sats[out.spacecraft])
        return errors

    def _check_central_body(self) -> list:
        """What only exists around some bodies: gravity models, drag, TLE, TEME."""
        errors, c = [], self.central_body
        for i, fm in enumerate(self.force_models):
            try:
                fm.gravity.check_for(c)
            except ValueError as e:
                errors.append(f"force_models[{i}].gravity: {e}")
            if c in fm.third_bodies:
                errors.append(f"force_models[{i}].third_bodies: {c} is the central body, "
                              f"its gravity is set by gravity (degree 0 = point mass).")
            if fm.drag and c != "Earth":
                errors.append(f"force_models[{i}].drag: only modelled around the Earth "
                              f"(central_body is {c}).")
        for i, sc in enumerate(self.spacecraft):
            st = sc.state
            if st.type == "tle" and c != "Earth":
                errors.append(f"spacecraft[{i}].state: a TLE describes an Earth orbit "
                              f"(central_body is {c}).")
            elif st.type == "cartesian" and st.frame not in (None, f"{c}MJ2000Eq"):
                errors.append(f"spacecraft[{i}].state.frame: '{st.frame}' does not belong to "
                              f"the central body {c} (use {c}MJ2000Eq, or omit it).")
        return errors

    def spacecraft_named(self, name: str) -> Spacecraft:
        return next(sc for sc in self.spacecraft if sc.name == name)


def load_mission(data: Union[dict, str, bytes]) -> Mission:
    """Validates a spec given as a dict or a JSON document."""
    if isinstance(data, (str, bytes)):
        data = json.loads(data)
    if not isinstance(data, dict):
        raise ValueError("A mission spec is a JSON object.")
    version = data.get("spec_version", SPEC_VERSION)
    if version != SPEC_VERSION:
        raise ValueError(f"Unsupported spec_version '{version}' (this engine reads "
                         f"'{SPEC_VERSION}').")
    # Quantities are canonicalized against the central body: they learn it here.
    central = normalize_body(data.get("central_body", DEFAULT_CENTRAL_BODY))
    return Mission.model_validate(data, context={"central_body": central})


def dump_mission(mission: Mission) -> str:
    """Readable JSON: what was set, without the implicit defaults."""
    body = mission.model_dump(mode="json", exclude_defaults=True)
    body = {"spec_version": mission.spec_version, **body}
    return json.dumps(body, indent=2, ensure_ascii=False) + "\n"


def spec_hash(mission: Mission) -> str:
    """
    sha256 of the canonical JSON, defaults included: a change of default
    values in the engine changes the hash, as it changes the results.
    """
    canonical = json.dumps(mission.model_dump(mode="json"), sort_keys=True,
                           separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
