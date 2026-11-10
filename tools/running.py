# tools/running.py
"""
A run still going after the client's patience is not an error.

GmatSession raises RunPending when a GMAT run outlives its wait (~45 s): the
run goes on in the background and the same call made again collects it.
Returned as an error, models read it as a failure; every tool therefore
answers with a normal result saying so.
"""
import functools

from gmat_session import RunPending


def pending_result(e: RunPending) -> dict:
    job = e.job
    return {
        "status": "running",
        "retry_same_call": True,
        "job_id": job["id"],
        "elapsed_s": job["elapsed_s"],
        "message": (f"Not an error: the GMAT run is still going after {job['elapsed_s']:.0f} s "
                    f"and continues in the background (up to {job['limit_s']:.0f} s). Repeat "
                    f"exactly the same call, with the same arguments, to get its result; "
                    f"nothing was changed yet and no other computation should start "
                    f"meanwhile."),
    }


def answers_while_running(fn):
    """The tool `fn`, answering status 'running' instead of raising RunPending."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except RunPending as e:
            return pending_result(e)
    return wrapper


def install(mcp) -> None:
    """Makes every tool registered on `mcp` from now on answer while running."""
    register = mcp.tool

    def tool(*args, **kwargs):
        decorator = register(*args, **kwargs)
        return lambda fn: decorator(answers_while_running(fn))
    mcp.tool = tool
