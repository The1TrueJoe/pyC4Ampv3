"""
c4amp-sniff — capture and decode C4 MIB UDP traffic on port 8750.

Requires the process to be able to bind UDP:8750. This port is above
1024, so sudo should not normally be needed.

Press Ctrl-C to stop.

Usage:
    c4amp-sniff [options]

Options:
    -p, --port PORT     Port to listen on (default: 8750)
    -i, --iface IP      Interface to bind (default: 0.0.0.0 = all)
    -r, --raw           Also print raw hex dump of each packet
    -f, --filter OID    Only show packets whose OID contains this string
    -n, --count N       Stop after N packets
"""

from __future__ import annotations

import argparse
import socket
import sys
import time
from typing import Optional

from ..transport import AMP_PORT, MIBType, decode


def _hex_dump(data: bytes) -> str:
    parts = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        hex_part = " ".join(f"{b:02x}" for b in chunk)
        ascii_part = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        parts.append(f"  {i:04x}  {hex_part:<48}  {ascii_part}")
    return "\n".join(parts)


def _type_name(t: int) -> str:
    return {0: "GET ", 1: "SET ", 2: "TRAP", 3: "RESP"}.get(t, f"?{t:02d} ")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="c4amp-sniff",
        description="Capture and decode C4 MIB UDP traffic.",
    )
    parser.add_argument(
        "-p", "--port", type=int, default=AMP_PORT, metavar="PORT",
        help=f"UDP port to listen on (default: {AMP_PORT})",
    )
    parser.add_argument(
        "-i", "--iface", default="0.0.0.0", metavar="IP",
        help="Interface IP to bind (default: 0.0.0.0)",
    )
    parser.add_argument(
        "-r", "--raw", action="store_true",
        help="Print hex dump of each packet",
    )
    parser.add_argument(
        "-f", "--filter", dest="oid_filter", default="", metavar="OID",
        help="Only show packets whose OID contains this substring",
    )
    parser.add_argument(
        "-n", "--count", type=int, default=0, metavar="N",
        help="Stop after N packets (0 = unlimited)",
    )
    args = parser.parse_args(argv)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except AttributeError:
        pass
    sock.bind((args.iface, args.port))
    sock.settimeout(0.5)

    print(
        f"Listening on {args.iface}:{args.port} — Ctrl-C to stop.",
        file=sys.stderr,
    )

    count = 0
    try:
        while True:
            try:
                data, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue

            mib_type, oid, params = decode(data)

            if args.oid_filter and args.oid_filter.lower() not in oid.lower():
                continue

            ts = time.strftime("%H:%M:%S")
            param_str = " ".join(f"0x{p:02x}({p})" for p in params) or "(none)"
            type_tag = f"[{_type_name(mib_type)}]"

            print(f"{ts}  {addr[0]:<15}  {type_tag}  {oid:<30}  params: {param_str}")

            if args.raw:
                print(_hex_dump(data))

            count += 1
            if args.count and count >= args.count:
                break

    except KeyboardInterrupt:
        print(f"\nCaptured {count} packet(s).", file=sys.stderr)
    finally:
        sock.close()


if __name__ == "__main__":
    main()
