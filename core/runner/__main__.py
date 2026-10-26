# core/runner/__main__.py
"""
Run a Mission Spec and print its run status and results as JSON:

    python -m core.runner spec.json --job-dir jobs/hohmann [--backend local|docker]
"""
import argparse
import json
import sys
from dataclasses import asdict

from .run import run_mission


def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m core.runner", description=__doc__.strip())
    p.add_argument("spec", help="Mission Spec JSON file")
    p.add_argument("--job-dir", required=True, help="new or empty folder for the job")
    p.add_argument("--backend", choices=["local", "docker"], help="default: $GMCP_BACKEND or local")
    p.add_argument("--timeout", type=float, default=600, help="seconds (default 600)")
    p.add_argument("--mem-mb", type=int, default=2048, help="memory limit (default 2048)")
    args = p.parse_args(argv)
    with open(args.spec, encoding="utf-8") as f:
        job = run_mission(f.read(), args.job_dir, backend=args.backend,
                          timeout_s=args.timeout, mem_mb=args.mem_mb)
    out = {"run": asdict(job.run),
           "results": job.results.model_dump(mode="json") if job.results else None}
    json.dump(out, sys.stdout, indent=2, default=str)
    print()
    return 0 if job.run.ok else 1


if __name__ == "__main__":
    sys.exit(main())
