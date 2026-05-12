# c4amp

Direct UDP control library + CLI tools + GUI for the **Control4 C4-16AMP3-B**
("Multi Channel Amplifier v3-16"), reverse-engineered from `amp3_ip_control4.c4l`.

No Control4 Director required. The GUI uses DearPyGui.

---

## Install

```bash
pip install -e .
```

Or use without installing:
```bash
python -m c4amp.gui.matrix --host 192.168.1.50
```

---

## Library

```python
from c4amp import C4Amp

with C4Amp("192.168.1.50") as amp:
    amp.input_select(zone=1, inp=3)   # route input 3 → zone 1
    amp.input_disconnect(zone=1)      # remove routing from zone 1
    amp.volume_set(zone=1, level=65)
    amp.mute_off(zone=1)
    amp.bass_set(zone=1, db=2)
    amp.treble_set(zone=1, db=-1)
```

---

## CLI tools

### c4amp-scan — discover amps via SDDP
```
c4amp-scan              # list C4 amps on LAN
c4amp-scan --all        # list all SDDP devices
c4amp-scan --json       # JSON output
c4amp-scan -t 5         # listen for 5 seconds
```

### c4amp-sniff — decode live UDP traffic on port 8750
```
c4amp-sniff             # decode all packets
c4amp-sniff -r          # + raw hex dump
c4amp-sniff -f avol     # filter by OID substring
c4amp-sniff -n 20       # stop after 20 packets
```

---

## GUI

```
c4amp-gui --host 192.168.1.50
```

* 8-zone × 8-input routing matrix — click a button to route; click the active button again to disconnect
* Per-zone volume slider + mute toggle
* Bass / Treble / Balance spinboxes for selected zone
* SDDP "Scan LAN" button — click to connect
* Auto-polls amp every 5 s

---

## Protocol notes

**Wire format** (verified from the driver binary and `c4ampcap.pcapng`):

```
0<TYPE><SEQ> <OID> <P1HEX> <P2HEX>...\r\n
```

| TYPE | Meaning |
|------|---------|
| g    | GET     |
| s    | SET     |
| t    | TRAP (device→host) |
| r    | RESPONSE |

`SEQ` is a 4-character hex request id. Params are hex byte tokens separated by spaces.
Packet is CRLF-terminated ASCII, sent via UDP to port **8750**.

Useful OIDs:

* `c4.amp.chvol <zone> <raw>` — set/query one zone volume (`raw` is signed dB-ish byte; displayed volume is `raw + 100`).
* `c4.amp.avol` — query all zone volumes.
* `c4.amp.mute <zone> <00|01>` — set mute off/on.
* `c4.amp.amut` — query all mute states.
* `c4.amp.out <zone> <input>` — route input (1-8) to output zone. Send `input=0` to disconnect all routing.
* `c4.amp.ain` — query all active inputs (0 = disconnected).

Discovery may use Control4 SDDP or legacy SSDP/UPnP announcements. The amp advertises
`LOCATION: <ip>:8750` and `ST: c4:v3_16chanamp:c4-16amp3-b`.
