"""Read a BCD996XT's programmed memory (systems, sites, groups, channels, talkgroups).

READ-ONLY. Every command sent is checked against `ALLOWED` before it goes to the scanner:
the program-mode enter/exit commands and the single-argument "get" forms of the memory
commands. Set, append, create and delete commands cannot be sent from here.

Field layouts are the response formats in Uniden's "BCD996XT Operation Specification",
section 7.13 Remote Command (firmware 1.04.00). Later firmware may append fields; extra
fields are kept under "extra". Index fields are cross-checked while walking the memory
chains, so a layout that doesn't match the spec stops the read with the raw line instead
of being misread.

Memory is a set of linked lists addressed by index (-1 = none):

    SIH -> system  --SIN.FWD_INDEX-->  next system
    conventional:  SIN.CHN_GRP_HEAD -> group (GIN) -> channel (CIN)
    trunked:       SIN.CHN_GRP_HEAD -> site (SIF)  -> frequency (TFQ)
                   TRN.TGID_GRP_HEAD -> group (GIN) -> talkgroup (TIN)
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Awaitable, Callable
from typing import Any

#: Commands this module may send. Anything else raises before reaching the scanner.
ALLOWED = re.compile(r"^(PRG|EPG|MEM|SIH|(SIN|TRN|GIN|CIN|TIN|SIF|TFQ),\d{1,6})$")
MAX_ITEMS = 60_000  # more than the scanner's ~45000 memory blocks

R = "RSV"
FIELDS: dict[str, list[str]] = {
    "MEM": ["MEMORY_USED", "SYS", "SITE", "CHN", "LOC"],
    "SIH": ["SYS_INDEX"],
    "SIN": [
        "SYS_TYPE", "NAME", "QUICK_KEY", "HLD", "LOUT", "DLY", R, R, R, R, R,
        "REV_INDEX", "FWD_INDEX", "CHN_GRP_HEAD", "CHN_GRP_TAIL", "SEQ_NO", "START_KEY",
        "RECORD", R, R, R, R, "NUMBER_TAG", "AGC_ANALOG", "AGC_DIGITAL", "P25WAITING",
        "PROTECT", R,
    ],
    "TRN": [
        "ID_SEARCH", "S_BIT", "END_CODE", "AFS", R, R, "EMG", "EMGL", "FMAP", "CTM_FMAP",
        R, R, R, R, R, R, R, R, R, R,
        "TGID_GRP_HEAD", "TGID_GRP_TAIL", "ID_LOUT_GRP_HEAD", "ID_LOUT_GRP_TAIL",
        "MOT_ID", "EMG_COLOR", "EMG_PATTERN", "P25NAC", "PRI_ID_SCAN",
    ],
    "SIF": [
        R, "NAME", "QUICK_KEY", "HLD", "LOUT", "MOD", "ATT", "C-CH", R, R,
        "REV_INDEX", "FWD_INDEX", "SYS_INDEX", "CHN_HEAD", "CHN_TAIL", "SEQ_NO", "START_KEY",
        "LATITUDE", "LONGITUDE", "RANGE", "GPS_ENABLE", R, "MOT_TYPE", "EDACS_TYPE",
        "P25WAITING", R,
    ],
    "TFQ": [
        "FRQ", "LCN", "LOUT", "REV_INDEX", "FWD_INDEX", "SYS_INDEX", "GRP_INDEX", "RECORD",
        "NUMBER_TAG", "VOL_OFFSET", R,
    ],
    "GIN": [
        "GRP_TYPE", "NAME", "QUICK_KEY", "LOUT", "REV_INDEX", "FWD_INDEX", "SYS_INDEX",
        "CHN_HEAD", "CHN_TAIL", "SEQ_NO", "LATITUDE", "LONGITUDE", "RANGE", "GPS_ENABLE",
    ],
    "CIN": [
        "NAME", "FRQ", "MOD", "CTCSS/DCS", "TLOCK", "LOUT", "PRI", "ATT", "ALT", "ALTL",
        "REV_INDEX", "FWD_INDEX", "SYS_INDEX", "GRP_INDEX", "RECORD", "AUDIO_TYPE", "P25NAC",
        "NUMBER_TAG", "ALT_COLOR", "ALT_PATTERN", "VOL_OFFSET",
    ],
    "TIN": [
        "NAME", "TGID", "LOUT", "PRI", "ALT", "ALTL", "REV_INDEX", "FWD_INDEX", "SYS_INDEX",
        "GRP_INDEX", "RECORD", "AUDIO_TYPE", "NUMBER_TAG", "ALT_COLOR", "ALT_PATTERN",
        "VOL_OFFSET",
    ],
}  # fmt: skip

SYSTEM_TYPES = {
    "CNV": "Conventional",
    "MOT": "Motorola",
    "EDC": "EDACS",
    "EDS": "EDACS SCAT",
    "LTR": "LTR",
    "P25S": "P25",
    "P25F": "P25 one-frequency",
}


class MemoryReadError(Exception):
    """The scanner refused a command, or a reply didn't match the documented layout."""


