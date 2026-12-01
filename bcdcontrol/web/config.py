"""Settings from environment variables (all start with BCD_)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class ConfigError(ValueError):
    pass


def _bool(value: str | None) -> bool:
    return (value or "").strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    #: Serial port of the scanner, e.g. /dev/ttyUSB0. Not needed with `simulate`.
    port: str | None = None
    baud: int = 115200
    #: ALSA capture device the scanner's audio is cabled into, e.g. plughw:CARD=Device,DEV=0.
    audio_device: str | None = None
    #: Run against the built-in simulated scanner instead of hardware.
    simulate: bool = False
    #: Seconds of closed squelch that end a transmission.
    hang_time: float = 1.5
    name: str = "BCD996XT"
    data_dir: Path = Path("data")
    host: str = "0.0.0.0"  # noqa: S104 - a container listens on all interfaces
    http_port: int = 8080
    #: When set, the web interface asks for this password (HTTP Basic; any user name).
    password: str | None = None
    #: How many days of the transmission log to keep (0 keeps everything).
    keep_days: int = 30
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        e = dict(os.environ if env is None else env)

        def num(key: str, default: float, kind: type = int) -> float:
            raw = e.get(key)
            if raw is None or raw.strip() == "":
                return default
            try:
                return kind(raw)  # type: ignore[no-any-return]
            except ValueError as exc:
                raise ConfigError(f"{key} must be a number, not {raw!r}") from exc

        s = cls(
            port=e.get("BCD_PORT") or None,
            baud=int(num("BCD_BAUD", 115200)),
            audio_device=e.get("BCD_AUDIO_DEVICE") or None,
            simulate=_bool(e.get("BCD_SIMULATE")),
            hang_time=float(num("BCD_HANG_TIME", 1.5, float)),
            name=e.get("BCD_NAME") or "BCD996XT",
            data_dir=Path(e.get("BCD_DATA") or "data"),
            host=e.get("BCD_HTTP_HOST") or "0.0.0.0",  # noqa: S104
            http_port=int(num("BCD_HTTP_PORT", 8080)),
            password=e.get("BCD_PASSWORD") or None,
            keep_days=int(num("BCD_KEEP_DAYS", 30)),
            log_level=(e.get("BCD_LOG_LEVEL") or "INFO").upper(),
        )
        if not s.simulate and not s.port:
            raise ConfigError("set BCD_PORT to the scanner's serial port, or BCD_SIMULATE=1")
        if s.baud not in (4800, 9600, 19200, 38400, 57600, 115200):
            raise ConfigError(f"BCD_BAUD {s.baud} is not a rate the scanner offers")
        if not 0.2 <= s.hang_time <= 30:
            raise ConfigError("BCD_HANG_TIME must be between 0.2 and 30 seconds")
        return s
