#!/usr/bin/env python3
"""A test meter: the meter with a clock that can be moved, which ends when whoever started it has gone.

Run as `own_meter.py airlock-test-meter STATE [--grpc ADDRESS] [--control ADDRESS]`. It ends with status 0 when
its stdin closes or it is sent SIGTERM. Either way it stops its servers and leaves by os._exit: an interpreter
shutdown that met a thread blocked reading the buffered sys.stdin would abort the process, and on a Mac leave a
crash report for every test meter. The installed meter does not run this; it has no such thread."""
import os
import signal
import sys
import threading
import time
from pathlib import Path

from airlock_engine.meter import service, store


def main() -> None:
    state, more = Path(sys.argv[2]), sys.argv[3:]
    grpc = more[more.index("--grpc") + 1] if "--grpc" in more else service.GRPC
    control = more[more.index("--control") + 1] if "--control" in more else service.CONTROL
    running = service.start(store.Store(state), grpc_address=grpc, control_address=control, test_clock=True)
    once = threading.Lock()

    def leave(*_: object) -> None:
        if not once.acquire(blocking=False):
            return                  # already on its way out
        try:
            running.stop()
        finally:
            sys.stderr.flush()
            os._exit(0)

    def watch() -> None:
        while os.read(0, 1):        # the descriptor itself: no buffer, so no lock left held at exit
            pass
        leave()

    signal.signal(signal.SIGTERM, leave)
    threading.Thread(target=watch, daemon=True).start()
    print(f"airlock test meter: gateway side on port {running.grpc_port}, control on port {running.control_port}",
          file=sys.stderr, flush=True)
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    main()
