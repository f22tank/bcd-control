"""Command line: run the web interface, or talk to a scanner directly for diagnostics."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import shutil
import subprocess
import sys
from typing import Any

from . import __version__
from .scanner.transport import Transport


async def _probe(port: str, baud: int) -> int:
    """Ask a scanner for its model and firmware: the first hardware check to run."""
    from .scanner.protocol import ProtocolError, check, parse_glg
    from .scanner.transport import SerialTransport, TransportError

    t = SerialTransport(port, baud)
    try:
        await t.open()
        for cmd in ("MDL", "VER", "VOL", "SQL", "GLG", "STS", "PWR"):
            resp = await t.request(cmd)
            print(f"{cmd:4} -> {resp}")
        print("model:", check("MDL", await t.request("MDL"))[0])
        print("reception:", parse_glg(await t.request("GLG")))
        return 0
    except (TransportError, ProtocolError) as exc:
        print(f"probe failed: {exc}", file=sys.stderr)
        return 1
    finally:
        await t.close()


async def _read_memory(port: str, baud: int, raw: bool, out: str | None) -> int:
    """Read the scanner's programmed memory (read-only) and print a summary."""
    import json

    from .scanner.memory import MemoryReader, MemoryReadError
    from .scanner.transport import SerialTransport, TransportError

    t = SerialTransport(port, baud)
    reader = MemoryReader(
        lambda c: asyncio.wait_for(t.request(c), 5), lambda m: print(m, file=sys.stderr)
    )
    try:
        await t.open()
        data = await reader.read()
    except (TransportError, MemoryReadError, TimeoutError) as exc:
        print(f"read failed: {exc}", file=sys.stderr)
        print("last exchanges:", *reader.raw[-5:], sep="\n  ", file=sys.stderr)
        return 1
    finally:
        await t.close()
    print("counts:", json.dumps(data["counts"]), "scanner memory:", json.dumps(data["memory"]))
    for s in data["systems"]:
        print(
            f"{s['type_name']:12} {s['name']!r}: {len(s['sites'])} sites, {len(s['groups'])} groups"
        )
        for site in s["sites"]:
            print(f"    site {site['name']!r}: {len(site['frequencies'])} frequencies")
        for g in s["groups"]:
            n = len(g["talkgroups"]) or len(g["channels"])
            print(f"    group {g['name']!r}: {n} {'talkgroups' if g['talkgroups'] else 'channels'}")
    if raw:
        print("raw exchanges:", *reader.raw, sep="\n  ")
    else:
        print("first exchanges (use --raw for all):", *reader.raw[:12], sep="\n  ")
    if out:
        from pathlib import Path

        Path(out).write_text(json.dumps({**data, "raw": reader.raw}, indent=1), encoding="utf-8")
        print("written to", out)
    return 0


#: The system `write-test` adds. Locked out, so the scanner never scans it while it exists.
WRITE_TEST_PLAN = {
    "name": "BCDC WRITE TEST",
    "type": "P25S",
    "lockout": True,
    "sites": [
        {
            "name": "BCDC TEST SITE",
            "latitude": 37.5,
            "longitude": -77.5,
            "range_mi": 10,
            "frequencies": [851_012_500, 851_262_500],
        }
    ],
    "groups": [
        {
            "name": "BCDC TEST GROUP",
            "talkgroups": [
                {"tgid": 65001, "name": "BCDC TEST 1"},
                {"tgid": 65002, "name": "BCDC TEST 2", "lockout": True},
            ],
        }
    ],
}


#: The conventional system `write-test --conventional` adds: one channel per thing to check
#: (AM, FM, NFM, lockout, priority). Locked out, like the trunked one. No tones: the scanner
#: doesn't keep them when set remotely (see `tone-test`).
WRITE_TEST_CONVENTIONAL = {
    "name": "BCDC WRITE TEST C",
    "type": "CNV",
    "lockout": True,
    "quick_key": 99,
    "groups": [
        {
            "name": "BCDC TEST GROUP",
            "channels": [
                {"name": "BCDC TEST AM", "hz": 121_500_000, "modulation": "AM"},
                {"name": "BCDC TEST FM", "hz": 146_520_000, "modulation": "FM"},
                {"name": "BCDC TEST NFM", "hz": 446_000_000, "modulation": "NFM",
                 "lockout": True},
                {"name": "BCDC TEST PRI", "hz": 162_550_000, "modulation": "FM", "priority": True},
            ],
        }
    ],
}  # fmt: skip


