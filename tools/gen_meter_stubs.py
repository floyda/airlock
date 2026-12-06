#!/usr/bin/env python3
"""Regenerates the meter's gRPC stubs from the vendored OpenShell protocol files. Run after replacing them:

    uv run python tools/gen_meter_stubs.py

The stubs are committed, so nothing is generated when airlock is installed."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROTO = ROOT / "engine" / "proto"
OUT = ROOT / "engine" / "src" / "airlock_engine" / "meter" / "pb"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, "-m", "grpc_tools.protoc", f"-I{PROTO}", f"--python_out={OUT}",
                    f"--grpc_python_out={OUT}", *sorted(str(each) for each in PROTO.glob("*.proto"))], check=True)
    for stub in OUT.glob("*_pb2*.py"):
        # protoc writes imports as if the stubs were top-level modules; they live in a package.
        text = re.sub(r"^import (\w+_pb2) as ", r"from . import \1 as ", stub.read_text(), flags=re.M)
        stub.write_text(text)
    (OUT / "__init__.py").write_text('"""Generated from engine/proto by tools/gen_meter_stubs.py. Do not edit."""\n')
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
