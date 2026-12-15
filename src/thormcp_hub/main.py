from __future__ import annotations

import logging

import uvicorn

from thormcp_hub.app import create_hub_app
from thormcp_hub.config import HubConfig


class HealthAccessLogFilter(logging.Filter):
    """Filter out repetitive 200 GET /health access logs while keeping errors and all other routes."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if "GET /health" in message and " 200" in message:
            return False
        return True


def configure_logging(log_level: str = "INFO") -> None:
    level = getattr(logging, log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    if level > logging.DEBUG:
        logging.getLogger("httpx").setLevel(logging.WARNING)
        logging.getLogger("httpcore").setLevel(logging.WARNING)
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, HealthAccessLogFilter) for f in access_logger.filters):
        access_logger.addFilter(HealthAccessLogFilter())


def main() -> None:
    config = HubConfig.from_env()
    configure_logging(config.log_level)
    asgi_app, _ = create_hub_app(config)
    uvicorn.run(
        asgi_app,
        host=config.host,
        port=config.port,
        log_level=config.log_level.lower(),
        proxy_headers=True,
        forwarded_allow_ips="*",
    )


if __name__ == "__main__":
    main()
