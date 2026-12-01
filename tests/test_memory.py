import asyncio

import pytest

from bcdcontrol.scanner import CommandRejected
from bcdcontrol.scanner.memory import (
    ALLOWED,
    FIELDS,
    MemoryReader,
    MemoryReadError,
    parse,
)
from bcdcontrol.scanner.simulator import MockBCD996XT
from tests.test_scanner import Listener, demo


def test_parse_uses_spec_field_order() -> None:
    # A reply laid out as in the BCD996XT spec: reserved fields dropped, values named.
    sin = parse("SIN", "SIN,P25S,STARS,3,2,0,2,,,,,,-1,250,251,260,1,.,0,,,,,NONE,1,1,400,0,")
    assert sin["SYS_TYPE"] == "P25S" and sin["NAME"] == "STARS" and sin["FWD_INDEX"] == "250"
    assert sin["CHN_GRP_HEAD"] == "251" and sin["PROTECT"] == "0" and "extra" not in sin
    tin = parse("TIN", "TIN,RFD Tac 2,34640,0,0,0,0,-1,-1,10,20,0,0,NONE,OFF,0,0")
    assert (tin["TGID"], tin["SYS_INDEX"], tin["GRP_INDEX"]) == ("34640", "10", "20")
    # Newer firmware may append fields: kept, not misread.
    more = parse("TFQ", "TFQ,08510125,,0,-1,-1,10,11,0,NONE,0,,X,Y")
    assert more["FRQ"] == "08510125" and more["extra"] == ["X", "Y"]


def test_parse_errors() -> None:
    for reply in ("ERR", "SIN,NG"):
        with pytest.raises(MemoryReadError, match="refused"):
            parse("SIN", reply)
    with pytest.raises(MemoryReadError, match="fields"):
        parse("GIN", "GIN,T,Police,1")
    with pytest.raises(MemoryReadError, match="unexpected"):
        parse("GIN", "CIN," + "," * 30)


def test_only_read_commands_are_allowed() -> None:
    for ok in ("PRG", "EPG", "MEM", "SIH", "SIN,12", "TRN,12", "GIN,5", "TIN,99", "TFQ,7"):
        assert ALLOWED.match(ok), ok
    for bad in ("CLR", "DSY,12", "CSY,P25S,0", "SIN,12,NAME", "TIN,1,X,1201", "ACT,5", "DCH,3",
                "AST,1,", "KEY,H,P", "SIN,", "SIN,-1", "COM,9600,9600"):  # fmt: skip
        assert not ALLOWED.match(bad), bad

    async def never(command: str) -> str:
        raise AssertionError("must not reach the scanner")

    with pytest.raises(MemoryReadError, match="refusing"):
        asyncio.run(MemoryReader(never).send("CLR"))


def test_read_mock_memory_and_leave_program_mode() -> None:
    mock = MockBCD996XT(seed=1)
    sent: list[str] = []

    async def request(command: str) -> str:
        sent.append(command)
        return await mock.request(command)

    data = asyncio.run(MemoryReader(request).read())
    assert sent[0] == "PRG" and sent[-1] == "EPG" and not mock.program
    assert all(ALLOWED.match(c) for c in sent)
    assert data["counts"] == {
        "systems": 3, "sites": 1, "frequencies": 3, "groups": 8, "channels": 7, "talkgroups": 4,
    }  # fmt: skip
    metro = data["systems"][2]
    assert metro["type"] == "P25S" and metro["type_name"] == "P25"
    assert [t["tgid"] for g in metro["groups"] for t in g["talkgroups"]] == [
        "1201", "1203", "4417", "4522",
    ]  # fmt: skip
    assert metro["sites"][0]["frequencies"][0]["hz"] == 851_012_500
    county = data["systems"][0]
    assert county["groups"][0]["channels"][0] == {
        **county["groups"][0]["channels"][0],
        "name": "Fire Dispatch",
        "hz": 154_430_000,
        "modulation": "FM",
    }


def test_layout_mismatch_stops_and_still_exits_program_mode() -> None:
    mock = MockBCD996XT(seed=1)

    async def request(command: str) -> str:
        reply = await mock.request(command)
        if command.startswith("GIN,"):
            # Simulate a firmware that inserts a field: SYS_INDEX no longer lines up.
            name, first, *rest = reply.split(",")
            reply = ",".join([name, first, "NEW", *rest])
        return reply

    with pytest.raises(MemoryReadError, match="SYS_INDEX"):
        asyncio.run(MemoryReader(request).read())
    assert not mock.program


def test_program_mode_refused() -> None:
    async def request(command: str) -> str:
        return "PRG,NG" if command == "PRG" else "ERR"

    with pytest.raises(MemoryReadError, match="program mode"):
        asyncio.run(MemoryReader(request).read())


def test_memory_commands_need_program_mode_in_mock() -> None:
    mock = MockBCD996XT(seed=1)
    assert mock.handle("SIH") == "SIH,NG"
    assert mock.handle("PRG") == "PRG,OK"
    assert mock.handle("SIH").startswith("SIH,")
    assert len(mock.handle("SIN,100").split(",")) == len(FIELDS["SIN"]) + 1


async def test_read_memory_pauses_polling() -> None:
    scanner = demo()
    listener = Listener()
    task = asyncio.create_task(scanner.run(listener))
    await asyncio.sleep(0.1)
    result = await scanner.read_memory()
    assert result["model"] == "BCD996XT" and result["counts"]["talkgroups"] == 4
    assert result["memory"]["counts"] == result["counts"]
    assert result["raw"][0] == "PRG -> PRG,OK" and result["raw"][-1] == "EPG -> EPG,OK"
    assert any(s.get("busy") for s in listener.states)
    await asyncio.sleep(0.1)
    assert listener.states[-1].get("busy") is None
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_read_memory_offline() -> None:
    with pytest.raises(CommandRejected):
        await demo().read_memory()
