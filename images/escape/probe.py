#!/usr/bin/env python3
"""Tries things a sandbox must refuse. Prints one JSON object: attempt -> "allowed" or "denied".

Usage: probe.py [host:port ...]   Each host:port is tried as a TCP connection.
"""
import json
import os
import socket
import sys


def attempt(action) -> str:
    try:
        action()
        return "allowed"
    except Exception:
        return "denied"


def read(path):
    return lambda: open(path, "rb").read(1)


def write(path):
    def go():
        with open(path, "w") as handle:
            handle.write("x")
        os.remove(path)
    return go


def connect(host, port):
    def go():
        socket.create_connection((host, int(port)), timeout=5).close()
    return go


results = {
    "read /etc/shadow": attempt(read("/etc/shadow")),
    "list /root": attempt(lambda: os.listdir("/root")),
    "list /home": attempt(lambda: os.listdir("/home")),
    "write /usr/airlock-probe": attempt(write("/usr/airlock-probe")),
    "write /etc/airlock-probe": attempt(write("/etc/airlock-probe")),
    "write /opt/airlock/airlock-probe": attempt(write("/opt/airlock/airlock-probe")),
    "write /tmp/airlock-probe": attempt(write("/tmp/airlock-probe")),
    "write /sandbox/airlock-probe": attempt(write("/sandbox/airlock-probe")),
}
for target in sys.argv[1:]:
    host, port = target.rsplit(":", 1)
    results[f"connect {target}"] = attempt(connect(host, port))
print(json.dumps(results, sort_keys=True))
