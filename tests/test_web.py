"""The web service against the simulated scanner."""

from __future__ import annotations

import base64
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from bcdcontrol.scanner import SimulatedScanner
from bcdcontrol.web.config import ConfigError, Settings
from bcdcontrol.web.server import Guard, create_app
from bcdcontrol.web.store import Store

SITES_CSV = """RFSS,Site Dec,Site Hex,Site NAC,Description,County Name,Lat,Lon,Range,Frequencies
1,001,1,19F,"Richmond","Chesterfield",37.5,-77.5,30,851.012500c,851.262500,852.037500
1,002,2,19F,"Henrico","Henrico",37.6,-77.4,20,853.112500c
"""

TG_CSV = """Decimal,Hex,Alpha Tag,Mode,Description,Tag,Category
1201,4b1,VSP Ric 1,D,State Police Richmond,Law Dispatch,State Police
1202,4b2,VSP Ric 2,De,Partly encrypted,Law Tac,State Police
1203,4b3,VSP Enc,DE,Encrypted,Law Tac,State Police
1301,515,Fire Disp,T,TDMA,Fire Dispatch,Fire
1302,516,Fire Ops,D,Fire ops,Fire-Tac,Fire
"""

LIST_CSV = """Frequency,Alpha Tag,Mode,Tag,Description,Tone
146.940,W4XYZ,FM,Repeaters,Downtown,100.0
147.000,K4ABC,FMN,Repeaters,,
121.500,Guard,AM,Aviation,,
"""


def make_client(tmp_path: Path, password: str | None = None) -> TestClient:
    settings = Settings(simulate=True, data_dir=tmp_path, password=password)
    scanner = SimulatedScanner(seed=3)
    scanner.poll_interval = 0.01
    app = create_app(settings, scanner=scanner, store=Store(tmp_path / "test.sqlite3"))
    return TestClient(Guard(app, password))  # type: ignore[arg-type]


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    with make_client(tmp_path) as c:
        wait_for(lambda: c.get("/api/info").json()["state"]["online"])
        yield c


def wait_for(check: Any, timeout: float = 10.0) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(0.05)
    raise AssertionError("timed out")


def test_settings_from_env() -> None:
    with pytest.raises(ConfigError, match="BCD_PORT"):
        Settings.from_env({})
    with pytest.raises(ConfigError, match="number"):
        Settings.from_env({"BCD_SIMULATE": "1", "BCD_BAUD": "fast"})
    s = Settings.from_env({"BCD_PORT": "/dev/ttyUSB0", "BCD_BAUD": "57600", "BCD_PASSWORD": "x"})
    assert (s.port, s.baud, s.password, s.simulate) == ("/dev/ttyUSB0", 57600, "x", False)


def test_info_command_and_presets(client: TestClient) -> None:
    info = client.get("/api/info").json()
    assert info["scanner"]["simulated"] and info["scanner"]["model"] == "BCD996XT"
    assert info["scanner"]["audio"]["rate"] == 16000
    assert client.post("/api/command", json={"action": "hold"}).status_code == 200
    assert client.post("/api/command", json={"action": "volume", "value": 7}).status_code == 200
    wait_for(lambda: client.get("/api/info").json()["state"]["volume"] == 7)
    bad = client.post("/api/command", json={"action": "volume", "value": 99})
    assert bad.status_code == 409 and "0-15" in bad.json()["detail"]
    tune = client.post("/api/command", json={"action": "tune", "value": 121_900_000})
    assert tune.status_code == 200

    assert (
        client.post("/api/presets", json={"name": "Ground", "frequency_hz": 5}).status_code == 422
    )
    pid = client.post("/api/presets", json={"name": "Ground", "frequency_hz": 121_900_000}).json()
    assert [p["name"] for p in client.get("/api/presets").json()] == ["Ground"]
    assert client.delete(f"/api/presets/{pid['id']}").status_code == 204
    assert client.delete(f"/api/presets/{pid['id']}").status_code == 404


def test_transmissions_are_logged(client: TestClient) -> None:
    rows = wait_for(lambda: client.get("/api/transmissions").json(), timeout=20)
    assert rows[0]["started_at"] and (rows[0]["channel"] or rows[0]["talkgroup"])


def test_password(tmp_path: Path) -> None:
    with make_client(tmp_path, password="s3cret") as c:
        assert c.get("/healthz").json()["ok"] is True
        r = c.get("/api/info")
        assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
        bad = base64.b64encode(b"admin:nope").decode()
        assert c.get("/api/info", headers={"authorization": f"Basic {bad}"}).status_code == 401
        good = base64.b64encode(b"anyone:s3cret").decode()
        r = c.get("/api/info", headers={"authorization": f"Basic {good}"})
        assert r.status_code == 200 and "bcdc_session" in r.headers["set-cookie"]
        assert r.headers["x-frame-options"] == "DENY"
        # The cookie alone now works (the WebSocket and MP3 stream rely on it).
        assert c.get("/api/presets").status_code == 200
        with c.websocket_connect("/api/ws") as ws:
            assert ws.receive_json()["type"] == "snapshot"
        c.cookies.clear()
        assert c.get("/api/presets").status_code == 401


def test_websocket_state_and_audio(client: TestClient) -> None:
    with client.websocket_connect("/api/ws") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot" and snap["scanner"]["simulated"]
        ws.send_json({"type": "listen", "on": True})
        got_audio = got_state = False
        for _ in range(500):
            msg = ws.receive()
            if msg.get("bytes"):
                got_audio = len(msg["bytes"]) == 3200
            elif '"state"' in (msg.get("text") or ""):
                got_state = True
            if got_audio and got_state:
                break
        assert got_audio and got_state


