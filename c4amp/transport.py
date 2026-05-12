"""
c4amp.transport
~~~~~~~~~~~~~~~
Wire-level C4 MIB packet encode / decode.

WIRE FORMAT (verified from amp3_ip_control4.c4l and c4ampcap.pcapng):
    CRLF-terminated ASCII over UDP:8750

        "0<TYPE><SEQ> <OID> <P1HEX> <P2HEX>...\r\n"

    TYPE:   g=GET  s=SET  t=TRAP(device→host)  r=RESPONSE
    SEQ:    4 hex digits chosen by the requester; responses echo it.
    Params: lower/upper-case hex byte tokens separated by spaces.

    Examples:
        SET chvol=-50 (0xCE) on output 1:  "0s0001 c4.amp.chvol 01 ce\r\n"
        SET mute OFF on output 3:          "0s0002 c4.amp.mute 03 00\r\n"
        GET aggregate mute status:         "0g0003 c4.amp.amut\r\n"

    Response examples:
        "0r0003 000 c4.amp.amut 00 00 00 00 00 00 00 00\r\n"
        "0r0004 e00\r\n"
        "0t0125 sa c4.amp.out 02 02 \r\n"
"""

from __future__ import annotations
from dataclasses import dataclass, field
from typing import Iterable, List, Tuple

AMP_PORT = 8750


class MIBType:
    GET      = 0
    SET      = 1
    TRAP     = 2
    RESPONSE = 3

    _names = {0: "GET", 1: "SET", 2: "TRAP", 3: "RESP"}
    _chars = {0: "g", 1: "s", 2: "t", 3: "r"}
    _from_chars = {v: k for k, v in _chars.items()}

    @classmethod
    def name(cls, t: int) -> str:
        return cls._names.get(t, f"?{t}")

    @classmethod
    def char(cls, t: int) -> str:
        return cls._chars[t]

    @classmethod
    def from_char(cls, c: str) -> int:
        return cls._from_chars.get(c.lower(), -1)


@dataclass(slots=True)
class MIBPacket:
    """Parsed C4 MIB packet."""

    mib_type: int
    sequence: int
    oid: str
    params: List[int] = field(default_factory=list)
    status: str = ""
    trap_source: str = ""
    raw: str = ""
    param_tokens: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status in ("", "000", "sa")


def signed_byte(value: int) -> int:
    """Return *value* interpreted as a signed 8-bit integer."""
    value &= 0xFF
    return value - 0x100 if value & 0x80 else value


def amp_volume_to_percent(raw: int) -> int:
    """Convert the amp's signed channel-volume byte to 0–100."""
    return max(0, min(100, signed_byte(raw) + 100))


def percent_to_amp_volume(level: int) -> int:
    """Convert a 0–100 volume level to the amp's signed raw byte."""
    level = max(0, min(100, int(level)))
    return (level - 100) & 0xFF


def _format_param(param: int | str) -> str:
    if isinstance(param, str):
        return param
    return f"{param & 0xFF:02x}"


def _hex_token_to_bytes(token: str) -> List[int]:
    token = token.strip()
    if not token:
        return []
    if token.startswith('"') and token.endswith('"'):
        return []
    if len(token) % 2:
        return []
    try:
        return [int(token[i:i + 2], 16) for i in range(0, len(token), 2)]
    except ValueError:
        return []


def encode(mib_type: int, oid: str, *params: int | str, sequence: int = 0) -> bytes:
    """
    Build a C4 MIB UDP payload.

    Parameters are single-byte integers (unsigned), encoded as 2-char hex
    and space-separated after the OID. The packet is CRLF-terminated.

    >>> encode(MIBType.SET, "c4.amp.chvol", 1, 0xCE, sequence=1)
    b'0s0001 c4.amp.chvol 01 ce\\r\\n'
    >>> encode(MIBType.GET, "c4.amp.amut", sequence=2)
    b'0g0002 c4.amp.amut\\r\\n'
    """
    type_char = MIBType.char(mib_type)
    body = f"0{type_char}{sequence & 0xFFFF:04x} {oid}"
    if params:
        body += " " + " ".join(_format_param(p) for p in params)
    return body.encode("ascii") + b"\r\n"


