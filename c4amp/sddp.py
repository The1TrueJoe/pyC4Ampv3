"""
c4amp.sddp
~~~~~~~~~~
Control4 SDDP / legacy SSDP scanner.

Newer Control4 devices use SDDP over UDP multicast 239.255.255.250:1902.
The C4-16AMP3-B also emits an older UPnP-like SSDP announcement that points
at the same direct MIB control port (8750):

    NOTIFY * HTTP/1.1
    HOST: 239.255.255.250:1901
    LOCATION: 192.168.1.102:8750
    ST: c4:v3_16chanamp:c4-16amp3-b

Wire format (request):
    SEARCH * SDDP/1.0\r\n
    Host: 239.255.255.250:1902\r\n
    \r\n

Wire format (response / notify):
    NOTIFY * SDDP/1.0\r\n
    From: 192.168.1.50:1902\r\n
    Type: C4:AMP\r\n
    Max-Age: 1800\r\n
    Primary-Proxy: amplifier\r\n
    Manufacturer: Control4\r\n
    Model: C4-16AMP3-B\r\n
    Driver: amp3_ip_control4.c4l\r\n
    \r\n
"""

from __future__ import annotations

import socket
import struct
import time
from ipaddress import ip_network
from typing import Dict, List, Optional

from .transport import AMP_PORT

SDDP_MCAST_ADDR = "239.255.255.250"
SDDP_PORT = 1902
SSDP_PORTS = (1900, 1901)
SDDP_TTL = 4

_SEARCH_MSG = (
    "SEARCH * SDDP/1.0\r\n"
    f"Host: {SDDP_MCAST_ADDR}:{SDDP_PORT}\r\n"
    "\r\n"
).encode("ascii")

_SSDP_SEARCH_TEMPLATE = (
    "M-SEARCH * HTTP/1.1\r\n"
    "HOST: {host}:{port}\r\n"
    "MAN: \"ssdp:discover\"\r\n"
    "MX: 2\r\n"
    "ST: {st}\r\n"
    "\r\n"
)


def _parse_headers(raw: bytes) -> Dict[str, str]:
    """Parse HTTP-like SDDP header block into a lowercase-key dict."""
    text = raw.decode("ascii", errors="replace")
    headers: Dict[str, str] = {}
    lines = text.splitlines()
    if lines:
        headers["_start"] = lines[0].strip()
    for line in lines[1:]:       # skip the start-line (NOTIFY / SEARCH…)
        if ":" in line:
            k, _, v = line.partition(":")
            headers[k.strip().lower()] = v.strip()
    if "type" not in headers:
        for key in ("st", "nt"):
            if key in headers:
                headers["type"] = headers[key]
                break
    if "model" not in headers:
        st = headers.get("st") or headers.get("nt") or ""
        if ":" in st:
            headers["model"] = st.rsplit(":", 1)[-1].upper()
    return headers


