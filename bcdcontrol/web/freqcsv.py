"""Read conventional channels from a CSV file (RadioReference export, a spreadsheet, CHIRP...).

The header row names the columns; matching ignores case, spaces and punctuation:

- frequency: Frequency, Freq, Frequency (MHz), Output, RX Freq, Receive Frequency. MHz
  ("146.940", "146.940 MHz"), or Hz when it is a whole number above 1,000,000;
- name: Alpha Tag, Name, Callsign, Call (else Description, else the frequency);
- modulation: Mode, Modulation. AM, FM, FMN / NFM / NBFM (narrow FM); digital and unknown
  modes become AUTO, with a warning;
- group: Group, Tag, Category (optional; channels with the same group share a scanner group);
- description: Description, Comment, Notes, Location (kept as notes).

Tone columns (Tone, PL, CTCSS, DCS) are ignored: the BCD996XT doesn't keep tones set
remotely, so a warning says how many channels had one.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

MAX_ROWS = 2000
MODULATIONS = {"AM": "AM", "FM": "FM", "FMN": "NFM", "NFM": "NFM", "NBFM": "NFM", "AUTO": "AUTO"}

COLUMNS = {
    "frequency": ("frequency", "freq", "frequencymhz", "output", "rxfreq", "receivefrequency",
                  "rxfrequency"),
    "name": ("alphatag", "name", "callsign", "call"),
    "modulation": ("mode", "modulation"),
    "group": ("group", "tag", "category"),
    "description": ("description", "comment", "notes", "location"),
    "tone": ("tone", "pl", "ctcss", "dcs", "rtone", "tonefreq", "ctcssdcs"),
}  # fmt: skip


class CsvError(ValueError):
    pass


@dataclass
class Channel:
    hz: int
    name: str
    modulation: str
    group: str
    notes: str


@dataclass
class Parsed:
    channels: list[Channel] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _key(header: str) -> str:
    return re.sub(r"[^a-z0-9]", "", header.lower())


def parse_hz(value: str) -> int | None:
    text = value.strip().lower().replace("mhz", "").strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if "." not in text and number > 1_000_000:
        return int(number)
    return round(number * 1_000_000)


def parse(content: str) -> Parsed:
    rows = list(csv.reader(io.StringIO(content.lstrip("﻿"))))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        raise CsvError("the file is empty")
    header = [_key(h) for h in rows[0]]
    cols: dict[str, int] = {}
    for kind, names in COLUMNS.items():
        for name in names:
            if name in header:
                cols[kind] = header.index(name)
                break
    if "frequency" not in cols:
        raise CsvError("no frequency column (expected a header such as Frequency)")
    if len(rows) - 1 > MAX_ROWS:
        raise CsvError(f"too many rows ({len(rows) - 1}); at most {MAX_ROWS}")

    out = Parsed()
    toned = autos = bad = 0

    def cell(row: list[str], kind: str) -> str:
        i = cols.get(kind)
        return row[i].strip() if i is not None and i < len(row) else ""

    for row in rows[1:]:
        hz = parse_hz(cell(row, "frequency"))
        if hz is None or not 25_000_000 <= hz <= 1_300_000_000:
            bad += 1
            continue
        mode = cell(row, "modulation").upper()
        modulation = MODULATIONS.get(mode, "AUTO")
        if mode and mode not in MODULATIONS:
            autos += 1
        tone = cell(row, "tone")
        if tone and tone.lower() not in ("0", "none", "csq", "off"):
            toned += 1
        description = cell(row, "description")
        name = cell(row, "name") or description or f"{hz / 1e6:.4f}"
        out.channels.append(
            Channel(
                hz=hz,
                name=name[:64],
                modulation=modulation,
                group=cell(row, "group")[:64],
                notes=description[:255],
            )
        )
    if bad:
        out.warnings.append(
            f"{bad} row{'s' if bad != 1 else ''} without a frequency between 25 and 1300 MHz "
            "were skipped."
        )
    if autos:
        out.warnings.append(
            f"{autos} channel{'s' if autos != 1 else ''} had a mode the writer doesn't set "
            "(digital or unknown) and will use AUTO."
        )
    if toned:
        out.warnings.append(
            f"{toned} channel{'s' if toned != 1 else ''} had a CTCSS/DCS tone, which was "
            "ignored: the scanner doesn't keep tones set remotely. Set them on the scanner if "
            "you need them."
        )
    if not out.channels:
        raise CsvError("no channels with a usable frequency")
    return out
