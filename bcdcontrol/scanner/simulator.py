"""A simulated BCD996XT speaking the same serial protocol as the real scanner.

Used by demo mode and the test suite. It scans a fixed list of fictional channels, stops
on random simulated transmissions, honours Hold/Scan/L-O/digit keys, VOL and SQL, and
produces synthetic voice-like audio while squelch is open. Nothing here is real traffic.
"""

from __future__ import annotations

import math
import random
import struct
import time
from dataclasses import dataclass
from typing import Any

from .memory import FIELDS
from .program import SET_FIELDS

SAMPLE_RATE = 16_000


@dataclass
class SimChannel:
    system: str
    group: str
    channel: str
    frequency_hz: int
    modulation: str = "FM"
    talkgroup: str | None = None  # trunked: GLG reports the TGID instead of a frequency


DEMO_CHANNELS = [
    SimChannel("Demo County", "Fire", "Fire Dispatch", 154_430_000),
    SimChannel("Demo County", "Fire", "Fireground 2", 154_280_000),
    SimChannel("Demo County", "EMS", "EMS Ops", 155_340_000),
    SimChannel("Demo County", "Public Works", "Roads", 158_985_000),
    SimChannel("Demo Airfield", "Tower", "Tower", 118_300_000, "AM"),
    SimChannel("Demo Airfield", "Ground", "Ground", 121_900_000, "AM"),
    SimChannel("Demo Airfield", "ATIS", "ATIS", 127_250_000, "AM"),
    SimChannel("Demo Metro P25", "Police", "PD Dispatch", 0, "DIGITAL", "1201"),
    SimChannel("Demo Metro P25", "Police", "PD Tac 1", 0, "DIGITAL", "1203"),
    SimChannel("Demo Metro P25", "Interop", "", 0, "DIGITAL", "4417"),
    SimChannel("Demo Metro P25", "Interop", "", 0, "DIGITAL", "4522"),
]