def parse(command: str, reply: str) -> dict[str, Any]:
    """Split a get-command reply into named fields (reserved fields dropped)."""
    if reply in ("ERR", f"{command},NG", "NG"):
        raise MemoryReadError(f"{command} refused by the scanner ({reply})")
    parts = reply.split(",")
    if parts[0] != command:
        raise MemoryReadError(f"unexpected reply to {command}: {reply!r}")
    values = parts[1:]
    names = FIELDS[command]
    if len(values) < len(names):
        raise MemoryReadError(
            f"{command} reply has {len(values)} fields, the spec lists {len(names)}: {reply!r}"
        )
    out: dict[str, Any] = {n: v.strip() for n, v in zip(names, values, strict=False) if n != R}
    if len(values) > len(names):
        out["extra"] = values[len(names) :]
    return out


def index(value: str, what: str) -> int:
    v = (value or "").strip()
    if v in ("", "-1"):
        return -1
    if not v.isdigit():
        raise MemoryReadError(f"{what} is not an index: {value!r}")
    return int(v)


def frequency_hz(value: str) -> int | None:
    v = (value or "").strip()
    return int(v) * 100 if v.isdigit() else None


def _int(value: str) -> int | None:
    v = (value or "").strip()
    return int(v) if v.lstrip("-").isdigit() else None


Request = Callable[[str], Awaitable[str]]
Progress = Callable[[str], None]


