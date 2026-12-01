import asyncio
from typing import Any

import pytest

from bcdcontrol.scanner import CommandRejected, SimulatedScanner, TransmissionTracker
from bcdcontrol.scanner.protocol import (
    ProtocolError,
    Reception,
    check,
    format_frequency,
    key_sequence_for_frequency,
    parse_glg,
    parse_sts,
)
from bcdcontrol.scanner.simulator import MockBCD996XT


class Listener:
    def __init__(self) -> None:
        self.states: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.audio_bytes = 0

    def state(self, state: dict[str, Any]) -> None:
        self.states.append(state)

    def event(self, event: dict[str, Any]) -> None:
        self.events.append(event)

    def audio(self, pcm: bytes) -> None:
        self.audio_bytes += len(pcm)


def demo() -> SimulatedScanner:
    scanner = SimulatedScanner(seed=3)
    scanner.poll_interval = 0.01
    return scanner


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_parse_glg_conventional() -> None:
    rx = parse_glg("GLG,01544300,FM,0,0,County,Fire,Fire Dispatch,1,0,1,2,")
    assert rx.frequency_hz == 154_430_000
    assert rx.talkgroup is None
    assert (rx.system, rx.group_name, rx.channel) == ("County", "Fire", "Fire Dispatch")
    assert rx.squelch_open and rx.active


def test_parse_glg_trunked_and_idle() -> None:
    rx = parse_glg("GLG,4417,DIGITAL,0,0,Metro,Interop,,1,0,3,10,293")
    assert rx.talkgroup == "4417" and rx.frequency_hz is None and rx.nac == "293"
    idle = parse_glg("GLG,,,,,,,,,,,,")
    assert not idle.active and not idle.squelch_open


def test_check_rejects_errors() -> None:
    with pytest.raises(ProtocolError):
        check("KEY", "ERR")
    with pytest.raises(ProtocolError):
        check("VOL", "VOL,NG")
    with pytest.raises(ProtocolError):
        check("GLG", "STS,1")


def test_parse_sts_lines() -> None:
    d = parse_sts("STS,111,A,  ,B,  ,C,  ,1,0,0,0,0,0,4,1,1")
    assert d.lines == ["A", "B", "C"]
    assert d.squelch_open and d.signal == 4


def test_frequency_entry_keys() -> None:
    assert format_frequency(154_430_000) == "154.43"
    assert format_frequency(118_000_000) == "118"
    assert key_sequence_for_frequency(121_900_000) == [
        "KEY,1,P",
        "KEY,2,P",
        "KEY,1,P",
        "KEY,.,P",
        "KEY,9,P",
        "KEY,H,P",
    ]


def test_mock_scans_and_holds() -> None:
    clock = Clock()
    mock = MockBCD996XT(seed=1, clock=clock, busy=1.0)
    assert mock.handle("MDL") == "MDL,BCD996XT"
    seen = set()
    for _ in range(200):
        clock.t += 0.25
        rx = parse_glg(mock.handle("GLG"))
        if rx.squelch_open:
            seen.add(rx.channel or rx.talkgroup)
    assert len(seen) > 1  # it scanned and stopped on several channels
    assert mock.handle("KEY,H,P") == "KEY,OK" and mock.hold
    assert parse_glg(mock.handle("GLG")).active
    assert mock.handle("VOL,12") == "VOL,OK" and mock.handle("VOL") == "VOL,12"
    assert mock.handle("VOL,99") == "ERR"


def test_mock_direct_frequency_entry() -> None:
    mock = MockBCD996XT(seed=2, clock=Clock())
    for cmd in key_sequence_for_frequency(121_900_000):
        assert mock.handle(cmd) == "KEY,OK"
    assert mock.hold and mock.current.frequency_hz == 121_900_000
    assert "Ground" in parse_sts(mock.handle("STS")).lines


def test_tracker_start_and_end_after_hang_time() -> None:
    t = TransmissionTracker(hang_time=1.0)
    on = Reception(frequency_hz=154_430_000, channel="Fire", squelch_open=True)
    off = Reception(frequency_hz=154_430_000, channel="Fire", squelch_open=False)
    ev = t.update(on, 400, 0.0)
    assert [e["kind"] for e in ev] == ["transmission_start"]
    assert t.update(on, 500, 0.5) == []
    assert t.update(off, None, 1.0) == []
    assert t.update(on, 450, 1.5) == []  # reopened within hang time: same transmission
    assert t.update(off, None, 2.0) == []
    end = t.update(off, None, 3.1)
    assert [e["kind"] for e in end] == ["transmission_end"]
    assert end[0]["uid"] == ev[0]["uid"] and end[0]["meta"]["rssi"] == 500


def test_tracker_splits_on_channel_change() -> None:
    t = TransmissionTracker()
    a = Reception(frequency_hz=1, squelch_open=True)
    b = Reception(frequency_hz=2, squelch_open=True)
    t.update(a, None, 0)
    kinds = [e["kind"] for e in t.update(b, None, 0.2)]
    assert kinds == ["transmission_end", "transmission_start"]


async def test_simulated_scanner_end_to_end() -> None:
    scanner = demo()
    listener = Listener()
    task = asyncio.create_task(scanner.run(listener))
    await asyncio.sleep(0.2)
    assert scanner.online and listener.states[-1]["model"] == "BCD996XT"
    await scanner.command("hold")
    await scanner.command("volume", 5)
    assert scanner.volume == 5
    with pytest.raises(CommandRejected):
        await scanner.command("volume", 40)
    with pytest.raises(CommandRejected):
        await scanner.command("key", "Z")
    with pytest.raises(CommandRejected):
        await scanner.command("read_memory")
    scanner.set_audio(True)
    await asyncio.sleep(0.3)
    scanner.set_audio(False)
    assert listener.audio_bytes > 0
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_offline_commands_are_rejected() -> None:
    scanner = demo()
    with pytest.raises(CommandRejected, match="connect"):
        await scanner.command("scan")
