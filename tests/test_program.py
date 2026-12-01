import asyncio
from typing import Any

import pytest

from bcdcontrol.cli import WRITE_TEST_CONVENTIONAL, WRITE_TEST_PLAN, _write_test
from bcdcontrol.scanner.memory import FIELDS, MemoryReader
from bcdcontrol.scanner.program import (
    SET_FIELDS,
    ProgramError,
    ProgramWriter,
    clean_name,
    coordinate_field,
    frequency_field,
    range_field,
    set_command,
    validate_plan,
)
from bcdcontrol.scanner.simulator import MockBCD996XT
from tests.test_scanner import Listener, demo

PLAN: dict[str, Any] = {
    "name": "Metro, P25 System Long",
    "type": "P25S",
    "sites": [
        {
            "name": "North",
            "latitude": 37.75008,
            "longitude": -77.47649,
            "range_mi": 25,
            "frequencies": [851_012_500, 851_262_500],
        },
        {"name": "South", "frequencies": [852_112_500]},
    ],
    "groups": [
        {"name": "Police", "talkgroups": [{"tgid": 1201, "name": "PD Disp"}]},
        {"name": "Empty", "talkgroups": []},
        {"name": "Fire", "talkgroups": [{"tgid": 2001, "name": "FD", "lockout": True}]},
    ],
}


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def unlinked(systems: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Systems without their scan-order link, which changes when a system is appended."""
    return [{**s, "fields": {**s["fields"], "FWD_INDEX": None}} for s in systems]


def test_field_formats() -> None:
    # The formats the real scanner returns (firmware 1.07.03 read-back).
    assert frequency_field(151_152_500) == "01511525"
    assert frequency_field(851_012_500) == "08510125"
    assert coordinate_field(37.75008667, True) == "37450052N"
    assert coordinate_field(-77.4764900, False) == "077285894W"
    assert coordinate_field(-33.5, True) == "33300000S"
    assert range_field(25) == "50"
    assert range_field(0.1) == "1"
    assert range_field(500) == "250"
    assert clean_name("VA STARS, Richmond area", "x") == "VA STARS Richmon"
    assert clean_name("é,", "fallback") == "fallback"
    with pytest.raises(ProgramError):
        frequency_field(10_000_000)
    with pytest.raises(ProgramError):
        coordinate_field(91, True)


def test_set_commands_follow_the_spec_field_counts() -> None:
    # Set forms are [INDEX] + these fields (BCD996XT Operation Specification 7.13).
    counts = {"SIN": 21, "TRN": 25, "SIF": 19, "TFQ": 7, "GIN": 7, "TIN": 12, "CIN": 17}
    assert {k: len(v) for k, v in SET_FIELDS.items()} == counts
    assert set_command("GIN", 5, {"NAME": "Fire"}) == "GIN,5,Fire,,,,,,"
    assert set_command("TIN", 7, {"NAME": "A", "TGID": 12, "LOUT": 1}) == "TIN,7,A,12,1,,,,,,,,,"
    with pytest.raises(ProgramError):
        set_command("GIN", 5, {"BOGUS": 1})
    # every settable field is also a field the scanner reports back
    for name, fields in SET_FIELDS.items():
        assert {f for f in fields if f != "RSV"} <= set(FIELDS[name]), name


def test_validate_plan() -> None:
    plan = validate_plan(PLAN)
    assert plan["name"] == "Metro P25 System"
    assert [g["name"] for g in plan["groups"]] == ["Police", "Fire"]  # empty group dropped
    with pytest.raises(ProgramError, match="type"):
        validate_plan({**PLAN, "type": "EDC"})
    with pytest.raises(ProgramError, match="at least one site"):
        validate_plan({**PLAN, "sites": []})
    with pytest.raises(ProgramError, match="no frequencies"):
        validate_plan({**PLAN, "sites": [{"name": "x", "frequencies": []}]})
    with pytest.raises(ProgramError, match="custom band"):
        validate_plan({**PLAN, "type": "MOT", "sites": [{"frequencies": [155_000_000]}]})


def test_add_system_writes_reads_back_and_leaves_others_alone() -> None:
    mock = MockBCD996XT(seed=1)
    before = run(MemoryReader(mock.request).read())
    writer = ProgramWriter(mock.request)
    result = run(writer.add_system(PLAN))
    assert result["checked"] == {"sites": 2, "frequencies": 3, "groups": 2, "talkgroups": 2}
    assert mock.program is False  # left program mode
    after = run(MemoryReader(mock.request).read())
    assert unlinked(after["systems"][:-1]) == unlinked(before["systems"])  # unchanged
    new = after["systems"][-1]
    assert new["name"] == "Metro P25 System"
    assert new["trunk"]["ID_SEARCH"] == "0"  # ID scan: only the programmed talkgroups
    assert new["sites"][0]["fields"]["LATITUDE"] == "37450048N"
    assert new["sites"][0]["fields"]["RANGE"] == "50"
    assert [t["lockout"] for g in new["groups"] for t in g["talkgroups"]] == [False, True]

    run(writer.delete_system(result["index"]))
    assert run(MemoryReader(mock.request).read())["systems"] == before["systems"]


def test_writer_only_touches_what_it_created() -> None:
    mock = MockBCD996XT(seed=1)
    writer = ProgramWriter(mock.request)
    existing = run(MemoryReader(mock.request).read())["systems"][0]
    group = existing["groups"][0]["index"]
    for command in (
        f"DSY,{existing['index']}",
        f"SIN,{existing['index']},X,,,,,,,,,,,,,,,,,,,,",
        f"AGC,{existing['index']}",
        f"ACC,{group}",
        f"GIN,{group},X,,,,,,",
        "DGR,1",
        "DCH,1",
        "CSY,LTR,0",
        "CSY,CNV,1",
        "CSY,P25S,1",  # protected systems can't be edited afterwards
        "CLR",
        "KEY,S,P",
    ):
        with pytest.raises(ProgramError, match="refusing"):
            run(writer.send(command))
    assert not writer.raw  # nothing reached the scanner


def test_failure_rolls_back_only_the_new_system() -> None:
    mock = MockBCD996XT(seed=1)
    before = run(MemoryReader(mock.request).read())["systems"]
    real = mock.handle

    def no_room(command: str) -> str:
        return "ACT,-1" if command.startswith("ACT,") else real(command)

    mock.handle = no_room  # type: ignore[method-assign]
    writer = ProgramWriter(mock.request)
    with pytest.raises(ProgramError, match="no room for another talkgroup"):
        run(writer.add_system(PLAN))
    assert writer.raw[-2].startswith("DSY,") and writer.raw[-1] == "EPG -> EPG,OK"
    mock.handle = real  # type: ignore[method-assign]
    assert run(MemoryReader(mock.request).read())["systems"] == before


def test_mismatched_read_back_rolls_back() -> None:
    mock = MockBCD996XT(seed=1)
    real = mock.handle

    def truncating(command: str) -> str:  # a scanner that cuts names to 8 characters
        if command.startswith("GIN,") and command.count(",") > 1:
            name, *rest = command.split(",")[2:]
            command = ",".join(command.split(",")[:2] + [name[:8], *rest])
        return real(command)

    mock.handle = truncating  # type: ignore[method-assign]
    plan = {**PLAN, "groups": [{"name": "Long group", "talkgroups": [{"tgid": 1, "name": "a"}]}]}
    with pytest.raises(ProgramError, match="doesn't match.*Long group"):
        run(ProgramWriter(mock.request).add_system(plan))
    assert [s["name"] for s in run(MemoryReader(mock.request).read())["systems"]] == [
        "Demo County",
        "Demo Airfield",
        "Demo Metro P25",
    ]


def test_program_mode_refused() -> None:
    mock = MockBCD996XT(seed=1)
    mock.handle = lambda c: "PRG,NG" if c == "PRG" else "ERR"  # type: ignore[method-assign]
    writer = ProgramWriter(mock.request)
    with pytest.raises(ProgramError, match="program mode"):
        run(writer.add_system(PLAN))
    assert writer.raw == ["PRG -> PRG,NG"]


def test_write_test_cli(capsys: pytest.CaptureFixture[str]) -> None:
    mock = MockBCD996XT(seed=1)
    before = run(MemoryReader(mock.request).read())["systems"]
    assert run(_write_test("-", 0, False, mock)) == 0
    out = capsys.readouterr().out
    assert "read it back: matches" in out and "deleted it again" in out
    assert "CSY,P25S,0" in out
    assert run(MemoryReader(mock.request).read())["systems"] == before

    assert run(_write_test("-", 0, True, mock)) == 0
    kept = run(MemoryReader(mock.request).read())["systems"][-1]
    assert kept["name"] == WRITE_TEST_PLAN["name"] and kept["lockout"] is True


async def test_scanner_program_system() -> None:
    scanner = demo()
    listener = Listener()
    task = asyncio.create_task(scanner.run(listener))
    await asyncio.sleep(0.1)
    result = await scanner.program_system(PLAN)
    assert result["ok"] and result["error"] == "" and result["index"] > 0
    assert result["counts"] == {"sites": 2, "frequencies": 3, "groups": 2, "talkgroups": 2}
    assert result["raw"][0] == "PRG -> PRG,OK" and result["raw"][-1] == "EPG -> EPG,OK"
    assert any(s.get("busy") == "Programming scanner memory" for s in listener.states)

    # A refused plan comes back as a failed result, with nothing left on the scanner.
    bad = await scanner.program_system({**PLAN, "type": "LTR"})
    assert not bad["ok"] and "can't be programmed" in bad["error"] and bad["index"] is None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


CONVENTIONAL: dict[str, Any] = {
    "name": "HAM 2M",
    "type": "CNV",
    "quick_key": 12,
    "groups": [
        {
            "name": "Repeaters",
            "channels": [
                {"name": "W4ABC", "hz": 146_940_000, "modulation": "fm"},
                {"name": "W4DEF", "hz": 444_150_000, "modulation": "NFM", "tone": "none"},
            ],
        },
        {"name": "Empty", "channels": []},
        {"name": "Air", "channels": [{"name": "RIC TWR", "hz": 121_100_000, "modulation": "AM",
                                       "priority": True, "lockout": True}]},
    ],
}  # fmt: skip


def test_validate_conventional_plan() -> None:
    plan = validate_plan(CONVENTIONAL)
    assert plan["quick_key"] == 12 and [g["name"] for g in plan["groups"]] == ["Repeaters", "Air"]
    first = plan["groups"][0]["channels"][0]
    assert first["modulation"] == "FM" and "tone" not in first
    tone = {"hz": 146_940_000, "tone": "100.0"}
    with pytest.raises(ProgramError, match="tones"):
        validate_plan({**CONVENTIONAL, "groups": [{"channels": [tone]}]})
    with pytest.raises(ProgramError, match="modulation"):
        validate_plan(
            {**CONVENTIONAL, "groups": [{"channels": [{"hz": 146_520_000, "modulation": "X"}]}]}
        )
    with pytest.raises(ProgramError, match="at least one channel"):
        validate_plan({**CONVENTIONAL, "groups": []})
    with pytest.raises(ProgramError, match="quick key"):
        validate_plan({**CONVENTIONAL, "quick_key": 100})


def test_add_conventional_system() -> None:
    mock = MockBCD996XT(seed=1)
    before = run(MemoryReader(mock.request).read())
    writer = ProgramWriter(mock.request)
    result = run(writer.add_system(CONVENTIONAL))
    assert result["checked"] == {"groups": 2, "channels": 3}
    after = run(MemoryReader(mock.request).read())
    assert unlinked(after["systems"][:-1]) == unlinked(before["systems"])
    new = after["systems"][-1]
    assert (new["type"], new["quick_key"], new["lockout"]) == ("CNV", "12", False)
    air = new["groups"][1]["channels"][0]
    assert (air["hz"], air["modulation"], air["priority"], air["lockout"]) == (
        121_100_000,
        "AM",
        True,
        True,
    )
    assert new["groups"][0]["channels"][0]["tone"] == "0"
    assert any(line.startswith("AGC,") for line in writer.raw)
    # Channels can only be appended to groups this writer created.
    existing_group = before["systems"][0]["groups"][0]["index"]
    with pytest.raises(ProgramError, match="refusing"):
        run(writer.send(f"ACC,{existing_group}"))
    run(writer.delete_system(result["index"]))
    assert run(MemoryReader(mock.request).read())["systems"] == before["systems"]


def test_trunked_quick_key_goes_on_every_site() -> None:
    mock = MockBCD996XT(seed=1)
    result = run(ProgramWriter(mock.request).add_system({**PLAN, "quick_key": 7}))
    assert [s["quick_key"] for s in result["system"]["sites"]] == ["7", "7"]


def test_write_test_cli_conventional(capsys: pytest.CaptureFixture[str]) -> None:
    mock = MockBCD996XT(seed=1)
    before = run(MemoryReader(mock.request).read())["systems"]
    assert run(_write_test("-", 0, False, mock, plan=WRITE_TEST_CONVENTIONAL)) == 0
    out = capsys.readouterr().out
    assert "matches ({'groups': 1, 'channels': 4})" in out and "deleted it again" in out
    assert "CSY,CNV,0" in out and "CIN," in out
    assert run(MemoryReader(mock.request).read())["systems"] == before


def test_tone_test_cli(capsys: pytest.CaptureFixture[str]) -> None:
    from bcdcontrol.cli import TONE_ATTEMPTS, _tone_test

    mock = MockBCD996XT(seed=1)
    before = run(MemoryReader(mock.request).read())["systems"]
    assert run(_tone_test("-", 0, mock)) == 0
    out = capsys.readouterr().out
    assert out.count("-> STUCK") == len(TONE_ATTEMPTS)  # the simulator keeps every code
    assert "deleted the test system again" in out
    assert run(MemoryReader(mock.request).read())["systems"] == before
