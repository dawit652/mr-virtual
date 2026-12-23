"""Connections to PostgreSQL, and setting up what schema.sql describes."""
import asyncio
import logging
from pathlib import Path

import asyncpg

from .fair import sha256

log = logging.getLogger("uvicorn.game_service")  # under uvicorn's logger, so it is shown with the server's own lines
SCHEMA = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
SETTINGS = {"search_path": "mr_virtual", "application_name": "mr-virtual", "timezone": "UTC",
            "statement_timeout": "15s",
            "tcp_keepalives_idle": "60"}  # so that nothing on the way drops a quiet connection
PATIENCE = 20  # seconds to wait for an answer from the database before giving the connection up

# PostgreSQL advisory locks, as (group, number)
SETUP_LOCK = (28018, 1)
CLOCK_LOCK = (28018, 2)    # held by the one process that runs the clock
CASHIER_LOCK = (28018, 3)  # and by the one that runs the cashier
ROUND_LOCKS = 28019        # a group; the number is hashtext(round id). See place_bets in schema.sql, which also
                           # uses group 28020 for the players


async def install(db):
    """Create the tables and functions, unless this version of them is already there."""
    version = sha256(SCHEMA)
    async with db.transaction():
        await db.execute("SELECT pg_advisory_xact_lock($1, $2)", *SETUP_LOCK)
        if await db.fetchval("SELECT to_regclass('mr_virtual.installed')"):
            if await db.fetchval("SELECT version FROM installed") == version:
                return
        await db.execute(SCHEMA)
        await db.execute("DELETE FROM installed")
        await db.execute("INSERT INTO installed (version) VALUES ($1)", version)


async def stay_connected(name, url, work, **settings):
    """Run work(connection) for as long as the server runs, with a new connection whenever it fails."""
    while True:
        db = None
        try:
            db = await asyncpg.connect(url, command_timeout=PATIENCE, server_settings=SETTINGS | settings)
            await work(db)
        except Exception as e:
            log.warning("The %s stopped and will start again: %s: %s", name, type(e).__name__, e)
        finally:
            if db:
                db.terminate()
        await asyncio.sleep(1)
