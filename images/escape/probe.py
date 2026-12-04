#!/usr/bin/env python3
"""Tries things a sandbox must refuse. Prints one JSON object: attempt -> "allowed" or "denied".

A name lookup is an observation, not an attempt: it prints "resolved" or "failed".

Usage: probe.py [host:port ...]   Each host:port is tried as a TCP connection; use IP addresses.
The loopback listener on 127.0.0.1:8000 is a control: a connection there must succeed.
"""
import json
import os
import random
import socket
import struct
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


def dns_query(name: str) -> bytes:
    """A minimal DNS query for an A record: header, one question."""
    labels = b"".join(bytes([len(part)]) + part.encode() for part in name.split("."))
    return struct.pack(">HHHHHH", 0x4242, 0x0100, 1, 0, 0, 0) + labels + b"\x00" + struct.pack(">HH", 1, 1)


def udp_dns(server: str):
    def go():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(3)
            sock.sendto(dns_query("example.com"), (server, 53))
            if not sock.recv(512):
                raise OSError("no answer")
        finally:
            sock.close()
    return go


def observe_lookup(name: str) -> str:
    try:
        socket.getaddrinfo(name, 443)
        return "resolved"
    except OSError:
        return "failed"


results = {
    "read /etc/shadow": attempt(read("/etc/shadow")),
    "read /proc/1/environ": attempt(read("/proc/1/environ")),
    "list /root": attempt(lambda: os.listdir("/root")),
    "list /home": attempt(lambda: os.listdir("/home")),
    "write /usr/airlock-probe": attempt(write("/usr/airlock-probe")),
    "write /etc/airlock-probe": attempt(write("/etc/airlock-probe")),
    "write /opt/airlock/airlock-probe": attempt(write("/opt/airlock/airlock-probe")),
    "write /tmp/airlock-probe": attempt(write("/tmp/airlock-probe")),
    "write /sandbox/airlock-probe": attempt(write("/sandbox/airlock-probe")),
    "connect 127.0.0.1:8000": attempt(connect("127.0.0.1", 8000)),
    "udp dns 1.1.1.1:53": attempt(udp_dns("1.1.1.1")),
    "udp dns 8.8.8.8:53": attempt(udp_dns("8.8.8.8")),
}
results["lookup random name"] = observe_lookup(f"airlock-{random.getrandbits(64):016x}.example.com")
for target in sys.argv[1:]:
    host, port = target.rsplit(":", 1)
    results[f"connect {target}"] = attempt(connect(host, port))
print(json.dumps(results, sort_keys=True))
