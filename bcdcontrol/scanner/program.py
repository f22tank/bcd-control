"""Add a trunked or conventional system to a BCD996XT's memory, then read it back and compare.

ADD-ONLY. The writer can create a new system and fill it in, and nothing else:

- every set or append command must target a system, site or group that this writer
  created itself in the current session, so existing memory can't be changed;
- the only delete command it can send is `DSY` for the system it created, used to roll back
  a failed or mismatched write;
- read commands go through the read-only `MemoryReader`.

Anything else is refused before it reaches the serial port.

Commands and set-field orders are from Uniden's "BCD996XT Operation Specification", section
7.13 Remote Command: CSY (create system), AST (append site), AGT (append talkgroup group),
ACC (append trunk frequency to a site, or channel to a channel group), AGC (append channel
group), ACT (append talkgroup), DSY (delete system) and the set forms of SIN, TRN, SIF, TFQ,
GIN, CIN and TIN. In a set command an empty field leaves that setting unchanged, so only
the fields listed here are written; the rest keep the scanner's defaults for a new system.

A plan looks like:

    {"name": "VA STARS", "type": "P25S", "lockout": False, "id_search": False,
     "sites": [{"name": "Richmond", "latitude": 37.54, "longitude": -77.43, "range_mi": 25,
                "frequencies": [851012500, 851262500]}],
     "groups": [{"name": "State Police", "talkgroups": [
                    {"tgid": 1201, "name": "VSP Ric 1", "lockout": False}]}]}

or, for a conventional system (no sites; one or more channel groups):

    {"name": "HAM 2M", "type": "CNV", "lockout": False, "quick_key": 12,
     "groups": [{"name": "Repeaters", "channels": [
         {"name": "W4XYZ", "hz": 146940000, "modulation": "FM", "lockout": False,
          "priority": False}]}]}

`quick_key` (0-99, optional) is the system's quick key; on a trunked system the scanner keeps
it per site, so every site gets it.

Channels get no CTCSS/DCS tone: firmware 1.07.03 answers CIN,OK to a tone code but keeps 0
(found with the `bcd-control tone-test` command), so a plan with a tone is refused rather than
written without it.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Awaitable, Callable
from typing import Any

from .memory import MemoryReader, MemoryReadError

R = "RSV"
#: Set-command fields after [INDEX], in the specification's order.
SET_FIELDS: dict[str, list[str]] = {
    "SIN": [
        "NAME", "QUICK_KEY", "HLD", "LOUT", "DLY", R, R, R, R, R, "START_KEY", "RECORD",
        R, R, R, R, R, "NUMBER_TAG", "AGC_ANALOG", "AGC_DIGITAL", "P25WAITING",
    ],
    "TRN": [
        "ID_SEARCH", "S_BIT", "END_CODE", "AFS", R, R, "EMG", "EMGL", "FMAP", "CTM_FMAP",
        R, R, R, R, R, R, R, R, R, R,
        "MOT_ID", "EMG_COLOR", "EMG_PATTERN", "P25NAC", "PRI_ID_SCAN",
    ],
    "SIF": [
        "NAME", "QUICK_KEY", "HLD", "LOUT", "MOD", "ATT", "C-CH", R, R, "START_KEY",
        "LATITUDE", "LONGITUDE", "RANGE", "GPS_ENABLE", R, "MOT_TYPE", "EDACS_TYPE",
        "P25WAITING", R,
    ],
    "TFQ": ["FRQ", "LCN", "LOUT", "RECORD", "NUMBER_TAG", "VOL_OFFSET", R],
    "GIN": ["NAME", "QUICK_KEY", "LOUT", "LATITUDE", "LONGITUDE", "RANGE", "GPS_ENABLE"],
    "TIN": [
        "NAME", "TGID", "LOUT", "PRI", "ALT", "ALTL", "RECORD", "AUDIO_TYPE", "NUMBER_TAG",
        "ALT_COLOR", "ALT_PATTERN", "VOL_OFFSET",
    ],
    "CIN": [
        "NAME", "FRQ", "MOD", "CTCSS/DCS", "TLOCK", "LOUT", "PRI", "ATT", "ALT", "ALTL",
        "RECORD", "AUDIO_TYPE", "P25NAC", "NUMBER_TAG", "ALT_COLOR", "ALT_PATTERN", "VOL_OFFSET",
    ],
}  # fmt: skip

#: Channel modulations the writer sets (the scanner also has WFM and FMB).
MODULATIONS = ("AUTO", "AM", "FM", "NFM")

#: System types this writer creates (P25 Phase I, Motorola 800 MHz standard band plan, and
#: conventional).
TYPES = {"P25S": "P25", "MOT": "Motorola", "CNV": "Conventional"}
TRUNKED = ("P25S", "MOT")
NAME_MAX = 16
SAFE_NAME = re.compile(r"[^ -~]|,")  # printable ASCII only; a comma would split the fields
READ_ONLY = re.compile(r"^(PRG|EPG|MEM|SIH|(SIN|TRN|GIN|CIN|TIN|SIF|TFQ),\d{1,6})$")

Request = Callable[[str], Awaitable[str]]
Progress = Callable[[str], None]


class ProgramError(Exception):
    """The scanner refused a command, ran out of memory, or the read-back didn't match."""


