"""The web service: REST API, live WebSocket, MP3 stream and the single-page interface."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from contextlib import asynccontextmanager
from importlib.resources import files
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.websockets import WebSocketDisconnect

from .. import __version__
from ..scanner import CommandRejected, ProgramError, Scanner, SimulatedScanner, validate_plan
from . import freqcsv, plans, rrcsv
from .config import Settings
from .hub import Client, Hub
from .store import Conflict, NotFound, Store

log = logging.getLogger(__name__)

MODULATIONS = ("AUTO", "AM", "FM", "NFM")
MAX_CHANNELS = 2000
PRUNE_EVERY_S = 3600

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
    (b"x-frame-options", b"DENY"),
    (
        b"content-security-policy",
        b"default-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
        b"style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; "
        b"base-uri 'none'; form-action 'self'",
    ),
]


class Guard:
    """ASGI middleware: security headers, and the optional password (HTTP Basic).

    A successful Basic login also sets a session cookie, so the WebSocket and the MP3 stream
    work in browsers that don't resend Basic credentials on those requests.
    """

    COOKIE = "bcdc_session"

    def __init__(self, app: ASGIApp, password: str | None) -> None:
        self.app = app
        self.password = password
        self.token = (
            hmac.new(secrets.token_bytes(32), password.encode(), hashlib.sha256).hexdigest()
            if password
            else ""
        )

    def _check(self, scope: Scope) -> tuple[bool, bool]:
        """(allowed, set_cookie)"""
        if not self.password:
            return True, False
        headers = {k.decode().lower(): v.decode("latin-1") for k, v in scope["headers"]}
        for part in headers.get("cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.COOKIE and hmac.compare_digest(value, self.token):
                return True, False
        auth = headers.get("authorization", "")
        if auth.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(auth[6:]).decode()
            except ValueError:
                return False, False
            _, _, given = decoded.partition(":")
            if hmac.compare_digest(given.encode(), self.password.encode()):
                return True, True
        return False, False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or scope.get("path") == "/healthz":
            await self.app(scope, receive, send)
            return
        allowed, set_cookie = self._check(scope)
        if not allowed:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 4401})
                return
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"www-authenticate", b'Basic realm="bcd-control", charset="UTF-8"'),
                        (b"content-type", b"text/plain"),
                        *SECURITY_HEADERS,
                    ],
                }
            )
            await send({"type": "http.response.body", "body": b"Password required"})
            return

        async def send_with_headers(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", [])) + SECURITY_HEADERS
                if set_cookie:
                    secure = "; Secure" if scope.get("scheme") == "https" else ""
                    cookie = (
                        f"{self.COOKIE}={self.token}; Path=/; HttpOnly; SameSite=Strict{secure}"
                    )
                    headers.append((b"set-cookie", cookie.encode()))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


# ---- request bodies -----------------------------------------------------------------------
class CommandIn(BaseModel):
    action: str = Field(max_length=32)
    value: str | int | None = None


class PresetIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    frequency_hz: int = Field(ge=25_000_000, le=1_300_000_000)


class ChannelIn(BaseModel):
    group_name: str = Field(default="", max_length=64)
    name: str = Field(default="", max_length=64)
    hz: int = Field(ge=25_000_000, le=1_300_000_000)
    modulation: str = "AUTO"
    lockout: bool = False
    priority: bool = False
    notes: str = Field(default="", max_length=255)

    @field_validator("modulation")
    @classmethod
    def _modulation(cls, v: str) -> str:
        v = v.upper()
        if v not in MODULATIONS:
            raise ValueError(f"modulation must be one of {', '.join(MODULATIONS)}")
        return v


class ListIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    notes: str = Field(default="", max_length=5000)


class ListSave(ListIn):
    channel_list: list[ChannelIn] = Field(max_length=MAX_CHANNELS)


class ListImport(BaseModel):
    list_id: int | None = None
    name: str | None = Field(default=None, max_length=100)
    content: str = Field(max_length=2_000_000)
    replace: bool = False


class SiteIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    county: str = Field(default="", max_length=128)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    range_mi: float | None = Field(default=None, ge=0, le=125)
    frequencies: list[int] = Field(max_length=64)

    @field_validator("frequencies")
    @classmethod
    def _freqs(cls, v: list[int]) -> list[int]:
        for hz in v:
            if not 25_000_000 <= hz <= 1_300_000_000:
                raise ValueError(f"frequency {hz} Hz is outside 25-1300 MHz")
        return v


class TalkgroupIn(BaseModel):
    tgid: int = Field(gt=0, le=16_777_215)
    alpha_tag: str = Field(default="", max_length=64)
    mode: str = Field(default="", max_length=8)
    description: str = Field(default="", max_length=255)
    tag: str = Field(default="", max_length=64)
    category: str = Field(default="", max_length=128)


class SystemIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    system_type: str = "P25S"
    notes: str = Field(default="", max_length=5000)

    @field_validator("system_type")
    @classmethod
    def _type(cls, v: str) -> str:
        if v not in plans.TRUNK_TYPES:
            raise ValueError("system_type must be P25S or MOT")
        return v


class SystemSave(SystemIn):
    site_list: list[SiteIn] | None = Field(default=None, max_length=500)
    talkgroup_list: list[TalkgroupIn] | None = Field(default=None, max_length=20_000)


class SystemImport(BaseModel):
    """A RadioReference sites or talkgroups CSV export, into a system."""

    content: str = Field(max_length=5_000_000)
    #: Replace the system's sites or talkgroups instead of adding to them.
    replace: bool = False


class ProgramIn(BaseModel):
    """A frequency list (`list_id`) or a trunked system (`system_id` with `site_ids`)."""

    list_id: int | None = None
    system_id: int | None = None
    site_ids: list[int] = Field(default_factory=list, max_length=500)
    categories: list[str] | None = Field(default=None, max_length=500)
    name: str = Field(default="", max_length=64)
    lockout: bool = False
    quick_key: int | None = Field(default=None, ge=0, le=99)


# ---- the app ------------------------------------------------------------------------------
def make_scanner(settings: Settings) -> Scanner:
    if settings.simulate:
        return SimulatedScanner(hang_time=settings.hang_time)
    return Scanner(
        port=settings.port,
        baud=settings.baud,
        audio_device=settings.audio_device,
        hang_time=settings.hang_time,
        name=settings.name,
    )


def static_dir() -> Path | None:
    path = Path(str(files("bcdcontrol"))) / "static"
    return path if (path / "index.html").is_file() else None


def create_app(
    settings: Settings, scanner: Scanner | None = None, store: Store | None = None
) -> FastAPI:
    scanner = scanner or make_scanner(settings)
    store = store or Store(settings.data_dir / "bcd-control.sqlite3")
    hub = Hub(scanner, store)
    tasks: set[asyncio.Task[Any]] = set()

    def background(coro: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    async def prune() -> None:
        while True:
            with contextlib.suppress(Exception):
                store.prune_transmissions(settings.keep_days)
            await asyncio.sleep(PRUNE_EVERY_S)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store.fail_interrupted()
        background(scanner.run(hub))
        background(prune())
        log.info(
            "bcd-control %s on %s:%s (%s)",
            __version__,
            settings.host,
            settings.http_port,
            "simulated scanner" if settings.simulate else settings.port,
        )
        yield
        for t in list(tasks):
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="bcd-control", version=__version__, lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url="/api/openapi.json")  # fmt: skip
    app.state.hub, app.state.store, app.state.scanner = hub, store, scanner
    api = APIRouter(prefix="/api")

    @app.exception_handler(NotFound)
    async def _not_found(_: Request, exc: NotFound) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(Conflict)
    async def _conflict(_: Request, exc: Conflict) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(plans.PlanError)
    async def _plan_error(_: Request, exc: plans.PlanError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, Any]:
        """For the container health check; needs no password and tells nothing private."""
        return {"ok": True, "scanner_online": scanner.online}

    # ---- scanner ---------------------------------------------------------------------
    @api.get("/info")
    async def info() -> dict[str, Any]:
        return {
            "version": __version__,
            "scanner": scanner.describe(),
            "state": scanner.last_state,
            "keep_days": settings.keep_days,
        }

    @api.post("/command")
    async def command(body: CommandIn) -> dict[str, str]:
        try:
            await scanner.command(body.action, body.value)
        except CommandRejected as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"action": body.action}

    @api.get("/transmissions")
    async def transmissions(limit: int = 100) -> list[dict[str, Any]]:
        return store.transmissions(max(1, min(limit, 1000)))

    @api.get("/presets")
    async def presets() -> list[dict[str, Any]]:
        return store.presets()

    @api.post("/presets", status_code=201)
    async def add_preset(body: PresetIn) -> dict[str, int]:
        return {"id": store.add_preset(body.name.strip(), body.frequency_hz)}

    @api.delete("/presets/{preset_id}", status_code=204)
    async def delete_preset(preset_id: int) -> None:
        store.delete_preset(preset_id)

    # ---- memory backups --------------------------------------------------------------
    def ensure_free() -> None:
        if not scanner.online:
            raise HTTPException(409, scanner.error or "The scanner is not connected")
        if store.memory_busy():
            raise HTTPException(409, "The scanner's memory is already in use")

    async def read_into(backup_id: int) -> bool:
        try:
            result = await scanner.read_memory()
        except CommandRejected as exc:
            store.fail_backup(backup_id, str(exc))
            return False
        except Exception as exc:  # never leave a read stuck
            log.exception("memory read failed")
            store.fail_backup(backup_id, f"internal error: {type(exc).__name__}")
            return False
        store.finish_backup(backup_id, result)
        log.info("memory read: %s in %ss", result["counts"], result["seconds"])
        return True

    async def run_backup(backup_id: int) -> None:
        await read_into(backup_id)
        hub.notify("backups")

    @api.get("/backups")
    async def backups() -> list[dict[str, Any]]:
        return store.backups()

    @api.post("/backups", status_code=202)
    async def start_backup() -> dict[str, int]:
        ensure_free()
        backup_id = store.start_backup()
        background(run_backup(backup_id))
        hub.notify("backups")
        return {"id": backup_id}

    @api.get("/backups/{backup_id}")
    async def backup(backup_id: int) -> dict[str, Any]:
        out = store.backup(backup_id, with_data=True)
        out.pop("raw", None)
        return out

    @api.get("/backups/{backup_id}/download")
    async def download_backup(backup_id: int) -> Response:
        data = store.backup(backup_id, with_data=True)
        name = f"bcd996xt-memory-{data['created_at'][:10]}-{backup_id}.json"
        return Response(
            json.dumps(data, indent=1),
            media_type="application/json",
            headers={"content-disposition": f'attachment; filename="{name}"'},
        )

    @api.delete("/backups/{backup_id}", status_code=204)
    async def delete_backup(backup_id: int) -> None:
        store.delete_backup(backup_id)

    # ---- programming -----------------------------------------------------------------
    def make_plan(body: ProgramIn) -> tuple[str, dict[str, Any], list[str]]:
        if (body.system_id is None) == (body.list_id is None):
            raise HTTPException(422, "Choose a frequency list or a trunked system")
        if body.list_id is not None:
            flist = store.get_list(body.list_id)
            plan = plans.list_plan(
                flist,
                flist["channel_list"],
                name=body.name,
                lockout=body.lockout,
                quick_key=body.quick_key,
            )
            source, notes = f"list:{body.list_id}", list[str]()
        else:
            assert body.system_id is not None
            if not body.site_ids:
                raise HTTPException(422, "Choose at least one site")
            plan, notes = plans.system_plan(
                store.get_system(body.system_id),
                body.site_ids,
                name=body.name,
                categories=body.categories,
                lockout=body.lockout,
                quick_key=body.quick_key,
            )
            source = f"system:{body.system_id}"
        try:
            plan = validate_plan(plan)
        except ProgramError as exc:
            raise HTTPException(422, str(exc)) from exc
        return source, plan, notes

    async def run_program(program_id: int, backup_id: int, plan: dict[str, Any]) -> None:
        values: dict[str, Any]
        try:
            ok = await read_into(backup_id)
            hub.notify("backups")
            if not ok:
                reason = store.backup(backup_id)["error"]
                values = {
                    "status": "failed",
                    "error": f"The backup before writing failed ({reason}). Nothing was written.",
                }
            else:
                store.update_program(program_id, status="writing")
                hub.notify("programs")
                result = await scanner.program_system(plan)
                raw = [str(x) for x in result.get("raw") or []]
                values = {"seconds": result.get("seconds"), "raw": "\n".join(raw)}
                if result["ok"]:
                    values.update(
                        status="done",
                        scanner_index=result.get("index"),
                        counts=dict(result.get("counts") or {}),
                    )
                else:
                    values.update(
                        status="failed",
                        error=f"{result.get('error') or 'failed'}. {plans.outcome(raw)}",
                    )
        except CommandRejected as exc:
            values = {"status": "failed", "error": f"{exc}. Nothing was written."}
        except Exception as exc:  # never leave a run stuck
            log.exception("programming failed")
            values = {
                "status": "failed",
                "error": f"internal error: {type(exc).__name__}. Check the scanner for a partly "
                "written system.",
            }
        store.update_program(program_id, **values)
        log.info("programming run %s: %s", program_id, values["status"])
        hub.notify("programs")

    @api.get("/programs")
    async def programs() -> list[dict[str, Any]]:
        return store.programs()

    @api.get("/programs/{program_id}")
    async def program(program_id: int) -> dict[str, Any]:
        return store.program(program_id)

    @api.post("/programs/preview")
    async def preview_program(body: ProgramIn) -> dict[str, Any]:
        """What would be written; changes nothing."""
        _, plan, notes = make_plan(body)
        return {"plan": plan, "counts": plans.summary(plan), "notes": notes}

    @api.post("/programs", status_code=202)
    async def start_program(body: ProgramIn) -> dict[str, int]:
        source, plan, _ = make_plan(body)
        ensure_free()
        backup_id = store.start_backup()
        program_id = store.start_program(source, plan, plans.summary(plan), backup_id)
        background(run_program(program_id, backup_id, plan))
        hub.notify("programs")
        hub.notify("backups")
        return {"id": program_id}

    # ---- frequency lists -------------------------------------------------------------
    @api.get("/frequency-lists")
    async def lists() -> list[dict[str, Any]]:
        return store.lists()

    @api.post("/frequency-lists", status_code=201)
    async def create_list(body: ListIn) -> dict[str, Any]:
        return store.get_list(store.create_list(body.name, body.notes))

    @api.get("/frequency-lists/{list_id}")
    async def get_list(list_id: int) -> dict[str, Any]:
        return store.get_list(list_id)

    @api.put("/frequency-lists/{list_id}")
    async def save_list(list_id: int, body: ListSave) -> dict[str, Any]:
        channels = [c.model_dump() for c in body.channel_list]
        store.save_list(list_id, body.name, body.notes, channels)
        return store.get_list(list_id)

    @api.delete("/frequency-lists/{list_id}", status_code=204)
    async def delete_list(list_id: int) -> None:
        store.delete_list(list_id)

    @api.post("/frequency-lists/import")
    async def import_list(body: ListImport) -> dict[str, Any]:
        try:
            parsed = freqcsv.parse(body.content)
        except freqcsv.CsvError as exc:
            raise HTTPException(422, str(exc)) from exc
        channels = [
            ChannelIn(group_name=c.group, name=c.name, hz=c.hz, modulation=c.modulation,
                      notes=c.notes).model_dump()
            for c in parsed.channels
        ]  # fmt: skip
        if body.list_id is not None:
            existing = 0 if body.replace else len(store.channels(body.list_id))
            store.get_list(body.list_id)
            list_id = body.list_id
        else:
            name = (body.name or "").strip()
            if not name:
                raise HTTPException(422, "Give the new list a name")
            existing, list_id = 0, -1
        if existing + len(channels) > MAX_CHANNELS:
            raise HTTPException(422, f"A list can hold at most {MAX_CHANNELS} channels")
        if list_id < 0:
            list_id = store.create_list(name)
        store.add_channels(list_id, channels, body.replace)
        return {"list_id": list_id, "added": len(channels), "warnings": parsed.warnings}

    # ---- trunked systems -------------------------------------------------------------
    @api.get("/systems")
    async def systems() -> list[dict[str, Any]]:
        return store.systems()

    @api.post("/systems", status_code=201)
    async def create_system(body: SystemIn) -> dict[str, Any]:
        return store.get_system(store.create_system(body.name, body.system_type, body.notes))

    @api.get("/systems/{system_id}")
    async def get_system(system_id: int) -> dict[str, Any]:
        return store.get_system(system_id)

    @api.put("/systems/{system_id}")
    async def save_system(system_id: int, body: SystemSave) -> dict[str, Any]:
        store.save_system(
            system_id,
            body.name,
            body.system_type,
            body.notes,
            sites=None if body.site_list is None else [s.model_dump() for s in body.site_list],
            talkgroups=None
            if body.talkgroup_list is None
            else [t.model_dump() for t in body.talkgroup_list],
        )
        return store.get_system(system_id)

    @api.delete("/systems/{system_id}", status_code=204)
    async def delete_system(system_id: int) -> None:
        store.delete_system(system_id)

    @api.post("/systems/{system_id}/import")
    async def import_system(system_id: int, body: SystemImport) -> dict[str, Any]:
        """Add a RadioReference sites or talkgroups CSV export to the system."""
        system = store.get_system(system_id)
        try:
            parsed = rrcsv.parse(body.content)
        except rrcsv.ParseError as exc:
            raise HTTPException(422, str(exc)) from exc
        common = (system_id, system["name"], system["system_type"], system["notes"])
        if parsed.kind == "sites":
            new = [
                {
                    "name": s.name,
                    "county": s.county,
                    "lat": s.lat,
                    "lon": s.lon,
                    "range_mi": s.range_mi,
                    "frequencies": [f["hz"] for f in s.frequencies],
                }
                for s in parsed.sites
            ]
            keep = [] if body.replace else system["site_list"]
            store.save_system(*common, sites=[*keep, *new])
        else:
            store.save_system(
                *common,
                talkgroups=[t.__dict__ for t in parsed.talkgroups],
                replace_talkgroups=body.replace,
            )
        return {"kind": parsed.kind, "added": parsed.count, "warnings": parsed.warnings[:50]}

    # ---- live --------------------------------------------------------------------------
    @api.get("/live.mp3")
    async def live_mp3() -> StreamingResponse:
        """The scanner's audio as an endless MP3 stream (keeps playing on a locked phone)."""
        if scanner.describe()["audio"] is None:
            raise HTTPException(404, "This scanner has no audio input")
        from .livestream import mp3_stream

        queue = hub.add_mp3()

        async def body() -> AsyncIterator[bytes]:
            try:
                async for chunk in mp3_stream(queue, 16_000):
                    yield chunk
            finally:
                hub.remove_mp3(queue)

        return StreamingResponse(
            body(),
            media_type="audio/mpeg",
            headers={"cache-control": "no-store", "x-accel-buffering": "no"},
        )

    @app.websocket("/api/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()
        client = Client(socket)
        hub.add(client)
        pump = asyncio.create_task(client.pump())
        client.send(json.dumps({"type": "snapshot", "state": scanner.last_state,
                                "scanner": scanner.describe()}))  # fmt: skip
        try:
            while True:
                msg = json.loads(await socket.receive_text())
                if msg.get("type") == "listen":
                    hub.listen(client, bool(msg.get("on")))
        except (WebSocketDisconnect, json.JSONDecodeError, RuntimeError):
            pass
        finally:
            hub.remove(client)
            pump.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await pump

    app.include_router(api)

    @app.get("/api/{rest:path}", include_in_schema=False)
    async def api_404(rest: str) -> None:
        raise HTTPException(404, "Not found")

    ui = static_dir()
    if ui is not None:
        app.mount("/assets", StaticFiles(directory=ui / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> FileResponse:
            candidate = (ui / path).resolve()
            if path and candidate.is_file() and candidate.is_relative_to(ui.resolve()):
                return FileResponse(candidate)
            return FileResponse(ui / "index.html", headers={"cache-control": "no-cache"})
    else:

        @app.get("/", include_in_schema=False)
        async def no_ui() -> Response:
            return Response(
                "The web interface isn't built. Run `npm run build` in frontend/, "
                "or use the Docker image.",
                media_type="text/plain",
            )

    return app


def serve(settings: Settings) -> None:
    import uvicorn

    app = Guard(create_app(settings), settings.password)
    uvicorn.run(
        app,
        host=settings.host,
        port=settings.http_port,
        log_level=settings.log_level.lower(),
        ws_ping_interval=20,
    )
