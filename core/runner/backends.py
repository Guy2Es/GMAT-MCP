# core/runner/backends.py
"""
Where a job's worker process runs. Both backends run the same worker.py on
the same job folder and report the same facts; the runner turns them into
a status.

  local   a child Python process (development, Windows or Linux);
  docker  a throw-away container of the worker image (production).
"""
import os
import subprocess
import sys
from dataclasses import dataclass, field

WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worker.py")
PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(WORKER)))
DEFAULT_IMAGE = "gmat-worker:latest"


@dataclass
class Exit:
    """What a backend observed once the worker is gone."""
    returncode: int
    timed_out: bool = False
    oom_killed: bool = False
    limits_enforced: dict = field(default_factory=dict)


def _env(fault):
    env = dict(os.environ)
    env.pop("GMCP_WORKER_FAULT", None)
    if fault:
        env["GMCP_WORKER_FAULT"] = fault
    return env


class LocalBackend:
    name = "local"

    def output_dir(self, job_dir: str) -> str:
        return os.path.abspath(job_dir).replace("\\", "/")

    def run(self, job_dir: str, timeout_s: float, mem_mb: int, fault=None) -> Exit:
        env = _env(fault)
        # Without GMAT_INSTALL the worker falls back on the checkout's load_gmat.py.
        env["PYTHONPATH"] = os.pathsep.join(p for p in (PROJECT_DIR, env.get("PYTHONPATH")) if p)
        if sys.platform == "win32":   # GMAT misreads absolute paths when a client drops OS
            env.setdefault("OS", "Windows_NT")
        enforced = {"timeout": True, "memory": sys.platform != "win32"}

        def limit_memory():   # runs in the child, before exec (POSIX only)
            import resource
            size = mem_mb * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (size, size))

        with open(os.path.join(job_dir, "stdout.txt"), "wb") as out, \
                open(os.path.join(job_dir, "stderr.txt"), "wb") as err:
            proc = subprocess.Popen(
                [sys.executable, WORKER, job_dir], cwd=job_dir, env=env,
                stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                preexec_fn=limit_memory if enforced["memory"] else None,
            )
            try:
                return Exit(proc.wait(timeout=timeout_s), limits_enforced=enforced)
            except subprocess.TimeoutExpired:
                proc.kill()   # the worker starts no process of its own
                return Exit(proc.wait(), timed_out=True, limits_enforced=enforced)


class DockerBackend:
    name = "docker"

    def __init__(self, image=None):
        self.image = image or os.environ.get("GMCP_WORKER_IMAGE", DEFAULT_IMAGE)

    def output_dir(self, job_dir: str) -> str:
        return "/job"

    def run(self, job_dir: str, timeout_s: float, mem_mb: int, fault=None) -> Exit:
        container = f"gmcp-{os.urandom(8).hex()}"   # job folder names may not be valid here
        cmd = ["docker", "run", "--name", container,
               "-v", f"{os.path.abspath(job_dir)}:/job", "--network", "none",
               "--memory", f"{mem_mb}m", "--memory-swap", f"{mem_mb}m",
               "--cpus", "1", "--pids-limit", "64"]
        if hasattr(os, "getuid"):   # files written to the host folder belong to its owner
            cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
        if fault:
            cmd += ["-e", f"GMCP_WORKER_FAULT={fault}"]
        cmd += [self.image, "/job"]
        enforced = {"timeout": True, "memory": True}
        timed_out = False
        try:
            with open(os.path.join(job_dir, "stdout.txt"), "wb") as out, \
                    open(os.path.join(job_dir, "stderr.txt"), "wb") as err:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
                try:
                    proc.wait(timeout=timeout_s)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    subprocess.run(["docker", "kill", container], capture_output=True)
                    proc.wait()
            state = subprocess.run(
                ["docker", "inspect", "-f", "{{.State.OOMKilled}} {{.State.ExitCode}}", container],
                capture_output=True, text=True)
            if state.returncode != 0:   # never created: bad image, daemon down...
                return Exit(proc.returncode, timed_out, limits_enforced=enforced)
            oom, code = state.stdout.split()
            return Exit(int(code), timed_out, oom == "true", enforced)
        finally:
            try:
                subprocess.run(["docker", "rm", "-f", container], capture_output=True)
            except OSError:   # no docker CLI: the Popen above already raised
                pass


def get_backend(name=None):
    """By name, else $GMCP_BACKEND, else local."""
    name = name or os.environ.get("GMCP_BACKEND", "local")
    if name == "local":
        return LocalBackend()
    if name == "docker":
        return DockerBackend()
    raise ValueError(f"Unknown backend {name!r}: 'local' or 'docker'.")
