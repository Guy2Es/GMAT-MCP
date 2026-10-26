# core/runner/__init__.py
"""Runs compiled missions in an isolated worker process (local or Docker)."""
from .backends import DockerBackend, LocalBackend, get_backend
from .run import JobStatus, MissionRun, RunResult, run_mission, run_script