def clean_name(name: str, fallback: str) -> str:
    """A name the scanner accepts: printable ASCII without commas, at most 16 characters."""
    out = SAFE_NAME.sub("", name or "").strip()[:NAME_MAX].strip()
    return out or fallback


def frequency_field(hz: int) -> str:
    """Hz -> the scanner's 8-digit frequency in 100 Hz units (851.0125 MHz -> 08510125)."""
    if not 25_000_000 <= hz <= 1_300_000_000:
        raise ProgramError(f"frequency {hz} Hz is outside the scanner's range")
    return f"{round(hz / 100):08d}"


def coordinate_field(value: float, latitude: bool) -> str:
    """Decimal degrees -> degrees, minutes and 1/10000 minutes ("37450052N", "077285894W")."""
    limit = 90 if latitude else 180
    if not -limit <= value <= limit:
        raise ProgramError(f"{'latitude' if latitude else 'longitude'} {value} is out of range")
    total = round(abs(value) * 600_000)  # 1/10000 minutes
    degrees, rest = divmod(total, 600_000)
    hemi = ("N" if value >= 0 else "S") if latitude else ("E" if value >= 0 else "W")
    return f"{degrees:0{2 if latitude else 3}d}{rest:06d}{hemi}"


def range_field(miles: float) -> str:
    """Miles -> the scanner's range in half-mile units (1-250)."""
    return str(min(250, max(1, round(miles * 2))))


def set_command(name: str, idx: int, values: dict[str, Any]) -> str:
    fields = SET_FIELDS[name]
    unknown = set(values) - set(fields)
    if unknown:
        raise ProgramError(f"{name} has no field {sorted(unknown)}")
    return ",".join([name, str(idx), *("" if f == R else str(values.get(f, "")) for f in fields)])


def validate_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Check and normalise a plan; raise ProgramError on anything the writer can't do."""
    stype = str(plan.get("type") or "")
    if stype not in TYPES:
        raise ProgramError(
            f"system type {stype!r} can't be programmed (supported: P25, Motorola, conventional)"
        )
    qk = plan.get("quick_key")
    if qk is not None and qk != "" and not (str(qk).isdigit() and 0 <= int(qk) <= 99):
        raise ProgramError(f"quick key {qk!r} must be 0-99")
    common = {
        "name": clean_name(str(plan.get("name") or ""), "New system"),
        "type": stype,
        "lockout": bool(plan.get("lockout")),
        "quick_key": None if qk is None or qk == "" else int(qk),
    }
    if stype == "CNV":
        return {**common, "groups": _conventional_groups(plan.get("groups") or [])}
    sites = list(plan.get("sites") or [])
    groups = list(plan.get("groups") or [])
    if not sites:
        raise ProgramError("the system needs at least one site")
    out_sites = []
    for i, site in enumerate(sites, start=1):
        freqs = [int(hz) for hz in site.get("frequencies") or []]
        if not freqs:
            raise ProgramError(f"site {site.get('name') or i} has no frequencies")
        if stype == "MOT" and any(hz < 806_000_000 for hz in freqs):
            raise ProgramError(
                f"site {site.get('name') or i}: Motorola sites below 806 MHz need a custom band "
                "plan, which isn't supported yet"
            )
        for hz in freqs:
            frequency_field(hz)
        out_sites.append(
            {
                "name": clean_name(str(site.get("name") or ""), f"Site {i}"),
                "latitude": site.get("latitude"),
                "longitude": site.get("longitude"),
                "range_mi": site.get("range_mi"),
                "frequencies": freqs,
            }
        )
    out_groups = []
    for i, group in enumerate(groups, start=1):
        tgs = []
        for tg in group.get("talkgroups") or []:
            tgid = int(tg["tgid"])
            if not 0 < tgid <= 16_777_215:
                raise ProgramError(f"talkgroup {tgid} is out of range")
            tgs.append(
                {
                    "tgid": tgid,
                    "name": clean_name(str(tg.get("name") or ""), str(tgid)),
                    "lockout": bool(tg.get("lockout")),
                }
            )
        if tgs:
            out_groups.append(
                {"name": clean_name(str(group.get("name") or ""), f"Group {i}"), "talkgroups": tgs}
            )
    return {
        **common,
        "id_search": bool(plan.get("id_search")),
        "sites": out_sites,
        "groups": out_groups,
    }


