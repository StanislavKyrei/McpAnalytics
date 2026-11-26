"""`python -m app.collector`: the poll loop (`app/collector/poll.py`)."""

import asyncio
import logging

from app.collector.poll import main
from app.common.config import load

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    asyncio.run(main(load()))
