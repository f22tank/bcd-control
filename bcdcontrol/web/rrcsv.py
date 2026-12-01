"""Parse RadioReference trunked-system CSV exports (sites and talkgroups).

RadioReference offers CSV downloads of a trunked system's sites (``trs_sites_<sid>.csv``)
and talkgroups (``trs_tg_<sid>.csv``). Columns are matched by header name, case-insensitive,
so reordered or extra columns are fine.

Sites::

    RFSS,Site Dec,Site Hex,Site NAC,Description,County Name,Lat,Lon,Range,Frequencies
    1,001,1,19F,"Richmond","Chesterfield",37.5,-77.5,30,151.152500c,152.037500c,159.112500

Frequencies run from the ``Frequencies`` column to the end of the row; a ``c`` suffix marks a
control channel (``a`` an alternate control channel).

Talkgroups::

    Decimal,Hex,Alpha Tag,Mode,Description,Tag,Category

Mode is RadioReference's: A analog, D digital, T TDMA, E encrypted, combined (``DE``).
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from typing import Any, Literal

MAX_ROWS = 50_000
FREQ_RE = re.compile(r"^(\d{2,4}(?:\.\d+)?)\s*([ca]?)$", re.IGNORECASE)

Kind = Literal["sites", "talkgroups"]


class ParseError(ValueError):
    """The file is not a RadioReference sites or talkgroups export."""


@dataclass
class SiteRow:
    rfss: int
    site_num: int
    nac: str
    name: str
    county: str
    lat: float | None
    lon: float | None
    range_mi: float | None
    frequencies: list[dict[str, Any]]


@dataclass
class TalkgroupRow:
    tgid: int
    alpha_tag: str
    mode: str
    description: str
    tag: str
    category: str


@dataclass
class Parsed:
    kind: Kind
    sites: list[SiteRow] = field(default_factory=list)
    talkgroups: list[TalkgroupRow] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.sites) if self.kind == "sites" else len(self.talkgroups)


def _norm(h: str) -> str:
    return re.sub(r"\s+", " ", h.strip().lstrip("﻿").lower())


def _find(header: list[str], *names: str) -> int | None:
    for n in names:
        if n in header:
            return header.index(n)
    return None


def _cell(row: list[str], i: int | None, limit: int) -> str:
    if i is None or i >= len(row):
        return ""
    return row[i].strip()[:limit]


def _float(text: str) -> float | None:
    try:
        return float(text)
    except ValueError:
        return None


def detect(header: list[str]) -> Kind:
    h = [_norm(x) for x in header]
    if "frequencies" in h and ("site dec" in h or "site" in h):
        return "sites"
    if ("decimal" in h or "dec" in h or "hex" in h) and ("alpha tag" in h or "alpha" in h):
        return "talkgroups"
    raise ParseError(
        "Not a RadioReference sites or talkgroups CSV: expected a header with "
        "'Site Dec' and 'Frequencies', or 'Decimal' and 'Alpha Tag'"
    )


def parse(text: str) -> Parsed:
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        raise ParseError("The file is empty")
    if len(rows) > MAX_ROWS + 1:
        raise ParseError(f"Too many rows (more than {MAX_ROWS})")
    header = [_norm(x) for x in rows[0]]
    kind = detect(header)
    out = Parsed(kind=kind)
    if kind == "sites":
        _parse_sites(header, rows[1:], out)
    else:
        _parse_talkgroups(header, rows[1:], out)
    if not out.count:
        raise ParseError(f"No usable {kind} rows in the file")
    return out


def _parse_sites(header: list[str], rows: list[list[str]], out: Parsed) -> None:
    i_rfss = _find(header, "rfss")
    i_dec = _find(header, "site dec", "site")
    i_hex = _find(header, "site hex")
    i_nac = _find(header, "site nac", "nac")
    i_name = _find(header, "description", "name", "site name")
    i_county = _find(header, "county name", "county")
    i_lat = _find(header, "lat", "latitude")
    i_lon = _find(header, "lon", "long", "longitude")
    i_range = _find(header, "range")
    i_freq = header.index("frequencies")
    seen: set[tuple[int, int, str]] = set()
    for n, row in enumerate(rows, start=2):
        dec = _cell(row, i_dec, 16)
        try:
            site = int(dec) if dec else int(_cell(row, i_hex, 16), 16)
        except ValueError:
            out.warnings.append(f"line {n}: no site number, skipped")
            continue
        rfss_text = _cell(row, i_rfss, 8)
        rfss = int(rfss_text) if rfss_text.isdigit() else 1
        name = _cell(row, i_name, 128) or f"Site {rfss}-{site:03d}"
        key = (rfss, site, name.lower())
        if key in seen:
            out.warnings.append(f"line {n}: duplicate site {rfss}-{site:03d} {name}, skipped")
            continue
        seen.add(key)
        freqs: list[dict[str, Any]] = []
        for cell in row[i_freq:]:
            cell = cell.strip()
            if not cell:
                continue
            m = FREQ_RE.match(cell)
            mhz = float(m.group(1)) if m else 0.0
            if not m or not 25 <= mhz <= 1300:
                out.warnings.append(f"line {n}: frequency {cell!r} not understood, skipped")
                continue
            freqs.append({"hz": round(mhz * 1_000_000), "control": bool(m.group(2))})
        out.sites.append(
            SiteRow(
                rfss=rfss,
                site_num=site,
                nac=_cell(row, i_nac, 8).upper(),
                name=name,
                county=_cell(row, i_county, 128),
                lat=_float(_cell(row, i_lat, 32)),
                lon=_float(_cell(row, i_lon, 32)),
                range_mi=_float(_cell(row, i_range, 32)),
                frequencies=freqs,
            )
        )


def _parse_talkgroups(header: list[str], rows: list[list[str]], out: Parsed) -> None:
    i_dec = _find(header, "decimal", "dec", "tgid", "talkgroup")
    i_hex = _find(header, "hex")
    i_alpha = _find(header, "alpha tag", "alpha", "alphatag")
    i_mode = _find(header, "mode")
    i_desc = _find(header, "description")
    i_tag = _find(header, "tag")
    i_cat = _find(header, "category", "group")
    by_tgid: dict[int, TalkgroupRow] = {}
    for n, row in enumerate(rows, start=2):
        dec = _cell(row, i_dec, 16)
        try:
            tgid = int(dec) if dec else int(_cell(row, i_hex, 16), 16)
        except ValueError:
            out.warnings.append(f"line {n}: no talkgroup ID, skipped")
            continue
        if not 0 < tgid < 2**31:
            out.warnings.append(f"line {n}: talkgroup ID {tgid} out of range, skipped")
            continue
        if tgid in by_tgid:
            out.warnings.append(f"line {n}: talkgroup {tgid} listed twice, the last one is kept")
        by_tgid[tgid] = TalkgroupRow(
            tgid=tgid,
            alpha_tag=_cell(row, i_alpha, 64),
            # Case matters: "E" is encrypted, a lower-case "e" only partly encrypted.
            mode=_cell(row, i_mode, 8),
            description=_cell(row, i_desc, 255),
            tag=_cell(row, i_tag, 64),
            category=_cell(row, i_cat, 128),
        )
    out.talkgroups = list(by_tgid.values())
