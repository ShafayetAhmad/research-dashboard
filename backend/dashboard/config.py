"""Configuration loading. Config is TOML, secrets are never read here."""
from __future__ import annotations

import hashlib
import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEMPERATURE_UNITS = ("celsius", "fahrenheit")
WIND_UNITS = {"kmh": "km/h", "mph": "mph", "ms": "m/s", "kn": "kn"}   # Open-Meteo name -> label


@dataclass(frozen=True)
class Config:
    host: str = "127.0.0.1"
    port: int = 8750
    allowed_hosts: tuple[str, ...] = ("127.0.0.1:8750", "localhost:8750")
    timezone: str = "UTC"
    language: str = "en-GB"          # BCP 47 tag for dates and numbers in the UI
    hour12: bool = False
    temperature_unit: str = "celsius"   # celsius | fahrenheit
    wind_unit: str = "kmh"              # kmh | mph | ms | kn
    state_dir: Path = PROJECT_ROOT / "var"
    frontend_dir: Path = PROJECT_ROOT / "frontend"
    enabled_modules: tuple[str, ...] = ("host",)
    display_socket: Path = Path("/run/dashboard/display.sock")
    sources: dict = field(default_factory=dict)
    topics: dict = field(default_factory=dict)
    raw: dict = field(default_factory=dict)


def load_config(path: str | os.PathLike | None = None) -> Config:
    path = Path(path or os.environ.get("DASHBOARD_CONFIG") or PROJECT_ROOT / "config" / "dashboard.toml")
    data: dict = {}
    if path.is_file():
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    def side(name: str) -> dict:
        f = path.parent / name
        if f.is_file():
            with f.open("rb") as fh:
                return tomllib.load(fh)
        return {}

    server = data.get("server", {})
    host = str(server.get("host", "127.0.0.1"))
    port = int(server.get("port", 8750))
    # Safety: refuse to bind anything but loopback. Remote viewing goes through a reverse proxy such as `tailscale serve`.
    if host not in ("127.0.0.1", "::1", "localhost"):
        raise ValueError(f"server.host must be loopback, got {host!r}")
    allowed = tuple(server.get("allowed_hosts", [f"127.0.0.1:{port}", f"localhost:{port}"]))
    loc = data.get("locale", {})
    temp_unit = str(loc.get("temperature_unit", "celsius"))
    wind_unit = str(loc.get("wind_unit", "kmh"))
    if temp_unit not in TEMPERATURE_UNITS:
        raise ValueError(f"locale.temperature_unit must be one of {TEMPERATURE_UNITS}, got {temp_unit!r}")
    if wind_unit not in WIND_UNITS:
        raise ValueError(f"locale.wind_unit must be one of {tuple(WIND_UNITS)}, got {wind_unit!r}")
    return Config(
        host=host,
        port=port,
        allowed_hosts=allowed,
        timezone=str(loc.get("timezone", "UTC")),
        language=str(loc.get("language", "en-GB")),
        hour12=bool(loc.get("hour12", False)),
        temperature_unit=temp_unit,
        wind_unit=wind_unit,
        state_dir=Path(os.environ.get("DASHBOARD_STATE_DIR") or data.get("paths", {}).get("state_dir", PROJECT_ROOT / "var")),
        frontend_dir=Path(os.environ.get("DASHBOARD_FRONTEND_DIR") or data.get("paths", {}).get("frontend_dir", PROJECT_ROOT / "frontend")),
        enabled_modules=tuple(data.get("modules", {}).get("enabled", ["host"])),
        display_socket=Path(data.get("display", {}).get("socket", "/run/dashboard/display.sock")),
        sources=side("sources.toml"),
        topics=side("topics.toml"),
        raw=data,
    )


def section_hash(cfg: "Config", section: str, with_topics: bool = False) -> str:
    """Short hash of the config that shapes a collector's output (used to refetch when it changes)."""
    blob = {"s": cfg.sources.get(section), "tz": cfg.timezone, "units": [cfg.temperature_unit, cfg.wind_unit]}
    if with_topics:
        blob["t"] = cfg.topics
    return hashlib.sha1(json.dumps(blob, sort_keys=True, default=str).encode()).hexdigest()[:12]
