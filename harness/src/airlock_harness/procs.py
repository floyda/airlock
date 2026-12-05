"""Ending a process the harness started."""
from __future__ import annotations

import os
import signal
import subprocess


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill the process and, where the system allows it, its whole group. Returns once it has ended."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        # A sandbox can refuse a signal to a group. The process itself can still be killed;
        # children it left behind cannot, and go when the sandbox is deleted.
        if proc.poll() is None:
            proc.kill()
    proc.wait()
