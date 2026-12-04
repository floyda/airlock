#!/usr/bin/env python3
"""Prints what network this machine has, as one JSON object.

{"interfaces": [names], "ipv4": [non-loopback IPv4 addresses], "routes": [route table lines, minus the header]}
"""
import fcntl
import json
import socket
import struct

SIOCGIFADDR = 0x8915


def address(interface: str) -> str | None:
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        packed = fcntl.ioctl(probe.fileno(), SIOCGIFADDR, struct.pack("256s", interface.encode()[:15]))
        return socket.inet_ntoa(packed[20:24])
    except OSError:
        return None
    finally:
        probe.close()


names = [name for _, name in socket.if_nameindex()]
ipv4 = sorted({a for name in names if (a := address(name)) and not a.startswith("127.")})
with open("/proc/net/route") as table:
    routes = table.read().splitlines()[1:]
print(json.dumps({"interfaces": names, "ipv4": ipv4, "routes": routes}))
