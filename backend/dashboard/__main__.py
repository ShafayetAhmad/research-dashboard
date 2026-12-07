"""Run: PYTHONPATH=backend python3 -m dashboard"""
import logging

import uvicorn

from .app import create_app
from .config import load_config


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    for noisy in ("httpx", "httpcore"):      # they log full request URLs; keep logs small and free of query strings
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cfg = load_config()
    # One worker, loopback only, no per-request access log (log volume + privacy).
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, access_log=False, log_level="warning", workers=1)


if __name__ == "__main__":
    main()