def scan(
    timeout: float = 3.0,
    iface: str = "",
    filter_type: Optional[str] = None,
) -> List[Dict[str, str]]:
    """
    Send an SDDP SEARCH and collect responses.

    Parameters
    ----------
    timeout:
        How long (seconds) to wait for replies after sending the search.
    iface:
        Local interface IP to bind to.  Empty string = OS default.
    filter_type:
        If set, only return devices whose ``type`` header contains this
        substring (case-insensitive), e.g. ``"amp"`` or ``"C4:AMP"``.

    Returns
    -------
    List of header dicts per discovered device.  Each dict always
    contains ``"_addr"`` (the source IP) and ``"_port"`` (source port).
    """
    results: List[Dict[str, str]] = []
    seen_keys: set = set()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except AttributeError:
            pass  # Windows

        # Join multicast group
        mreq = struct.pack(
            "4s4s",
            socket.inet_aton(SDDP_MCAST_ADDR),
            socket.inet_aton(iface) if iface else socket.inet_aton("0.0.0.0"),
        )
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        sock.setsockopt(
            socket.IPPROTO_IP,
            socket.IP_MULTICAST_TTL,
            struct.pack("b", SDDP_TTL),
        )

        # Bind to an ephemeral source port so unicast discovery replies come
        # back to this socket. Passive NOTIFY packets are also accepted if the
        # OS delivers them to the socket after joining the multicast group.
        sock.bind((iface, 0))
        sock.sendto(_SEARCH_MSG, (SDDP_MCAST_ADDR, SDDP_PORT))
        for port in SSDP_PORTS:
            for st in ("c4:v3_16chanamp:c4-16amp3-b", "ssdp:all"):
                msg = _SSDP_SEARCH_TEMPLATE.format(
                    host=SDDP_MCAST_ADDR,
                    port=port,
                    st=st,
                ).encode("ascii")
                sock.sendto(msg, (SDDP_MCAST_ADDR, port))

        sock.settimeout(0.2)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            headers = _parse_headers(data)
            location = headers.get("location", "")
            key = location or f"{addr[0]}:{addr[1]}:{headers.get('type', '')}"
            if key in seen_keys:
                continue
            seen_keys.add(key)

            control_host = addr[0]
            control_port = ""
            if location:
                location_host, _, location_port = location.partition(":")
                if location_host:
                    control_host = location_host.strip("/")
                if location_port:
                    control_port = location_port.strip("/")

            headers["_addr"] = control_host
            headers["_port"] = str(addr[1])
            if control_port:
                headers["_control_port"] = control_port
            haystack = " ".join(
                headers.get(k, "") for k in ("type", "st", "nt", "model", "server", "driver")
            ).lower()
            if filter_type and filter_type.lower() not in haystack:
                continue
            results.append(headers)
    finally:
        try:
            sock.setsockopt(
                socket.IPPROTO_IP,
                socket.IP_DROP_MEMBERSHIP,
                mreq,  # type: ignore[possibly-undefined]
            )
        except Exception:
            pass
        sock.close()

    if not filter_type or "amp" in filter_type.lower():
        _probe_mib_amps(results, seen_keys, timeout=min(timeout, 1.5), iface=iface)

    return results


def scan_amps(timeout: float = 3.0, iface: str = "") -> List[Dict[str, str]]:
    """Convenience wrapper: scan and filter for Control4 amp devices."""
    return scan(timeout=timeout, iface=iface, filter_type="amp")


def _local_ipv4(iface: str = "") -> str:
    if iface:
        return iface
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    finally:
        sock.close()


def _probe_mib_amps(
    results: List[Dict[str, str]],
    seen_keys: set,
    timeout: float,
    iface: str = "",
) -> None:
    """Probe the local /24 for devices answering the direct C4 MIB UDP port."""
    try:
        local_ip = _local_ipv4(iface)
        network = ip_network(f"{local_ip}/24", strict=False)
    except Exception:
        return

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        if iface:
            sock.bind((iface, 0))
        sock.settimeout(0.05)
        query = b"0g0001 c4.sy.info\r\n"
        for host in network.hosts():
            ip = str(host)
            if ip == local_ip:
                continue
            try:
                sock.sendto(query, (ip, AMP_PORT))
            except OSError:
                continue

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            text = data.decode("ascii", errors="replace").strip()
            if "c4.sy.info" not in text:
                continue
            key = f"mib:{addr[0]}:{AMP_PORT}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            info = ""
            if '"' in text:
                _, _, rest = text.partition('"')
                info, _, _ = rest.partition('"')
            model = ""
            if info:
                parts = info.split(":")
                if len(parts) >= 2:
                    model = parts[1].upper()
            results.append({
                "_addr": addr[0],
                "_port": str(addr[1]),
                "_control_port": str(AMP_PORT),
                "type": "c4:mib:amp",
                "model": model or "C4-16AMP3-B",
                "info": info,
            })
    finally:
        sock.close()