class MemoryReader:
    """Walks the scanner's memory with `request` (one command -> one reply line)."""

    def __init__(self, request: Request, progress: Progress | None = None) -> None:
        self._request = request
        self._progress = progress or (lambda _m: None)
        self.raw: list[str] = []
        self.items = 0

    async def get(self, command: str) -> dict[str, Any]:
        name = command.split(",")[0]
        reply = await self.send(command)
        return parse(name, reply)

    async def send(self, command: str) -> str:
        if not ALLOWED.match(command):
            raise MemoryReadError(f"refusing to send {command!r}: not a read-only command")
        reply = (await self._request(command)).strip()
        self.raw.append(f"{command} -> {reply}")
        return reply

    async def chain(self, command: str, head: int, parent: tuple[str, int] | None) -> list[Any]:
        """Follow FWD_INDEX from `head`; check each item belongs to `parent` (field, index)."""
        out: list[tuple[int, dict[str, Any]]] = []
        seen: set[int] = set()
        idx = head
        while idx >= 0:
            if idx in seen:
                raise MemoryReadError(f"{command} chain loops at index {idx}")
            seen.add(idx)
            self.items += 1
            if self.items > MAX_ITEMS:
                raise MemoryReadError("more items than the scanner can hold; stopping")
            fields = await self.get(f"{command},{idx}")
            if parent is not None:
                field, expected = parent
                got = index(fields.get(field, ""), f"{command} {field}")
                if got != expected:
                    raise MemoryReadError(
                        f"{command},{idx}: {field} is {got}, expected {expected}. The reply "
                        f"layout may differ from the spec on this firmware: {self.raw[-1]!r}"
                    )
            out.append((idx, fields))
            idx = index(fields.get("FWD_INDEX", ""), f"{command} FWD_INDEX")
        return out

    async def read(self) -> dict[str, Any]:
        reply = await self.send("PRG")
        if reply != "PRG,OK":
            raise MemoryReadError(
                f"the scanner would not enter program mode ({reply}); "
                "leave any menu or direct entry on the scanner and try again"
            )
        try:
            result = await self._read_all()
        except BaseException:
            # Always try to leave program mode, without hiding the original error.
            with contextlib.suppress(Exception):
                await self.send("EPG")
            raise
        await self.send("EPG")
        return result

    async def _read_all(self) -> dict[str, Any]:
        mem = await self.get("MEM")
        head = index((await self.get("SIH"))["SYS_INDEX"], "SIH")
        systems: list[dict[str, Any]] = []
        for sys_idx, sin in await self.chain("SIN", head, None):
            self._progress(f"system {len(systems) + 1}: {sin['NAME']}")
            systems.append(await self._system(sys_idx, sin))
        counts = {
            "systems": len(systems),
            "sites": sum(len(s["sites"]) for s in systems),
            "frequencies": sum(len(x["frequencies"]) for s in systems for x in s["sites"]),
            "groups": sum(len(s["groups"]) for s in systems),
            "channels": sum(len(g["channels"]) for s in systems for g in s["groups"]),
            "talkgroups": sum(len(g["talkgroups"]) for s in systems for g in s["groups"]),
        }
        return {
            "memory": {
                "used_percent": _int(mem["MEMORY_USED"]),
                "systems": _int(mem["SYS"]),
                "sites": _int(mem["SITE"]),
                "channels": _int(mem["CHN"]),
                "location_alerts": _int(mem["LOC"]),
            },
            "counts": counts,
            "systems": systems,
        }

    async def system_indexes(self) -> list[int]:
        """The index of every system, in scan order (one SIN per system)."""
        head = index((await self.get("SIH"))["SYS_INDEX"], "SIH")
        return [idx for idx, _ in await self.chain("SIN", head, None)]

    async def read_system(self, sys_idx: int) -> dict[str, Any]:
        """One system with its sites, groups, channels and talkgroups (program mode)."""
        return await self._system(sys_idx, await self.get(f"SIN,{sys_idx}"))

    async def _system(self, sys_idx: int, sin: dict[str, Any]) -> dict[str, Any]:
        stype = sin["SYS_TYPE"]
        system: dict[str, Any] = {
            "index": sys_idx,
            "type": stype,
            "type_name": SYSTEM_TYPES.get(stype, stype),
            "name": sin["NAME"],
            "quick_key": sin["QUICK_KEY"],
            "lockout": sin["LOUT"] == "1",
            "protected": sin["PROTECT"] == "1",
            "fields": sin,
            "trunk": None,
            "sites": [],
            "groups": [],
        }
        sub_head = index(sin["CHN_GRP_HEAD"], "SIN CHN_GRP_HEAD")
        if stype == "CNV":
            system["groups"] = await self._groups(sys_idx, sub_head, "CIN")
        else:
            trn = await self.get(f"TRN,{sys_idx}")
            system["trunk"] = trn
            system["sites"] = await self._sites(sys_idx, sub_head)
            # A trunked system's own LOUT reads back blank; lockout is per site.
            sites = system["sites"]
            system["lockout"] = bool(sites) and all(s["lockout"] for s in sites)
            tg_head = index(trn["TGID_GRP_HEAD"], "TRN TGID_GRP_HEAD")
            system["groups"] = await self._groups(sys_idx, tg_head, "TIN")
        return system

    async def _sites(self, sys_idx: int, head: int) -> list[dict[str, Any]]:
        sites: list[dict[str, Any]] = []
        for site_idx, sif in await self.chain("SIF", head, ("SYS_INDEX", sys_idx)):
            freqs: list[dict[str, Any]] = []
            chn_head = index(sif["CHN_HEAD"], "SIF CHN_HEAD")
            for f_idx, tfq in await self.chain("TFQ", chn_head, ("GRP_INDEX", site_idx)):
                freqs.append(
                    {
                        "index": f_idx,
                        "hz": frequency_hz(tfq["FRQ"]),
                        "lcn": _int(tfq["LCN"]),
                        "lockout": tfq["LOUT"] == "1",
                        "fields": tfq,
                    }
                )
            sites.append(
                {
                    "index": site_idx,
                    "name": sif["NAME"],
                    "quick_key": sif["QUICK_KEY"],
                    "lockout": sif["LOUT"] == "1",
                    "modulation": sif["MOD"],
                    "latitude": sif["LATITUDE"],
                    "longitude": sif["LONGITUDE"],
                    "range": _int(sif["RANGE"]),
                    "fields": sif,
                    "frequencies": freqs,
                }
            )
        return sites

    async def _groups(self, sys_idx: int, head: int, item_cmd: str) -> list[dict[str, Any]]:
        groups: list[dict[str, Any]] = []
        for grp_idx, gin in await self.chain("GIN", head, ("SYS_INDEX", sys_idx)):
            items = await self.chain(
                item_cmd, index(gin["CHN_HEAD"], "GIN CHN_HEAD"), ("GRP_INDEX", grp_idx)
            )
            group: dict[str, Any] = {
                "index": grp_idx,
                "type": gin["GRP_TYPE"],
                "name": gin["NAME"],
                "quick_key": gin["QUICK_KEY"],
                "lockout": gin["LOUT"] == "1",
                "fields": gin,
                "channels": [],
                "talkgroups": [],
            }
            for idx, f in items:
                if item_cmd == "TIN":
                    group["talkgroups"].append(
                        {
                            "index": idx,
                            "name": f["NAME"],
                            "tgid": f["TGID"],
                            "lockout": f["LOUT"] == "1",
                            "priority": f["PRI"] == "1",
                            "fields": f,
                        }
                    )
                else:
                    group["channels"].append(
                        {
                            "index": idx,
                            "name": f["NAME"],
                            "hz": frequency_hz(f["FRQ"]),
                            "modulation": f["MOD"],
                            "tone": f["CTCSS/DCS"],
                            "lockout": f["LOUT"] == "1",
                            "priority": f["PRI"] == "1",
                            "fields": f,
                        }
                    )
            groups.append(group)
        return groups
