"""Client for the display helper (Unix socket, fixed operations). The backend never touches hardware itself."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

TIMEOUT_S = 2.0


class DisplayUnavailable(Exception):
    """The helper is not installed, not running, or gave an unusable answer."""


class DisplayRefused(Exception):
    """The helper answered but refused the operation. The message is the helper's own fixed text."""


class DisplayClient:
    def __init__(self, path: Path):
        self.path = Path(path)

    async def call(self, op: str, **args: int) -> dict:
        req = json.dumps({"op": op, **args}, separators=(",", ":")).encode() + b"\n"
        writer = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(self.path)), TIMEOUT_S)
            writer.write(req)
            await asyncio.wait_for(writer.drain(), TIMEOUT_S)
            line = await asyncio.wait_for(reader.readline(), TIMEOUT_S)
            resp = json.loads(line)
        except (OSError, asyncio.TimeoutError, ValueError):
            raise DisplayUnavailable("display helper is not reachable") from None
        finally:
            if writer is not None:
                writer.close()
        if not isinstance(resp, dict):
            raise DisplayUnavailable("display helper gave an unusable answer")
        if not resp.get("ok"):
            raise DisplayRefused(str(resp.get("error", "refused"))[:120])
        return resp


# Headers a reverse proxy (tailscale serve, nginx) adds. A request that carries any of them did not come
# from the kiosk itself, even though the TCP peer is loopback.
_PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded")


def is_local_request(client_host: str | None, headers) -> bool:
    if client_host not in ("127.0.0.1", "::1"):
        return False
    return not any(h in headers for h in _PROXY_HEADERS) and not any(k.lower().startswith("tailscale-") for k in headers.keys())
