"""`python -m app.collector`: the poll loop (`app/collector/poll.py`)."""

import asyncio
import logging
import sys

from app.collector.poll import main
from app.common.config import load
from app.common.errors import trace

log = logging.getLogger(__name__)


def run() -> None:
    """Run the loop; a crash logs only its class and frames (no text, N25) and exits 1."""
    try:
        asyncio.run(main(load()))
    except Exception as e:
        log.error("collector crashed: %s", trace(e))
        sys.exit(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    run()