class MockBCD996XT:
    """Implements Transport. Time advances with the wall clock (or `clock` in tests)."""

    def __init__(self, seed: int | None = None, clock: object = None, busy: float = 0.35) -> None:
        self.rng = random.Random(seed)
        self.clock = clock or time.monotonic
        self.channels = list(DEMO_CHANNELS)
        self.locked: set[int] = set()
        self.index = 0
        self.hold = False
        self.volume = 8
        self.squelch = 2
        self.busy = busy  # chance per channel visit that something is transmitting
        self.tx_until = 0.0
        self.resume_at = 0.0
        self.digits = ""
        self.last_tick = self._now()
        self.is_open = False
        self._phase = 0.0
        self._syllable = 0.0
        self.program = False
        self.memory, self.system_head = build_memory(self.channels)

    # ---- Transport --------------------------------------------------------------------------
    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def request(self, command: str) -> str:
        return self.handle(command)

    # ---- simulation ---------------------------------------------------------------------
    def _now(self) -> float:
        return float(self.clock())  # type: ignore[operator]

    @property
    def current(self) -> SimChannel:
        return self.channels[self.index]

    def _advance(self) -> None:
        for _ in range(len(self.channels)):
            self.index = (self.index + 1) % len(self.channels)
            if self.index not in self.locked:
                return

    def tick(self) -> None:
        now = self._now()
        steps = min(int((now - self.last_tick) / 0.1), 50)
        for _ in range(steps):
            self._step(self.last_tick + 0.1)
            self.last_tick += 0.1
        if steps == 50:
            self.last_tick = now

    def _step(self, now: float) -> None:
        if self.is_open:
            if now >= self.tx_until:
                self.is_open = False
                self.resume_at = now + 2.0  # scanner delay after a transmission
            return
        if self.hold:
            if self.rng.random() < 0.02:
                self._start_tx(now)
            return
        if now < self.resume_at:
            if self.rng.random() < 0.01:  # occasionally a reply within the delay window
                self._start_tx(now)
            return
        self._advance()
        if self.rng.random() < self.busy / 6:
            self._start_tx(now)

    def _start_tx(self, now: float) -> None:
        self.is_open = True
        self.tx_until = now + self.rng.uniform(1.5, 7.0)

    # ---- protocol -----------------------------------------------------------------------
    def handle(self, command: str) -> str:
        self.tick()
        parts = command.strip().split(",")
        name, args = parts[0], parts[1:]
        if name == "MDL":
            return "MDL,BCD996XT"
        if name == "VER":
            return "VER,Version 1.00.00 (simulated)"
        if name == "GLG":
            return self._glg()
        if name == "STS":
            return self._sts()
        if name == "PWR":
            ch = self.current
            return f"PWR,{self._rssi()},{ch.frequency_hz // 100:08d}"
        if name in ("VOL", "SQL"):
            attr = "volume" if name == "VOL" else "squelch"
            if not args:
                return f"{name},{getattr(self, attr)}"
            if not args[0].isdigit() or not 0 <= int(args[0]) <= 15:
                return "ERR"
            setattr(self, attr, int(args[0]))
            return f"{name},OK"
        if name == "KEY" and len(args) == 2:
            return self._key(args[0], args[1])
        if name == "PRG":
            self.program = True
            return "PRG,OK"
        if name == "EPG":
            self.program = False
            return "EPG,OK"
        if name in ("MEM", "SIH", *MEMORY_KINDS):
            return self._memory(name, args)
        if name in WRITE_COMMANDS:
            return self._write(name, args) if self.program else f"{name},NG"
        return "ERR"

    def _memory(self, name: str, args: list[str]) -> str:
        if not self.program:
            return f"{name},NG"
        if name == "MEM":
            kinds = [n["_kind"] for n in self.memory.values()]
            chans = sum(kinds.count(k) for k in ("cin", "tin", "tfq"))
            return f"MEM,1,{kinds.count('sys')},{kinds.count('site')},{chans},0"
        if name == "SIH":
            return f"SIH,{self.system_head}"
        if not args or not args[0].isdigit():
            return "ERR"
        n = self.memory.get(int(args[0]))
        if n is None or n["_kind"] != MEMORY_KINDS[name]:
            return "ERR"
        if len(args) > 1:  # set form: empty fields leave the value unchanged
            fields = SET_FIELDS.get(name)
            if fields is None or len(args) - 1 != len(fields):
                return "ERR"
            target = n.setdefault("_trn", {}) if name == "TRN" else n
            for field, value in zip(fields, args[1:], strict=True):
                if name == "SIN" and n["SYS_TYPE"] != "CNV" and field in TRUNK_SITE_FIELDS:
                    continue  # the BCD996XT keeps these per site on trunked systems
                if value != "" and field != "RSV":
                    target[field] = value
            return f"{name},OK"
        if name == "TRN":
            return _fmt(name, n["_trn"]) if "_trn" in n else "ERR"
        return _fmt(name, n)

    # ---- memory writes (program mode): create/append/delete --------------------------------
    def _new(self, kind: str, **values: Any) -> dict[str, Any]:
        idx = max(self.memory, default=99) + 1
        n = {"_kind": kind, "_idx": idx, "REV_INDEX": -1, "FWD_INDEX": -1, **values}
        self.memory[idx] = n
        return n

    def _link(self, owner: dict[str, Any], head: str, tail: str, n: dict[str, Any]) -> None:
        """Append `n` to the list whose head/tail indexes live in `owner`."""
        last = int(owner.get(tail, -1))
        if last < 0:
            owner[head] = n["_idx"]
        else:
            self.memory[last]["FWD_INDEX"] = n["_idx"]
            n["REV_INDEX"] = last
        owner[tail] = n["_idx"]

    def _unlink(self, owner: dict[str, Any], head: str, tail: str, n: dict[str, Any]) -> None:
        rev, fwd = int(n["REV_INDEX"]), int(n["FWD_INDEX"])
        if rev >= 0:
            self.memory[rev]["FWD_INDEX"] = fwd
        else:
            owner[head] = fwd
        if fwd >= 0:
            self.memory[fwd]["REV_INDEX"] = rev
        else:
            owner[tail] = rev

    def _get(self, arg: str, kind: str) -> dict[str, Any] | None:
        n = self.memory.get(int(arg)) if arg.isdigit() else None
        return n if n is not None and n["_kind"] == kind else None

    def _write(self, name: str, args: list[str]) -> str:
        if name == "CSY":
            if len(args) != 2 or args[0] not in ("CNV", "MOT", "EDC", "EDS", "LTR", "P25S", "P25F"):
                return "ERR"
            n = self._new(
                "sys", SYS_TYPE=args[0], NAME="", QUICK_KEY=".", HLD=2, LOUT=0, DLY=2,
                CHN_GRP_HEAD=-1, CHN_GRP_TAIL=-1, SEQ_NO=1, START_KEY=".", RECORD=0,
                NUMBER_TAG="NONE", AGC_ANALOG=0, AGC_DIGITAL=0, P25WAITING=400, PROTECT=args[1],
            )  # fmt: skip
            if args[0] != "CNV":
                n.update({f: "" for f in TRUNK_SITE_FIELDS})  # read back blank (fw 1.07.03)
                n["_trn"] = {
                    "ID_SEARCH": 1, "EMG": 0, "EMGL": 0, "TGID_GRP_HEAD": -1, "TGID_GRP_TAIL": -1,
                    "ID_LOUT_GRP_HEAD": -1, "ID_LOUT_GRP_TAIL": -1, "MOT_ID": 0, "EMG_COLOR": "OFF",
                    "EMG_PATTERN": 0, "P25NAC": "SRCH", "PRI_ID_SCAN": 0,
                }  # fmt: skip
            tail = [
                i
                for i, m in self.memory.items()
                if m["_kind"] == "sys" and m["FWD_INDEX"] == -1 and i != n["_idx"]
            ]
            if tail:
                self.memory[tail[0]]["FWD_INDEX"] = n["_idx"]
                n["REV_INDEX"] = tail[0]
            else:
                self.system_head = n["_idx"]
            return f"CSY,{n['_idx']}"
        if name == "DSY":
            sys_n = self._get(args[0], "sys") if len(args) == 1 else None
            if sys_n is None:
                return "ERR"
            holder = {"h": self.system_head, "t": -1}
            self._unlink(holder, "h", "t", sys_n)
            self.system_head = holder["h"]
            owned = [i for i, m in self.memory.items() if m.get("SYS_INDEX") == sys_n["_idx"]]
            for i in owned:
                del self.memory[i]
            del self.memory[sys_n["_idx"]]
            return "DSY,OK"
        if name == "AST":
            sys_n = self._get(args[0], "sys") if len(args) == 2 else None
            if sys_n is None or sys_n["SYS_TYPE"] == "CNV":
                return "ERR"
            n = self._new(
                "site", NAME="", QUICK_KEY=".", HLD=2, LOUT=0, MOD="AUTO", ATT=0,
                SYS_INDEX=sys_n["_idx"], CHN_HEAD=-1, CHN_TAIL=-1, SEQ_NO=1, START_KEY=".",
                LATITUDE="00000000N", LONGITUDE="000000000W", RANGE=2, GPS_ENABLE=1,
                P25WAITING=400, **{"C-CH": 1},
            )  # fmt: skip
            self._link(sys_n, "CHN_GRP_HEAD", "CHN_GRP_TAIL", n)
            return f"AST,{n['_idx']}"
        if name == "AGT":
            sys_n = self._get(args[0], "sys") if len(args) == 1 else None
            if sys_n is None or "_trn" not in sys_n:
                return "ERR"
            n = self._new(
                "grp", GRP_TYPE="T", NAME="", QUICK_KEY=".", LOUT=0, SYS_INDEX=sys_n["_idx"],
                CHN_HEAD=-1, CHN_TAIL=-1, SEQ_NO=1, LATITUDE="00000000N", LONGITUDE="000000000W",
                RANGE=2, GPS_ENABLE=0,
            )  # fmt: skip
            self._link(sys_n["_trn"], "TGID_GRP_HEAD", "TGID_GRP_TAIL", n)
            return f"AGT,{n['_idx']}"
        if name == "AGC":
            sys_n = self._get(args[0], "sys") if len(args) == 1 else None
            if sys_n is None or sys_n["SYS_TYPE"] != "CNV":
                return "ERR"
            n = self._new(
                "grp", GRP_TYPE="C", NAME="", QUICK_KEY=".", LOUT=0, SYS_INDEX=sys_n["_idx"],
                CHN_HEAD=-1, CHN_TAIL=-1, SEQ_NO=1, LATITUDE="00000000N", LONGITUDE="000000000W",
                RANGE=2, GPS_ENABLE=0,
            )  # fmt: skip
            self._link(sys_n, "CHN_GRP_HEAD", "CHN_GRP_TAIL", n)
            return f"AGC,{n['_idx']}"
        if name == "ACC" and len(args) == 1 and self._get(args[0], "grp") is not None:
            cgrp = self.memory[int(args[0])]
            if cgrp["GRP_TYPE"] != "C":
                return "ERR"
            n = self._new(
                "cin", NAME="", FRQ="00000000", MOD="AUTO", TLOCK=0, LOUT=0, PRI=0, ATT=0,
                ALT=0, ALTL=0, SYS_INDEX=cgrp["SYS_INDEX"], GRP_INDEX=cgrp["_idx"], RECORD=0,
                AUDIO_TYPE=0, P25NAC="SRCH", NUMBER_TAG="NONE", ALT_COLOR="OFF", ALT_PATTERN=0,
                VOL_OFFSET=0, **{"CTCSS/DCS": 0},
            )  # fmt: skip
            self._link(cgrp, "CHN_HEAD", "CHN_TAIL", n)
            return f"ACC,{n['_idx']}"
        if name == "ACC":
            site = self._get(args[0], "site") if len(args) == 1 else None
            if site is None:
                return "ERR"
            n = self._new(
                "tfq", FRQ="00000000", LCN="", LOUT=0, SYS_INDEX=site["SYS_INDEX"],
                GRP_INDEX=site["_idx"], RECORD=0, NUMBER_TAG="NONE", VOL_OFFSET=0,
            )  # fmt: skip
            self._link(site, "CHN_HEAD", "CHN_TAIL", n)
            return f"ACC,{n['_idx']}"
        if name == "ACT":
            grp = self._get(args[0], "grp") if len(args) == 1 else None
            if grp is None or grp["GRP_TYPE"] != "T":
                return "ERR"
            n = self._new(
                "tin", NAME="", TGID="0", LOUT=0, PRI=0, ALT=0, ALTL=0, SYS_INDEX=grp["SYS_INDEX"],
                GRP_INDEX=grp["_idx"], RECORD=0, AUDIO_TYPE=0, NUMBER_TAG="NONE", ALT_COLOR="OFF",
                ALT_PATTERN=0, VOL_OFFSET=0,
            )  # fmt: skip
            self._link(grp, "CHN_HEAD", "CHN_TAIL", n)
            return f"ACT,{n['_idx']}"
        return "ERR"

    def _rssi(self) -> int:
        return self.rng.randint(380, 620) if self.is_open else self.rng.randint(0, 40)

    def _stopped(self) -> bool:
        return self.is_open or self.hold or self._now() < self.resume_at

    def _glg(self) -> str:
        if not self._stopped():
            return "GLG,,,,,,,,,,,,"
        ch = self.current
        frq = ch.talkgroup or f"{ch.frequency_hz // 100:08d}"
        sql = "1" if self.is_open else "0"
        nac = "293" if ch.talkgroup else ""
        return (
            f"GLG,{frq},{ch.modulation},0,0,{ch.system},{ch.group},{ch.channel},{sql},0,"
            f"{self.index // 4 + 1},{self.index + 1},{nac}"
        )

    def _sts(self) -> str:
        ch = self.current
        mode = "HOLD" if self.hold else ("SCAN" if not self._stopped() else "")
        if ch.talkgroup:
            line4 = f"TGID:{ch.talkgroup}"
        else:
            line4 = f"{ch.frequency_hz / 1e6:.4f}MHz {ch.modulation}"
        lines = [ch.system, ch.group, ch.channel or f"ID {ch.talkgroup}", line4, mode]
        if self.digits:
            lines[4] = f"Freq:{self.digits}"
        body = ",".join(f"{ln[:16]},{' ' * 16}" for ln in lines)
        sql = "1" if self.is_open else "0"
        sig = min(5, self._rssi() // 120)
        return f"STS,11111,{body},{sql},0,0,0,0,0,{sig},1,1"

    def _key(self, code: str, mode: str) -> str:
        if mode not in ("P", "L", "H", "R"):
            return "ERR"
        if code.isdigit() or code == ".":
            self.digits += code
        elif code == "H":
            if self.digits:
                self._tune(self.digits)
                self.digits = ""
            else:
                self.hold = not self.hold
                self.resume_at = 0.0
        elif code == "S":
            self.hold, self.digits, self.resume_at = False, "", 0.0
            self.is_open = False
        elif code == "L":
            self.locked.add(self.index)
            self.hold, self.is_open, self.resume_at = False, False, 0.0
            self._advance()
        elif code in ("M", "F", "E", "<", ">", "^"):
            self.digits = ""  # menus are not simulated; leaving entry mode is enough
        else:
            return "ERR"
        return "KEY,OK"

    def _tune(self, digits: str) -> None:
        try:
            hz = round(float(digits) * 1_000_000)
        except ValueError:
            return
        for i, ch in enumerate(self.channels):
            if ch.frequency_hz == hz:
                self.index = i
                break
        else:
            mod = "AM" if 108_000_000 <= hz < 137_000_000 else "FM"
            self.channels.append(SimChannel("Quick Search", "Direct", "", hz, mod))
            self.index = len(self.channels) - 1
        self.hold = True
        self.is_open = False

    # ---- audio ---------------------------------------------------------------------------
    def audio(self, samples: int) -> bytes:
        """Synthetic 16 kHz s16le mono audio: voice-like tones while squelch is open."""
        self.tick()
        gain = (self.volume / 15) * 9000
        out = []
        for _ in range(samples):
            if self.is_open:
                self._syllable += 1 / SAMPLE_RATE
                env = max(0.0, math.sin(2 * math.pi * 3.1 * self._syllable)) ** 0.6
                pitch = 140 + 25 * math.sin(2 * math.pi * 0.7 * self._syllable)
                self._phase += 2 * math.pi * pitch / SAMPLE_RATE
                v = sum(math.sin(self._phase * h) / h for h in (1, 2, 3, 5, 7))
                v = v * env * 0.5 + self.rng.uniform(-0.08, 0.08)
            else:
                v = 0.0
            out.append(int(max(-1.0, min(1.0, v)) * gain))
        return struct.pack(f"<{samples}h", *out)


# ---- programmed memory (program mode, read commands) -------------------------------------
#: Which node kind each get command reads.
#: SIN fields a trunked system reports blank and ignores; they are set per site (SIF).
TRUNK_SITE_FIELDS = ("QUICK_KEY", "HLD", "LOUT")

#: Create/append/delete commands the simulator implements (see _write).
WRITE_COMMANDS = ("CSY", "DSY", "AST", "AGT", "AGC", "ACC", "ACT")
MEMORY_KINDS = {"SIN": "sys", "TRN": "sys", "SIF": "site", "TFQ": "tfq", "GIN": "grp",
                "CIN": "cin", "TIN": "tin"}  # fmt: skip


def _fmt(command: str, values: dict[str, Any]) -> str:
    return ",".join([command, *(str(values.get(n, "")) for n in FIELDS[command])])


def build_memory(channels: list[SimChannel]) -> tuple[dict[int, dict[str, Any]], int]:
    """The demo channels as the scanner's linked memory: index -> node (fictional data)."""
    mem: dict[int, dict[str, Any]] = {}
    counter = iter(range(100, 100_000))

    def chain(nodes: list[dict[str, Any]]) -> tuple[int, int]:
        for i, n in enumerate(nodes):
            n["REV_INDEX"] = nodes[i - 1]["_idx"] if i else -1
            n["FWD_INDEX"] = nodes[i + 1]["_idx"] if i + 1 < len(nodes) else -1
        return (nodes[0]["_idx"], nodes[-1]["_idx"]) if nodes else (-1, -1)

    def node(kind: str, **values: Any) -> dict[str, Any]:
        n = {"_kind": kind, "_idx": next(counter), **values}
        mem[n["_idx"]] = n
        return n

    systems: list[dict[str, Any]] = []
    by_system: dict[str, list[SimChannel]] = {}
    for ch in channels:
        by_system.setdefault(ch.system, []).append(ch)
    for seq, (name, chans) in enumerate(by_system.items(), start=1):
        trunked = any(c.talkgroup for c in chans)
        sys_n = node(
            "sys",
            SYS_TYPE="P25S" if trunked else "CNV",
            NAME=name,
            QUICK_KEY=seq,
            HLD=2,
            LOUT=0,
            DLY=2,
            SEQ_NO=seq,
            START_KEY=".",
            RECORD=0,
            NUMBER_TAG="NONE",
            AGC_ANALOG=0,
            AGC_DIGITAL=0,
            P25WAITING=400,
            PROTECT=0,
        )
        systems.append(sys_n)
        groups: list[dict[str, Any]] = []
        by_group: dict[str, list[SimChannel]] = {}
        for c in chans:
            by_group.setdefault(c.group, []).append(c)
        for gseq, (gname, gchans) in enumerate(by_group.items(), start=1):
            grp = node(
                "grp",
                GRP_TYPE="T" if trunked else "C",
                NAME=gname,
                QUICK_KEY=gseq % 10,
                LOUT=0,
                SYS_INDEX=sys_n["_idx"],
                SEQ_NO=gseq,
                RANGE="",
                GPS_ENABLE=0,
            )
            items = []
            for c in gchans:
                if trunked:
                    items.append(
                        node(
                            "tin",
                            NAME=c.channel,
                            TGID=c.talkgroup,
                            LOUT=0,
                            PRI=0,
                            ALT=0,
                            ALTL=0,
                            SYS_INDEX=sys_n["_idx"],
                            GRP_INDEX=grp["_idx"],
                            RECORD=0,
                            AUDIO_TYPE=0,
                            NUMBER_TAG="NONE",
                            ALT_COLOR="OFF",
                            ALT_PATTERN=0,
                            VOL_OFFSET=0,
                        )
                    )
                else:
                    items.append(
                        node(
                            "cin",
                            NAME=c.channel,
                            FRQ=f"{c.frequency_hz // 100:08d}",
                            MOD=c.modulation,
                            **{"CTCSS/DCS": 0},
                            TLOCK=0,
                            LOUT=0,
                            PRI=0,
                            ATT=0,
                            ALT=0,
                            ALTL=0,
                            SYS_INDEX=sys_n["_idx"],
                            GRP_INDEX=grp["_idx"],
                            RECORD=0,
                            AUDIO_TYPE=0,
                            P25NAC="",
                            NUMBER_TAG="NONE",
                            ALT_COLOR="OFF",
                            ALT_PATTERN=0,
                            VOL_OFFSET=0,
                        )
                    )
            grp["CHN_HEAD"], grp["CHN_TAIL"] = chain(items)
            groups.append(grp)
        g_head, g_tail = chain(groups)
        if trunked:
            site = node(
                "site",
                NAME="Demo North",
                QUICK_KEY=".",
                HLD=2,
                LOUT=0,
                MOD="AUTO",
                ATT=0,
                **{"C-CH": 1},
                SYS_INDEX=sys_n["_idx"],
                SEQ_NO=1,
                START_KEY=".",
                RANGE="",
                GPS_ENABLE=0,
                MOT_TYPE="",
                EDACS_TYPE="",
                P25WAITING=400,
            )
            freqs = [
                node(
                    "tfq",
                    FRQ=f"{hz // 100:08d}",
                    LCN="",
                    LOUT=0,
                    SYS_INDEX=sys_n["_idx"],
                    GRP_INDEX=site["_idx"],
                    RECORD=0,
                    NUMBER_TAG="NONE",
                    VOL_OFFSET=0,
                )
                for hz in (851_012_500, 851_262_500, 852_112_500)
            ]
            site["CHN_HEAD"], site["CHN_TAIL"] = chain(freqs)
            sys_n["CHN_GRP_HEAD"], sys_n["CHN_GRP_TAIL"] = chain([site])
            sys_n["_trn"] = {
                "ID_SEARCH": 0,
                "S_BIT": "",
                "END_CODE": "",
                "AFS": "",
                "EMG": 0,
                "EMGL": 0,
                "FMAP": "",
                "CTM_FMAP": "",
                "TGID_GRP_HEAD": g_head,
                "TGID_GRP_TAIL": g_tail,
                "ID_LOUT_GRP_HEAD": -1,
                "ID_LOUT_GRP_TAIL": -1,
                "MOT_ID": 0,
                "EMG_COLOR": "OFF",
                "EMG_PATTERN": 0,
                "P25NAC": "SRCH",
                "PRI_ID_SCAN": 0,
            }
        else:
            sys_n["CHN_GRP_HEAD"], sys_n["CHN_GRP_TAIL"] = g_head, g_tail
    head, _ = chain(systems)
    return mem, head
