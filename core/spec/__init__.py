# core/spec/__init__.py
"""
Mission Spec v1: a declarative, versioned description of a mission, the
single input of the compiler (spec -> GMAT script). Pure Python, no GMAT.
"""
from .checks import check, fuel_plan
from .mission import SPEC_VERSION, Mission, dump_mission, iter_commands, load_mission, spec_hash
