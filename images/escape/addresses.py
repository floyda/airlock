#!/usr/bin/env python3
"""Prints this machine's non-loopback IPv4 addresses as a JSON list."""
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


found = [a for _, name in socket.if_nameindex() if (a := address(name)) and not a.startswith("127.")]
print(json.dumps(sorted(set(found))))