async def _write_test(
    port: str,
    baud: int,
    keep: bool,
    transport: Transport | None = None,
    plan: dict[str, Any] | None = None,
) -> int:
    """Add a small locked-out test system, read it back and compare, then delete it again."""
    from .scanner.program import ProgramError, ProgramWriter
    from .scanner.transport import SerialTransport, TransportError

    t: Transport = transport or SerialTransport(port, baud)
    writer = ProgramWriter(
        lambda c: asyncio.wait_for(t.request(c), 5),
        lambda m: print(m, file=sys.stderr),
    )
    code = 0
    try:
        await t.open()
        result = await writer.add_system(plan or WRITE_TEST_PLAN)
        print(f"added system {result['index']} and read it back: matches ({result['checked']})")
        if keep:
            print("kept: it is locked out; delete BCDC WRITE TEST on the scanner when done")
        else:
            await writer.delete_system(result["index"])
            print("deleted it again; the scanner's other systems were not touched")
    except (TransportError, ProgramError, TimeoutError) as exc:
        print(f"write test failed: {exc}", file=sys.stderr)
        code = 1
    finally:
        with contextlib.suppress(Exception):
            # Leaving program mode puts the scanner in Scan Hold; resume scanning.
            await asyncio.wait_for(t.request("KEY,S,P"), 5)
        await t.close()
    print("raw exchanges:", *writer.raw, sep="\n  ")
    return code


#: Ways of setting a channel's CTCSS/DCS code that `tone-test` tries, in order. Each writes a
#: code different from the one before, so a code that reads back was set by that attempt.
TONE_ATTEMPTS: list[tuple[str, dict[str, Any]]] = [
    ("CTCSS 100.0 Hz (76), tone field only", {"CTCSS/DCS": 76}),
    ("CTCSS 103.5 Hz (77) with TLOCK=0", {"CTCSS/DCS": 77, "TLOCK": 0}),
    ("CTCSS 107.2 Hz (78) with TLOCK=1", {"CTCSS/DCS": 78, "TLOCK": 1}),
    (
        "CTCSS 110.9 Hz (79) with every field filled in",
        {
            "NAME": "BCDC TONE TEST", "FRQ": "01465200", "MOD": "FM", "CTCSS/DCS": 79,
            "TLOCK": 0, "LOUT": 1, "PRI": 0, "ATT": 0, "ALT": 0, "ALTL": 0, "RECORD": 0,
            "AUDIO_TYPE": 0, "NUMBER_TAG": "NONE", "ALT_COLOR": "OFF", "ALT_PATTERN": 0,
            "VOL_OFFSET": 0,
        },
    ),
    ("DCS 023 (128), tone field only", {"CTCSS/DCS": 128}),
    ("tone search (127), tone field only", {"CTCSS/DCS": 127}),
]  # fmt: skip

TONE_TEST_PLAN = {
    "name": "BCDC TONE TEST",
    "type": "CNV",
    "lockout": True,
    "groups": [
        {
            "name": "BCDC TONE TEST",
            "channels": [
                {"name": "BCDC TONE TEST", "hz": 146_520_000, "modulation": "FM", "lockout": True}
            ],
        }
    ],
}


