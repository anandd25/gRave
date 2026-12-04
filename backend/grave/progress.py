"""Live progress for background jobs, plus per-step timing in the server log.

The job runner sets a sink for its thread; deep code just calls `report("...")`.
Outside a job (tests, MCP tools) `report` only logs.
"""
import logging
import threading
import time

log = logging.getLogger("grave.timing")
_local = threading.local()


def bind(sink) -> None:
    """Send this thread's progress to `sink(stage: str)`."""
    _local.sink = sink
    _local.t0 = _local.last = time.time()
    _local.stage = None


def report(stage: str) -> None:
    now = time.time()
    prev = getattr(_local, "stage", None)
    if prev is not None:
        log.warning("step %-40s %6.1fs", prev[:40], now - _local.last)  # warning: shows in Render logs
    _local.stage, _local.last = stage, now
    sink = getattr(_local, "sink", None)
    if sink:
        sink(stage)


def finish() -> None:
    report("done")
    t0 = getattr(_local, "t0", None)
    if t0 is not None:
        log.warning("job total %6.1fs", time.time() - t0)
    _local.sink = None
    _local.stage = None
