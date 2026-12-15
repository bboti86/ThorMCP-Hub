from __future__ import annotations

import logging

import uvicorn

from thormcp_hub.app import create_hub_app
from thormcp_hub.config import HubConfig


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = HubConfig.from_env()
    asgi_app, _ = create_hub_app(config)
    uvicorn.run(
        asgi_app,
        host=config.host,
        port=config.port,
        log_level="info",
    )


if __name__ == "__main__":
    main()