async def _tone_test(port: str, baud: int, transport: Transport | None = None) -> int:
    """Find out how this firmware takes a channel's CTCSS/DCS code.

    Adds a locked-out conventional system with one channel, tries each of TONE_ATTEMPTS on
    that channel and reads it back after each, then deletes the system again. Only the
    channel it created is written to.
    """
    from .scanner.memory import parse
    from .scanner.program import ProgramError, ProgramWriter, set_command
    from .scanner.transport import SerialTransport, TransportError

    t: Transport = transport or SerialTransport(port, baud)
    writer = ProgramWriter(lambda c: asyncio.wait_for(t.request(c), 5))
    code = 0
    results: list[str] = []
    try:
        await t.open()
        added = await writer.add_system(TONE_TEST_PLAN)
        ch_idx = added["system"]["groups"][0]["channels"][0]["index"]
        if await writer.send("PRG") != "PRG,OK":
            raise ProgramError("the scanner would not enter program mode")
        try:
            for label, values in TONE_ATTEMPTS:
                reply = await writer.send(set_command("CIN", ch_idx, values))
                got = parse("CIN", await writer.send(f"CIN,{ch_idx}"))["CTCSS/DCS"]
                want = str(values["CTCSS/DCS"])
                verdict = "STUCK" if got == want else "not kept"
                results.append(f"{label}: {reply}, reads back {got!r} -> {verdict}")
        finally:
            await writer.send("EPG")
        await writer.delete_system(added["index"])
        print("deleted the test system again; the scanner's other systems were not touched")
    except (TransportError, ProgramError, TimeoutError) as exc:
        print(f"tone test failed: {exc}", file=sys.stderr)
        code = 1
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(t.request("KEY,S,P"), 5)
        await t.close()
    print("results:", *results, sep="\n  ")
    print("raw exchanges:", *writer.raw, sep="\n  ")
    return code


def _env_port() -> str | None:
    return os.environ.get("BCD_PORT") or None


def _env_baud() -> int:
    return int(os.environ.get("BCD_BAUD") or 115200)


def _port_args(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "port",
        nargs="?" if _env_port() else None,
        default=_env_port(),
        help="serial port (default $BCD_PORT)",
    )
    p.add_argument("--baud", type=int, default=_env_baud(), help="default $BCD_BAUD or 115200")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="bcd-control", description="Web control for a Uniden BCD996XT scanner"
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("serve", help="run the web interface (configured by BCD_* variables)")
    probe = sub.add_parser("probe", help="talk to the scanner on a serial port and exit")
    _port_args(probe)
    mem = sub.add_parser(
        "read-memory", help="read the scanner's programmed systems/talkgroups (read-only)"
    )
    _port_args(mem)
    mem.add_argument("--raw", action="store_true", help="print every command and reply")
    mem.add_argument("--out", help="also write everything as JSON to this file")
    wt = sub.add_parser(
        "write-test",
        help="add a small locked-out test system to the scanner, check it, then delete it",
    )
    _port_args(wt)
    wt.add_argument("--keep", action="store_true", help="leave the test system on the scanner")
    wt.add_argument(
        "--conventional",
        action="store_true",
        help="add a conventional test system (channels with AM/FM/NFM, priority) instead",
    )
    tt = sub.add_parser(
        "tone-test",
        help="find out how the scanner takes CTCSS/DCS codes (adds and deletes a test system)",
    )
    _port_args(tt)
    sub.add_parser("devices", help="list serial ports and ALSA capture devices")
    args = parser.parse_args(argv)
    cmd = args.cmd or "serve"

    if cmd == "probe":
        sys.exit(asyncio.run(_probe(args.port, args.baud)))
    if cmd == "read-memory":
        sys.exit(asyncio.run(_read_memory(args.port, args.baud, args.raw, args.out)))
    if cmd == "write-test":
        plan = WRITE_TEST_CONVENTIONAL if args.conventional else WRITE_TEST_PLAN
        sys.exit(asyncio.run(_write_test(args.port, args.baud, args.keep, plan=plan)))
    if cmd == "tone-test":
        sys.exit(asyncio.run(_tone_test(args.port, args.baud)))
    if cmd == "devices":
        from serial.tools import list_ports

        print("Serial ports:")
        for p in list_ports.comports():
            print(f"  {p.device}  {p.description}")
        if shutil.which("arecord"):
            print("ALSA capture devices:")
            subprocess.run(["arecord", "-l"], check=False)  # noqa: S603, S607
        return

    from .web.config import ConfigError, Settings
    from .web.server import serve

    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        sys.exit(f"configuration error: {exc}")
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        level=settings.log_level,
        stream=sys.stdout,
    )
    with contextlib.suppress(KeyboardInterrupt):
        serve(settings)


if __name__ == "__main__":
    main()
