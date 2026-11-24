"""`python -m app.mcp`: apply pending migrations, then serve HTTP on port 8000."""

import asyncio
import logging

import uvicorn

from app.common.migrate import migrate
from app.mcp.server import build_app

PORT = 8000

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    asyncio.run(migrate())
    uvicorn.run(
        build_app(),
        host="0.0.0.0",
        port=PORT,
        proxy_headers=True,
        forwarded_allow_ips="*",
        access_log=False,
    )
