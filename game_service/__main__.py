"""Run the game service, or recheck what it has recorded.

  python -m game_service          start the server
  python -m game_service audit    recheck every round, every bet and every movement of money

The settings come from the environment. example.env lists them; the database is a PostgreSQL 14 or newer one.
"""
import argparse
import asyncio
import contextlib
import os
import sys

import asyncpg
import uvicorn

from .audit import audit
from .db import SETTINGS
from .games import all_games
from .nahubet import Nahubet
from .settings import BadSetting, Settings

WINDOWS = sys.platform == "win32"


def allow_many_connections():
    """Every player takes a connection, and Linux often starts a program with a limit of 1024."""
    with contextlib.suppress(ImportError):  # there is no such limit on Windows
        import resource
        most = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
        resource.setrlimit(resource.RLIMIT_NOFILE, (most, most))


async def run_audit(settings):
    db = await asyncpg.connect(settings.database_url, server_settings=SETTINGS | {"statement_timeout": "0"})
    async with db.transaction(isolation="repeatable_read", readonly=True):
        return await audit(db, settings.game_key, all_games(), Nahubet(settings.nahubet_url, settings.nahubet_secret))


def main():
    p = argparse.ArgumentParser(prog="python -m game_service", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", choices=["serve", "audit"], default="serve")
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (default: only this computer)")
    p.add_argument("--port", type=int, default=8770)
    usual = 1 if WINDOWS else min(os.cpu_count() or 1, 8)
    p.add_argument("--workers", type=int, default=int(os.environ.get("WORKERS") or usual),
                   help="server processes (default: WORKERS, or one per processor up to 8; on Windows always 1)")
    args = p.parse_args()
    if WINDOWS and args.workers > 1:
        # There, processes that share a port have to use select(), which fails above 512 connections.
        sys.exit("On Windows the server runs as one process. To use more, run it on Linux or with Docker.")

    try:
        settings = Settings.from_env()
    except BadSetting as e:
        sys.exit(str(e))

    if args.command == "audit":
        summary, problems = asyncio.run(run_audit(settings))
        print(summary)
        if problems:
            sys.exit("\n".join([f"{len(problems)} PROBLEMS:", *problems[:100]]))
        print("Everything adds up.")
        return

    allow_many_connections()
    os.environ.setdefault("DB_POOL", str(max(2, 40 // args.workers)))  # connections for each process
    uvicorn.run("game_service.api:create_app", factory=True, host=args.host, port=args.port, workers=args.workers,
                access_log=False, server_header=False, backlog=4096, timeout_keep_alive=75,
                timeout_graceful_shutdown=5)


if __name__ == "__main__":
    main()