def decode_packet(data: bytes) -> MIBPacket:
    """Parse a received C4 MIB packet into a :class:`MIBPacket`."""
    text = data.rstrip(b"\x00\r\n ").decode("ascii", errors="replace")
    tokens = text.split()
    if not tokens:
        return MIBPacket(-1, -1, "", raw=text)

    head = tokens[0]
    if len(head) >= 3 and head[0] == "0":
        mib_type = MIBType.from_char(head[1])
        try:
            sequence = int(head[2:], 16)
        except ValueError:
            sequence = -1
        status = ""
        trap_source = ""
        oid = ""
        param_tokens: List[str] = []

        if mib_type in (MIBType.GET, MIBType.SET):
            if len(tokens) >= 2:
                oid = tokens[1]
                param_tokens = tokens[2:]
        elif mib_type == MIBType.RESPONSE:
            if len(tokens) >= 2:
                status = tokens[1]
            if len(tokens) >= 3 and tokens[2].startswith("c4."):
                oid = tokens[2]
                param_tokens = tokens[3:]
        elif mib_type == MIBType.TRAP:
            if len(tokens) >= 2:
                status = trap_source = tokens[1]
            if len(tokens) >= 3:
                oid = tokens[2]
                param_tokens = tokens[3:]

        params: List[int] = []
        for token in param_tokens:
            params.extend(_hex_token_to_bytes(token))
        return MIBPacket(
            mib_type=mib_type,
            sequence=sequence,
            oid=oid,
            params=params,
            status=status,
            trap_source=trap_source,
            raw=text,
            param_tokens=param_tokens,
        )

    # Legacy parser fallback for early reverse-engineering notes.
    mib_type, oid, params = _decode_legacy(data)
    return MIBPacket(mib_type, -1, oid, params, raw=text)


def decode(data: bytes) -> Tuple[int, str, List[int]]:
    """
    Parse a received C4 MIB packet.

    Returns ``(mib_type, oid, [param_byte, ...])``.
    Returns ``(-1, raw_text, [])`` if the format is unrecognised.
    For response errors / ACKs with no OID, ``oid`` is an empty string.
    """
    packet = decode_packet(data)
    return packet.mib_type, packet.oid, packet.params


def _decode_legacy(data: bytes) -> Tuple[int, str, List[int]]:
    """
    Parse the obsolete colon/dot format used by early project notes.

    Boundary rule: all known Control4 OIDs have exactly 3 dot-separated
    segments (``c4.amp.XXXX``).  The first 3 parts are always treated as
    the OID; further parts that are exactly 2 hex characters are params.
    Non-hex parts beyond the third segment are appended to the OID.
    """
    text = data.rstrip(b"\x00\r\n").decode("ascii", errors="replace")
    if ":" not in text:
        return -1, text, []
    type_str, rest = text.split(":", 1)
    parts = rest.split(".")

    _hex = frozenset("0123456789abcdefABCDEF")

    oid_parts: List[str] = []
    params: List[int] = []
    oid_done = False

    for i, part in enumerate(parts):
        is_hex_byte = len(part) == 2 and all(c in _hex for c in part)
        if not oid_done:
            if i < 3:
                # First 3 segments are always the OID (c4.amp.XXXX)
                oid_parts.append(part)
            elif is_hex_byte:
                oid_done = True
                params.append(int(part, 16))
            else:
                oid_parts.append(part)
        else:
            if is_hex_byte:
                params.append(int(part, 16))

    try:
        mib_type = int(type_str)
    except ValueError:
        mib_type = -1
    return mib_type, ".".join(oid_parts), params


# ---------------------------------------------------------------------------
# OID reference table
# ---------------------------------------------------------------------------

OIDS: dict[str, str] = {
    "c4.amp.avol":     "Aggregate zone volume bytes (signed raw + 100 = 0–100)",
    "c4.amp.chvol":    "Single channel volume: params = zone, signed raw byte",
    "c4.amp.vlim":     "Volume limit",
    "c4.amp.mute":     "Set/toggle mute: params = zone, 1 on / 0 off",
    "c4.amp.amut":     "Aggregate mute status: one byte per zone",
    "c4.amp.in":       "Input select (proxy)",
    "c4.amp.ain":      "Aggregate input select: one input byte per zone",
    "c4.amp.out":      "Set/trap output routing: params = zone, input",
    "c4.amp.abss":     "Bass level  signed byte (0xF6=−10 … 0x0A=+10)",
    "c4.amp.atrb":     "Treble level signed byte",
    "c4.amp.abal":     "Balance signed byte",
    "c4.amp.igain":    "Input gain trim",
    "c4.amp.audio":    "Audio signal sense",
    "c4.amp.digi":     "Digital input: 1=on, 0=off",
    "c4.amp.conf":     "Config / input lock",
    "c4.amp.psave":    "Green mode / power save",
    "c4.amp.eq":       "EQ settings block",
    "c4.amp.pbass":    "Parametric bass band",
    "c4.amp.ptreble":  "Parametric treble band",
    "c4.amp.bassfreq": "Bass frequency index",
    "c4.amp.trebfreq": "Treble frequency index",
    "c4.amp.bassgain": "Bass gain value",
    "c4.amp.trebgain": "Treble gain value",
    "c4.amp.tone":     "Tone control enable",
}