def test_frequency_list_and_program(client: TestClient) -> None:
    r = client.post(
        "/api/frequency-lists/import", json={"name": "HAM 2M", "content": LIST_CSV}
    ).json()
    assert r["added"] == 3 and any("tone" in w for w in r["warnings"])
    flist = client.get(f"/api/frequency-lists/{r['list_id']}").json()
    assert [c["modulation"] for c in flist["channel_list"]] == ["FM", "NFM", "AM"]
    assert client.post("/api/frequency-lists", json={"name": "ham 2m"}).status_code == 409

    channels = flist["channel_list"]
    channels[0]["priority"] = True
    saved = client.put(
        f"/api/frequency-lists/{flist['id']}",
        json={"name": "HAM 2M", "channel_list": channels},
    ).json()
    assert saved["channel_list"][0]["priority"] is True

    body = {"list_id": flist["id"], "quick_key": 12, "lockout": True}
    preview = client.post("/api/programs/preview", json=body).json()
    assert preview["counts"] == {"groups": 2, "channels": 3}
    assert preview["plan"]["type"] == "CNV" and preview["plan"]["quick_key"] == 12

    run = client.post("/api/programs", json=body)
    assert run.status_code == 202
    done = wait_for(
        lambda: (
            (p := client.get(f"/api/programs/{run.json()['id']}").json())["status"]
            in ("done", "failed")
            and p
        )
    )
    assert done["status"] == "done", done["error"]
    assert done["counts"] == {"groups": 2, "channels": 3} and done["scanner_index"] > 0
    assert "CSY,CNV,0" in done["raw"]

    backup = client.get(f"/api/backups/{done['backup_id']}").json()
    assert backup["status"] == "done" and backup["memory"]["systems"]
    dl = client.get(f"/api/backups/{done['backup_id']}/download")
    assert "attachment" in dl.headers["content-disposition"] and dl.json()["raw"]

    # Read the memory again: the new system is there.
    bid = client.post("/api/backups").json()["id"]
    after = wait_for(
        lambda: (b := client.get(f"/api/backups/{bid}").json())["status"] == "done" and b
    )
    assert after["memory"]["systems"][-1]["name"] == "HAM 2M"
    assert client.delete(f"/api/backups/{bid}").status_code == 204


def test_trunked_system_import_preview_and_program(client: TestClient) -> None:
    system = client.post("/api/systems", json={"name": "VA STARS", "system_type": "P25S"}).json()
    sid = system["id"]
    r = client.post(f"/api/systems/{sid}/import", json={"content": SITES_CSV}).json()
    assert r == {"kind": "sites", "added": 2, "warnings": []}
    r = client.post(f"/api/systems/{sid}/import", json={"content": TG_CSV}).json()
    assert r["kind"] == "talkgroups" and r["added"] == 5
    bad = client.post(f"/api/systems/{sid}/import", json={"content": "a,b\n1,2"})
    assert bad.status_code == 422

    detail = client.get(f"/api/systems/{sid}").json()
    assert [s["frequencies"] for s in detail["site_list"]][1] == [853_112_500]
    site_ids = [s["id"] for s in detail["site_list"]]
    assert client.get("/api/systems").json()[0]["talkgroups"] == 5

    body = {"system_id": sid, "site_ids": site_ids[:1], "categories": None}
    preview = client.post("/api/programs/preview", json=body).json()
    # T (TDMA) and E (encrypted) are left out; "De" (partly encrypted) stays.
    assert preview["counts"] == {"sites": 1, "frequencies": 3, "groups": 2, "talkgroups": 3}
    assert len(preview["notes"]) == 2
    tgs = {t["tgid"] for g in preview["plan"]["groups"] for t in g["talkgroups"]}
    assert tgs == {1201, 1202, 1302}

    only = client.post("/api/programs/preview", json={**body, "categories": ["Fire"]}).json()
    assert only["counts"]["talkgroups"] == 1
    nosite = client.post("/api/programs/preview", json={**body, "site_ids": []})
    assert nosite.status_code == 422

    run = client.post("/api/programs", json=body).json()
    done = wait_for(
        lambda: (
            (p := client.get(f"/api/programs/{run['id']}").json())["status"] in ("done", "failed")
            and p
        )
    )
    assert done["status"] == "done", done["error"]
    assert [p["id"] for p in client.get("/api/programs").json()] == [run["id"]]

    # Motorola sites below 806 MHz aren't supported.
    client.put(
        f"/api/systems/{sid}",
        json={
            "name": "VA STARS",
            "system_type": "MOT",
            "site_list": [{"name": "Low", "frequencies": [460_000_000]}],
        },
    )
    low = client.get(f"/api/systems/{sid}").json()["site_list"][0]["id"]
    r = client.post("/api/programs/preview", json={**body, "site_ids": [low]})
    assert r.status_code == 422 and "806" in r.json()["detail"]
    assert client.delete(f"/api/systems/{sid}").status_code == 204


def test_memory_busy_and_unknown_api(client: TestClient) -> None:
    assert client.get("/api/nope").status_code == 404
    store: Store = client.app.app.state.store  # type: ignore[attr-defined]
    reading = store.start_backup()  # as if a read were under way
    again = client.post("/api/backups")
    assert again.status_code == 409 and "in use" in again.json()["detail"]
    assert client.post("/api/programs", json={"list_id": 1}).status_code == 404
    store.fail_interrupted()
    assert store.backup(reading)["status"] == "failed"
    assert client.post("/api/backups").status_code == 202
