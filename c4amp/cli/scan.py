"""
c4amp-scan — discover Control4 amps on the LAN via SDDP.

Usage:
    c4amp-scan [options]

Options:
    -t, --timeout SECS   How long to listen for replies (default 3)
    -a, --all            Show all SDDP devices, not just amps
    -j, --json           Output JSON instead of a table
    -I, --iface IP       Source interface IP (default: OS chooses)
"""

from __future__ import annotations

import argparse
import json
import sys

from ..sddp import scan, scan_amps
from ..transport import AMP_PORT


def _print_table(devices: list[dict]) -> None:
    if not devices:
        print("No devices found.")
        return

    col_keys = ["_addr", "type", "manufacturer", "model", "driver", "from"]
    col_heads = ["IP", "Type", "Manufacturer", "Model", "Driver", "From"]

    rows = []
    for d in devices:
        rows.append([d.get(k, "") for k in col_keys])

    widths = [max(len(h), max((len(r[i]) for r in rows), default=0))
              for i, h in enumerate(col_heads)]

    sep = "  ".join("-" * w for w in widths)
    header = "  ".join(h.ljust(widths[i]) for i, h in enumerate(col_heads))

    print(header)
    print(sep)
    for row in rows:
        print("  ".join(v.ljust(widths[i]) for i, v in enumerate(row)))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="c4amp-scan",
        description="Discover Control4 amps (and other devices) via SDDP.",
    )
    parser.add_argument(
        "-t", "--timeout", type=float, default=3.0,
        metavar="SECS",
        help="Seconds to listen for replies (default: 3)",
    )
    parser.add_argument(
        "-a", "--all", dest="all_devices", action="store_true",
        help="Show all SDDP devices, not just amps",
    )
    parser.add_argument(
        "-j", "--json", dest="use_json", action="store_true",
        help="Output JSON",
    )
    parser.add_argument(
        "-I", "--iface", default="",
        metavar="IP",
        help="Local interface IP to use for multicast",
    )
    args = parser.parse_args(argv)

    print(f"Scanning for {'all SDDP devices' if args.all_devices else 'C4 amps'} "
          f"({args.timeout:.1f}s)…", file=sys.stderr)

    if args.all_devices:
        devices = scan(timeout=args.timeout, iface=args.iface)
    else:
        devices = scan_amps(timeout=args.timeout, iface=args.iface)

    if args.use_json:
        print(json.dumps(devices, indent=2))
    else:
        _print_table(devices)

    # Print hint: direct UDP control is on AMP_PORT
    if not args.all_devices and devices:
        ips = [d["_addr"] for d in devices]
        print(
            f"\nFound {len(devices)} amp(s). Connect with:",
            file=sys.stderr,
        )
        for ip in ips:
            print(f"  c4amp-gui --host {ip}", file=sys.stderr)
            print(f"  python -c \"from c4amp import C4Amp; amp = C4Amp('{ip}').open()\"",
                  file=sys.stderr)


if __name__ == "__main__":
    main()