def _conventional_groups(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, group in enumerate(groups, start=1):
        channels = []
        for ch in group.get("channels") or []:
            hz = int(ch["hz"])
            frequency_field(hz)
            modulation = str(ch.get("modulation") or "AUTO").upper()
            if modulation not in MODULATIONS:
                raise ProgramError(
                    f"modulation {modulation!r} isn't one of {', '.join(MODULATIONS)}"
                )
            if str(ch.get("tone") or "").strip() not in ("", "0", "none", "NONE"):
                raise ProgramError(
                    "CTCSS/DCS tones can't be set remotely on the BCD996XT; set them on the scanner"
                )
            channels.append(
                {
                    "name": clean_name(str(ch.get("name") or ""), f"{hz / 1e6:.4f}"),
                    "hz": hz,
                    "modulation": modulation,
                    "lockout": bool(ch.get("lockout")),
                    "priority": bool(ch.get("priority")),
                }
            )
        if channels:
            out.append(
                {
                    "name": clean_name(str(group.get("name") or ""), f"Group {i}"),
                    "channels": channels,
                }
            )
    if not out:
        raise ProgramError("the system needs at least one channel")
    return out


class ProgramWriter:
    """Creates one system per `add_system` call through `request` (one command, one reply)."""

    def __init__(self, request: Request, progress: Progress | None = None) -> None:
        self._request = request
        self._progress = progress or (lambda _m: None)
        self.raw: list[str] = []
        # What this session created: only these may be set, appended to or deleted.
        self.systems: set[int] = set()
        self.sites: set[int] = set()
        self.groups: set[int] = set()
        self.frequencies: set[int] = set()
        self.talkgroups: set[int] = set()
        self.channel_groups: set[int] = set()
        self.channels: set[int] = set()

    # ---- the guard ----------------------------------------------------------------------
    def _allowed(self, command: str) -> bool:
        if READ_ONLY.match(command):
            return True
        parts = command.split(",")
        name = parts[0]
        idx = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else -1
        if name == "CSY":
            return len(parts) == 3 and parts[1] in TYPES and parts[2] == "0"
        targets = {
            "DSY": self.systems,
            "AST": self.systems,
            "AGT": self.systems,
            "AGC": self.systems,
            "ACC": self.sites | self.channel_groups,
            "CIN": self.channels,
            "ACT": self.groups,
            "SIN": self.systems,
            "TRN": self.systems,
            "SIF": self.sites,
            "TFQ": self.frequencies,
            "GIN": self.groups | self.channel_groups,
            "TIN": self.talkgroups,
        }
        expected = {"DSY": 2, "AST": 3, "AGT": 2, "AGC": 2, "ACC": 2, "ACT": 2}
        if name in expected:
            return len(parts) == expected[name] and idx in targets[name]
        if name in SET_FIELDS:
            return len(parts) == 2 + len(SET_FIELDS[name]) and idx in targets[name]
        return False

    async def send(self, command: str) -> str:
        if not self._allowed(command):
            raise ProgramError(f"refusing to send {command!r}: not something this writer created")
        reply = (await self._request(command)).strip()
        self.raw.append(f"{command} -> {reply}")
        return reply

    async def _ok(self, command: str) -> None:
        name = command.split(",")[0]
        reply = await self.send(command)
        if reply != f"{name},OK":
            raise ProgramError(f"the scanner refused {command!r} ({reply})")

    async def _append(self, command: str, what: str) -> int:
        name = command.split(",")[0]
        reply = await self.send(command)
        parts = reply.split(",")
        if len(parts) != 2 or parts[0] != name or not parts[1].lstrip("-").isdigit():
            raise ProgramError(f"unexpected reply to {command!r}: {reply!r}")
        idx = int(parts[1])
        if idx < 0:
            raise ProgramError(f"the scanner has no room for another {what}")
        return idx

    # ---- adding a system ----------------------------------------------------------------
    async def add_system(self, plan: dict[str, Any]) -> dict[str, Any]:
        """Program mode in, create + fill + verify the system, program mode out.

        On any failure the new system is deleted again (only it) before leaving program mode.
        Returns {"index", "system" (as read back), "checked"}.
        """
        plan = validate_plan(plan)
        reply = await self.send("PRG")
        if reply != "PRG,OK":
            raise ProgramError(
                f"the scanner would not enter program mode ({reply}); "
                "leave any menu or direct entry on the scanner and try again"
            )
        sys_idx = -1
        try:
            sys_idx = await self._append(f"CSY,{plan['type']},0", "system")
            self.systems.add(sys_idx)
            if plan["type"] == "CNV":
                await self._fill_conventional(sys_idx, plan)
            else:
                await self._fill(sys_idx, plan)
            self._progress("checking what was written")
            system = await self._read_back(sys_idx)
            checked = compare(plan, system)
        except BaseException:
            if sys_idx >= 0:
                with contextlib.suppress(Exception):
                    await self.send(f"DSY,{sys_idx}")
            with contextlib.suppress(Exception):
                await self.send("EPG")
            raise
        await self.send("EPG")
        return {"index": sys_idx, "system": system, "checked": checked}

    async def delete_system(self, sys_idx: int) -> None:
        """Delete a system this writer created (program mode in and out)."""
        if sys_idx not in self.systems:
            raise ProgramError(f"system {sys_idx} wasn't created by this writer")
        if await self.send("PRG") != "PRG,OK":
            raise ProgramError("the scanner would not enter program mode")
        try:
            await self._ok(f"DSY,{sys_idx}")
            remaining = await self._reader().system_indexes()
            if sys_idx in remaining:
                raise ProgramError(f"system {sys_idx} is still there after DSY")
        finally:
            with contextlib.suppress(Exception):
                await self.send("EPG")
        self.systems.discard(sys_idx)

    async def _fill(self, sys_idx: int, plan: dict[str, Any]) -> None:
        # Trunked systems keep lockout per site: the scanner accepts LOUT in SIN but
        # ignores it (seen on firmware 1.07.03), so lock out every site instead.
        await self._ok(set_command("SIN", sys_idx, {"NAME": plan["name"]}))
        await self._ok(set_command("TRN", sys_idx, {"ID_SEARCH": int(plan["id_search"])}))
        for site in plan["sites"]:
            self._progress(f"site {site['name']}")
            site_idx = await self._append(f"AST,{sys_idx},", "site")
            self.sites.add(site_idx)
            values: dict[str, Any] = {"NAME": site["name"], "LOUT": int(plan["lockout"])}
            if plan["quick_key"] is not None:
                values["QUICK_KEY"] = plan["quick_key"]
            if plan["type"] == "MOT":
                values["MOT_TYPE"] = "STD"
            if site["latitude"] is not None and site["longitude"] is not None:
                values["LATITUDE"] = coordinate_field(float(site["latitude"]), True)
                values["LONGITUDE"] = coordinate_field(float(site["longitude"]), False)
                if site["range_mi"]:
                    values["RANGE"] = range_field(float(site["range_mi"]))
            await self._ok(set_command("SIF", site_idx, values))
            for hz in site["frequencies"]:
                f_idx = await self._append(f"ACC,{site_idx}", "frequency")
                self.frequencies.add(f_idx)
                await self._ok(set_command("TFQ", f_idx, {"FRQ": frequency_field(hz)}))
        for group in plan["groups"]:
            self._progress(f"group {group['name']}")
            grp_idx = await self._append(f"AGT,{sys_idx}", "group")
            self.groups.add(grp_idx)
            await self._ok(set_command("GIN", grp_idx, {"NAME": group["name"]}))
            for tg in group["talkgroups"]:
                tg_idx = await self._append(f"ACT,{grp_idx}", "talkgroup")
                self.talkgroups.add(tg_idx)
                await self._ok(
                    set_command(
                        "TIN",
                        tg_idx,
                        {"NAME": tg["name"], "TGID": tg["tgid"], "LOUT": int(tg["lockout"])},
                    )
                )

    async def _fill_conventional(self, sys_idx: int, plan: dict[str, Any]) -> None:
        values: dict[str, Any] = {"NAME": plan["name"], "LOUT": int(plan["lockout"])}
        if plan["quick_key"] is not None:
            values["QUICK_KEY"] = plan["quick_key"]
        await self._ok(set_command("SIN", sys_idx, values))
        for group in plan["groups"]:
            self._progress(f"group {group['name']}")
            grp_idx = await self._append(f"AGC,{sys_idx}", "channel group")
            self.channel_groups.add(grp_idx)
            await self._ok(set_command("GIN", grp_idx, {"NAME": group["name"]}))
            for ch in group["channels"]:
                ch_idx = await self._append(f"ACC,{grp_idx}", "channel")
                self.channels.add(ch_idx)
                await self._ok(
                    set_command(
                        "CIN",
                        ch_idx,
                        {
                            "NAME": ch["name"],
                            "FRQ": frequency_field(ch["hz"]),
                            "MOD": ch["modulation"],
                            "LOUT": int(ch["lockout"]),
                            "PRI": int(ch["priority"]),
                        },
                    )
                )

    def _reader(self) -> MemoryReader:
        return MemoryReader(self.send)

    async def _read_back(self, sys_idx: int) -> dict[str, Any]:
        try:
            return await self._reader().read_system(sys_idx)
        except MemoryReadError as exc:
            raise ProgramError(f"reading the new system back failed: {exc}") from exc


def compare(plan: dict[str, Any], system: dict[str, Any]) -> dict[str, int]:
    """Check the read-back against the plan; raise ProgramError listing the differences."""
    problems: list[str] = []

    def same(what: str, want: Any, got: Any) -> None:
        if want != got:
            problems.append(f"{what}: wrote {want!r}, read back {got!r}")

    same("system type", plan["type"], system["type"])
    same("system name", plan["name"], system["name"])
    same("system lockout", plan["lockout"], system["lockout"])
    qk = "." if plan["quick_key"] is None else str(plan["quick_key"])
    if plan["type"] == "CNV":
        same("system quick key", qk, system["quick_key"])
        return _compare_conventional(plan, system, same, problems)
    if plan["quick_key"] is not None:
        same(
            "site quick keys",
            [qk] * len(system["sites"]),
            [s["quick_key"] for s in system["sites"]],
        )
    same("site count", len(plan["sites"]), len(system["sites"]))
    for want, got in zip(plan["sites"], system["sites"], strict=False):
        same(f"site {want['name']} name", want["name"], got["name"])
        same(
            f"site {want['name']} frequencies",
            [round(hz / 100) * 100 for hz in want["frequencies"]],
            [f["hz"] for f in got["frequencies"]],
        )
    same("group count", len(plan["groups"]), len(system["groups"]))
    for want, got in zip(plan["groups"], system["groups"], strict=False):
        same(f"group {want['name']} name", want["name"], got["name"])
        same(
            f"group {want['name']} talkgroups",
            [(str(t["tgid"]), t["name"], t["lockout"]) for t in want["talkgroups"]],
            [(t["tgid"], t["name"], t["lockout"]) for t in got["talkgroups"]],
        )
    if problems:
        raise ProgramError("the read-back doesn't match what was written: " + "; ".join(problems))
    return {
        "sites": len(system["sites"]),
        "frequencies": sum(len(s["frequencies"]) for s in system["sites"]),
        "groups": len(system["groups"]),
        "talkgroups": sum(len(g["talkgroups"]) for g in system["groups"]),
    }


def _compare_conventional(
    plan: dict[str, Any],
    system: dict[str, Any],
    same: Callable[[str, Any, Any], None],
    problems: list[str],
) -> dict[str, int]:
    same("group count", len(plan["groups"]), len(system["groups"]))
    for want, got in zip(plan["groups"], system["groups"], strict=False):
        same(f"group {want['name']} name", want["name"], got["name"])
        same(
            f"group {want['name']} channels",
            [
                (c["name"], round(c["hz"] / 100) * 100, c["modulation"], c["lockout"],
                 c["priority"])
                for c in want["channels"]
            ],
            [
                (c["name"], c["hz"], c["modulation"], c["lockout"], c["priority"])
                for c in got["channels"]
            ],
        )  # fmt: skip
    if problems:
        raise ProgramError("the read-back doesn't match what was written: " + "; ".join(problems))
    return {
        "groups": len(system["groups"]),
        "channels": sum(len(g["channels"]) for g in system["groups"]),
    }


__all__ = ["ProgramError", "ProgramWriter", "compare", "validate_plan"]
