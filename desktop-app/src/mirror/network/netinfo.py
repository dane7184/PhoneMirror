"""Find the laptop's LAN addresses to show in the pairing panel."""

from __future__ import annotations

import ipaddress
import logging
import socket

log = logging.getLogger(__name__)


def lan_ipv4_addresses() -> list[str]:
    """Return this machine's usable IPv4 addresses, most likely Wi-Fi address first.

    Loopback and link-local (169.254.x.x) addresses are left out. The list is
    empty when the machine has no network connection.
    """
    addresses: list[str] = []
    primary = _primary_address()
    if primary is not None:
        addresses.append(primary)
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError as exc:
        log.warning("could not list local addresses: %s", exc)
        infos = []
    for info in infos:
        address = str(info[4][0])
        if address not in addresses:
            addresses.append(address)
    return [a for a in addresses if _is_usable(a)]


def _is_usable(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return not (ip.is_loopback or ip.is_link_local or ip.is_unspecified)


def _primary_address() -> str | None:
    """Return the address of the interface that holds the default route.

    Connecting a UDP socket only selects a route; no packet is sent. The target
    is a reserved documentation address (TEST-NET-1), never contacted.
    """
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))
        return str(probe.getsockname()[0])
    except OSError:
        return None
    finally:
        probe.close()
