"""
c4amp — Control4 Multi Channel Amplifier Python library.

Quick start::

    from c4amp import C4Amp

    with C4Amp("192.168.1.50") as amp:
        amp.input_select(zone=1, inp=2)
        amp.volume_set(zone=1, level=60)
        amp.mute_off(zone=1)
"""

from .amp import C4Amp
from .transport import MIBType, OIDS, decode, encode

__all__ = ["C4Amp", "MIBType", "OIDS", "encode", "decode"]
