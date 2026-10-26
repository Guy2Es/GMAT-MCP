# core/compiler/__main__.py
"""
    python -m core.compiler spec.json [-o mission.script]
    python -m core.compiler --update-golden     # rewrites tests/golden/*.script
"""
import argparse
import glob
import os
import sys

from core.spec import load_mission
from . import compile_mission

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXAMPLES_DIR = os.path.join(ROOT, "core", "spec", "examples")
GOLDEN_DIR = os.path.join(ROOT, "tests", "golden")


def golden_pairs():
    """(example spec, reference script) for every example mission."""
    for spec in sorted(glob.glob(os.path.join(EXAMPLES_DIR, "*.json"))):
        name = os.path.splitext(os.path.basename(spec))[0]
        yield spec, os.path.join(GOLDEN_DIR, f"{name}.script")


def compile_file(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return compile_mission(load_mission(f.read())).script


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m core.compiler")
    parser.add_argument("spec", nargs="?")
    parser.add_argument("-o", "--output")
    parser.add_argument("--update-golden", action="store_true")
    args = parser.parse_args(argv)

    if args.update_golden:
        os.makedirs(GOLDEN_DIR, exist_ok=True)
        for spec, golden in golden_pairs():
            with open(golden, "w", encoding="utf-8", newline="\n") as f:
                f.write(compile_file(spec))
            print(f"Wrote {golden}")
        return
    if not args.spec:
        parser.error("a spec file is required")
    script = compile_file(args.spec)
    if args.output:
        with open(args.output, "w", encoding="utf-8", newline="\n") as f:
            f.write(script)
    else:
        sys.stdout.write(script)


if __name__ == "__main__":
    main()
