"""
c4amp.amp
~~~~~~~~~
High-level Python client for the Control4 Multi Channel Amplifier v3-16
(model C4-16AMP3-B, driver amp3_ip_control4).

Uses direct UDP on port 8750 — no C4 Director required.
"""

from __future__ import annotations

import socket
import threading
import time
from typing import Callable, Iterable, List, Optional, Tuple

from .transport import (
    AMP_PORT,
    MIBPacket,
    MIBType,
    amp_volume_to_percent,
    decode,
    decode_packet,
    encode,
    OIDS,
    percent_to_amp_volume,
)


class C4Amp:
    """
    UDP client for a single C4-16AMP3-B unit.

    Parameters
    ----------
    host:
        IP address (or hostname) of the amplifier.
    port:
        UDP control port (default 8750).
    timeout:
        Socket receive timeout in seconds.  None = blocking forever.
    """

    def __init__(
        self,
        host: str,
        port: int = AMP_PORT,
        timeout: float = 0.5,
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._seq = 0
        self._io_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Socket lifecycle
    # ------------------------------------------------------------------

    def open(self) -> "C4Amp":
        """Open the UDP socket (idempotent)."""
        if self._sock is None:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(self.timeout)
            self._sock = s
        return self

    def close(self) -> None:
        """Close the UDP socket."""
        if self._sock:
            self._sock.close()
            self._sock = None

    def __enter__(self) -> "C4Amp":
        return self.open()

    def __exit__(self, *_) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Raw send / recv
    # ------------------------------------------------------------------

    def _send(self, data: bytes) -> None:
        if self._sock is None:
            raise RuntimeError("Socket not open — use open() or 'with' statement")
        self._sock.sendto(data, (self.host, self.port))

    def _recv(self) -> Optional[bytes]:
        """Receive one UDP datagram; return None on timeout."""
        assert self._sock is not None
        try:
            data, _ = self._sock.recvfrom(4096)
            return data
        except socket.timeout:
            return None

    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFFFF
        if self._seq == 0:
            self._seq = 1
        return self._seq

    def _recv_packet(self) -> Optional[MIBPacket]:
        """Receive and parse one UDP datagram; return None on timeout."""
        raw = self._recv()
        if raw is None:
            return None
        return decode_packet(raw)

    def _request_packet(
        self,
        mib_type: int,
        oid: str,
        *params: int,
        wait_for_response: bool = True,
    ) -> Optional[MIBPacket]:
        """Send a MIB request and optionally wait for the matching response."""
        seq = self._next_seq()
        data = encode(mib_type, oid, *params, sequence=seq)
        with self._io_lock:
            self._send(data)
            if not wait_for_response:
                return None
            deadline = time.monotonic() + (self.timeout if self.timeout is not None else 30.0)
            while time.monotonic() < deadline:
                packet = self._recv_packet()
                if packet is None:
                    return None
                if packet.mib_type == MIBType.RESPONSE and packet.sequence == seq:
                    return packet
        return None

    def _request(self, data: bytes, wait_for_response: bool = True) -> Optional[Tuple[int, str, List[int]]]:
        """
        Send raw *data* and optionally wait for one parsed response.

        This is retained for callers that build packets manually. New code
        should use :meth:`get` / :meth:`set` so sequence matching works.
        """
        with self._io_lock:
            self._send(data)
            if not wait_for_response:
                return None
            packet = self._recv_packet()
        if packet is None:
            return None
        return packet.mib_type, packet.oid, packet.params

    # ------------------------------------------------------------------
    # Low-level helpers
    # ------------------------------------------------------------------

    def get(self, oid: str, *params: int) -> Optional[Tuple[int, str, List[int]]]:
        """Send a GET for *oid* and return the parsed response tuple."""
        packet = self._request_packet(MIBType.GET, oid, *params)
        if packet is None:
            return None
        return packet.mib_type, packet.oid, packet.params

    def get_packet(self, oid: str, *params: int) -> Optional[MIBPacket]:
        """Send a GET for *oid* and return the parsed response packet."""
        return self._request_packet(MIBType.GET, oid, *params)

    def set(self, oid: str, *params: int) -> Optional[MIBPacket]:
        """Send a SET and return the ACK packet, if received."""
        return self._request_packet(MIBType.SET, oid, *params)

    # ------------------------------------------------------------------
    # Zone addressing helpers
    # ------------------------------------------------------------------

    #  The amp uses 1-based zone (output) and input numbering.
    @staticmethod
    def _zone(z: int) -> int:
        if not 1 <= z <= 8:
            raise ValueError(f"Zone must be 1-8, got {z}")
        return z

    @staticmethod
    def _input(i: int) -> int:
        if not 1 <= i <= 8:
            raise ValueError(f"Input must be 1-8, got {i}")
        return i

    @staticmethod
    def _volume(v: int) -> int:
        if not 0 <= v <= 100:
            raise ValueError(f"Volume must be 0-100, got {v}")
        return v

    @staticmethod
    def _tone(t: int) -> int:
        """Clamp tone (bass/treble/balance) to −10…+10, encode as signed byte."""
        t = max(-10, min(10, t))
        return t & 0xFF  # two's complement for negative values

    # ------------------------------------------------------------------
    # Volume
    # ------------------------------------------------------------------

    def volume_set(self, zone: int, level: int) -> None:
        """Set zone *zone* volume to *level* (0–100)."""
        self.set("c4.amp.chvol", self._zone(zone), percent_to_amp_volume(self._volume(level)))

    def volume_get(self, zone: int) -> Optional[int]:
        """Query volume for *zone*; return level 0-100 or None on timeout."""
        r = self.get("c4.amp.chvol", self._zone(zone))
        if r and len(r[2]) >= 2:
            return amp_volume_to_percent(r[2][1])
        return None

    def volume_up(self, zone: int, step: int = 5) -> None:
        v = self.volume_get(zone)
        if v is not None:
            self.volume_set(zone, min(100, v + step))

    def volume_down(self, zone: int, step: int = 5) -> None:
        v = self.volume_get(zone)
        if v is not None:
            self.volume_set(zone, max(0, v - step))

    # ------------------------------------------------------------------
    # Mute
    # ------------------------------------------------------------------

    def mute_on(self, zone: int) -> None:
        self.set("c4.amp.mute", self._zone(zone), 0x01)

    def mute_off(self, zone: int) -> None:
        self.set("c4.amp.mute", self._zone(zone), 0x00)

    def mute_toggle(self, zone: int) -> None:
        """Toggle mute via the proxy OID (no param needed)."""
        self.set("c4.amp.mute", self._zone(zone))

    # ------------------------------------------------------------------
    # Input select
    # ------------------------------------------------------------------

    def input_select(self, zone: int, inp: int) -> None:
        """Route input *inp* (1-8) to output zone *zone* (1-8)."""
        self.set("c4.amp.out", self._zone(zone), self._input(inp))

    def input_disconnect(self, zone: int) -> None:
        """Remove all routing from output zone *zone* (send input 0)."""
        self.set("c4.amp.out", self._zone(zone), 0x00)

    def input_get(self, zone: int) -> Optional[int]:
        """Query active input for *zone*; return 1-8, 0 if disconnected, or None on timeout."""
        zone = self._zone(zone)
        r = self.get("c4.amp.ain")
        if r and len(r[2]) >= zone:
            return r[2][zone - 1]
        return None

    # ------------------------------------------------------------------
    # Tone controls
    # ------------------------------------------------------------------

    def bass_set(self, zone: int, db: int) -> None:
        """Set bass for *zone* to *db* in range −10…+10."""
        self.set("c4.amp.abss", self._zone(zone), self._tone(db))

    def treble_set(self, zone: int, db: int) -> None:
        """Set treble for *zone* to *db* in range −10…+10."""
        self.set("c4.amp.atrb", self._zone(zone), self._tone(db))

    def balance_set(self, zone: int, db: int) -> None:
        """Set balance for *zone* to *db* in range −10(L)…+10(R)."""
        self.set("c4.amp.abal", self._zone(zone), self._tone(db))

    # ------------------------------------------------------------------
    # Power save
    # ------------------------------------------------------------------

    def power_save_on(self, zone: int) -> None:
        self.set("c4.amp.psave", self._zone(zone), 0x01)

    def power_save_off(self, zone: int) -> None:
        self.set("c4.amp.psave", self._zone(zone), 0x00)

    # ------------------------------------------------------------------
    # Bulk query
    # ------------------------------------------------------------------

    def query_all(self) -> List[Tuple[int, str, List[int]]]:
        """
        Query aggregate output state and collect responses.

        Returns decoded response tuples for volume, mute, input and tone
        aggregates. Each aggregate generally contains one byte per zone.
        """
        results: List[Tuple[int, str, List[int]]] = []
        for oid in ("c4.amp.avol", "c4.amp.amut", "c4.amp.ain", "c4.amp.abss", "c4.amp.atrb", "c4.amp.abal"):
            packet = self.get_packet(oid)
            if packet and packet.ok and packet.oid:
                results.append((packet.mib_type, packet.oid, packet.params))
        return results

    # ------------------------------------------------------------------
    # repr
    # ------------------------------------------------------------------

    def __repr__(self) -> str:
        state = "open" if self._sock else "closed"
        return f"<C4Amp host={self.host!r} port={self.port} [{state}]>"
