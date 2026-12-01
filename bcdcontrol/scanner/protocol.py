"""Uniden XT-series remote command protocol (BCD996XT / BCD396XT family).

Commands are ASCII, comma separated, terminated by CR; every response echoes the command
name. The subset used here comes from Uniden's published XT remote command reference:

    MDL                 -> MDL,BCD996XT
    VER                 -> VER,Version 1.xx.xx
    GLG                 -> GLG,FRQ/TGID,MOD,ATT,CTCSS/DCS,NAME1,NAME2,NAME3,SQL,MUT,
                           SYS_TAG,CHAN_TAG,P25NAC   (all empty when idle)
    STS                 -> STS,DSP_FORM,L1_CHAR,L1_MODE,...,SQL,MUT,RSV,WAT,LED1,LED2,
                           SIG_LVL,BK_COLOR,BK_DIMMER
    PWR                 -> PWR,RSSI,FRQ
    KEY,code,mode       -> KEY,OK      (mode P = press)
    VOL / VOL,n         -> VOL,n / VOL,OK
    SQL / SQL,n         -> SQL,n / SQL,OK

Errors come back as "ERR" or "<CMD>,NG". See docs/hardware/uniden-bcd996xt.md for which
parts have been confirmed on hardware.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

#: Key codes accepted by KEY (front-panel buttons and the scroll control).
KEY_CODES = {
    "M": "Menu",
    "F": "Func",
    "H": "Hold",
    "S": "Scan/Search",
    "L": "L/O",
    "E": "E/Yes",
    ".": ". / No",
    "<": "Knob left",
    ">": "Knob right",
    "^": "Knob push",
    **{str(d): str(d) for d in range(10)},
}

_FREQ_RE = re.compile(r"^\d{8}$")


class ProtocolError(Exception):
    pass


def check(command: str, response: str) -> list[str]:
    """Split a response and confirm it answers `command`."""
    name = command.split(",", 1)[0]
    parts = response.strip().split(",")
    if parts[0] == "ERR" or parts[-1] == "NG" or parts[0] != name:
        raise ProtocolError(f"{command!r} rejected: {response.strip()!r}")
    return parts[1:]


def parse_frequency(field: str) -> int | None:
    """XT frequencies are 8 digits in units of 100 Hz: 01544300 -> 154.4300 MHz."""
    return int(field) * 100 if _FREQ_RE.match(field) else None


def format_frequency(hz: int) -> str:
    """Front-panel digits for direct entry, e.g. 154430000 -> '154.43'."""
    mhz = f"{hz / 1_000_000:.4f}".rstrip("0").rstrip(".")
    return mhz


@dataclass
class Reception:
    """Decoded GLG response: what the scanner is stopped on, if anything."""

    frequency_hz: int | None = None
    talkgroup: str | None = None
    modulation: str | None = None
    system: str | None = None
    group_name: str | None = None
    channel: str | None = None
    squelch_open: bool = False
    muted: bool = False
    nac: str | None = None

    @property
    def active(self) -> bool:
        return bool(self.frequency_hz or self.talkgroup or self.system or self.channel)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_glg(response: str) -> Reception:
    f = check("GLG", response)
    f += [""] * (12 - len(f))
    frq = f[0].strip()
    freq = parse_frequency(frq)
    return Reception(
        frequency_hz=freq,
        talkgroup=frq if frq and freq is None else None,
        modulation=f[1].strip() or None,
        system=f[4].strip() or None,
        group_name=f[5].strip() or None,
        channel=f[6].strip() or None,
        squelch_open=f[7].strip() == "1",
        muted=f[8].strip() == "1",
        nac=f[11].strip() or None,
    )


@dataclass
class Display:
    lines: list[str]
    squelch_open: bool
    signal: int | None


def parse_sts(response: str) -> Display:
    f = check("STS", response)
    if not f:
        raise ProtocolError("empty STS")
    count = len(f[0])  # DSP_FORM has one digit per display line
    lines = [f[1 + 2 * i] if 1 + 2 * i < len(f) else "" for i in range(count)]
    tail = f[1 + 2 * count :]
    sig: int | None = None
    if len(tail) > 6 and tail[6].strip().isdigit():
        sig = int(tail[6])
    return Display(
        lines=[ln.rstrip() for ln in lines],
        squelch_open=bool(tail) and tail[0].strip() == "1",
        signal=sig,
    )


def parse_pwr(response: str) -> int | None:
    f = check("PWR", response)
    return int(f[0]) if f and f[0].strip().isdigit() else None


def parse_level(command: str, response: str) -> int:
    f = check(command, response)
    if not f or not f[0].strip().isdigit():
        raise ProtocolError(f"bad {command} response {response!r}")
    return int(f[0])


def key_sequence_for_frequency(hz: int) -> list[str]:
    """KEY commands that enter a frequency then press Hold (direct frequency entry)."""
    keys = [c for c in format_frequency(hz)]
    return [f"KEY,{k},P" for k in keys] + ["KEY,H,P"]
