"""What the tests share: a database, a stand-in for Nahubet, a clock that only moves when told to, and a small HTTP
client."""
import asyncio
import atexit
import functools
import glob
import json
import os
import secrets
import shutil
import socket
import subprocess
import tempfile
import unittest

import asyncpg

from game_service import db
from game_service.audit import audit
from game_service.bets import Desk, check, refusal
from game_service.board import Board
from game_service.cashier import Cashier
from game_service.clock import Clock
from game_service.nahubet import Nahubet
from game_service.settings import Settings
from tests.fake_nahubet import SECRET, FakeNahubet, make_pass

KEY = bytes(range(32))
databases = []  # that a test has created


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@functools.cache
def server_url():
    """postgresql://.../ of a server where databases can be created."""
    if url := os.environ.get("TEST_DATABASE_URL"):
        return url.rstrip("/") + "/"
    found = shutil.which("initdb") or max(glob.glob("C:/Program Files/PostgreSQL/*/bin/initdb.exe")
                                          + glob.glob("/usr/lib/postgresql/*/bin/initdb"), default=None)
    if not found:
        raise unittest.SkipTest("No PostgreSQL found. Install it, or set TEST_DATABASE_URL.")
    folder, port, programs = tempfile.mkdtemp(prefix="game-service-"), free_port(), os.path.dirname(found)
    data, quiet = os.path.join(folder, "data"), {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    subprocess.run([found, "-D", data, "-U", "postgres", "-A", "trust", "-E", "UTF8", "--locale=C", "--no-sync"],
                   check=True, **quiet)
    pg_ctl = [os.path.join(programs, "pg_ctl"), "-D", data, "-w"]
    subprocess.run([*pg_ctl, "-l", os.path.join(folder, "log"), "-o",
                    f"-p {port} -c listen_addresses=127.0.0.1 -c max_connections=200 -c fsync=off", "start"],
                   check=True, **quiet)
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    atexit.register(subprocess.run, [*pg_ctl, "-m", "immediate", "stop"], **quiet)
    return f"postgresql://postgres@127.0.0.1:{port}/"


async def new_database():
    name = "test_" + secrets.token_hex(6)
    connection = await asyncpg.connect(server_url() + "postgres")
    await connection.execute(f"CREATE DATABASE {name}")
    databases.append(name)
    await connection.close()
    return server_url() + name


async def drop_databases():
    if databases:
        connection = await asyncpg.connect(server_url() + "postgres")
        while databases:
            await connection.execute(f"DROP DATABASE {databases.pop()} WITH (FORCE)")
        await connection.close()


class DatabaseTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)  # on by default here, and several times slower
        self.addAsyncCleanup(drop_databases)


class World:
    """The service without its web server, in a database of its own whose clock starts at noon and stands still, and a
    stand-in for Nahubet."""

    def __init__(self, *games, bankroll=1_000_000_000_00, patience=10):
        self.all_games, self.bankroll, self.patience = games, bankroll, patience
        self.games = {g.id: g for g in games}

    async def __aenter__(self):
        self.url, self.nahubet = await new_database(), await FakeNahubet().start()
        self.settings = Settings(self.url, KEY, self.nahubet.url, SECRET, self.bankroll)
        self.pool = await asyncpg.create_pool(self.url, min_size=1, max_size=20, server_settings=db.SETTINGS)
        self.db = await self.pool.acquire()
        await db.install(self.db)
        await self.db.execute("""
            CREATE TABLE test_time (now timestamptz NOT NULL);
            INSERT INTO test_time VALUES ('2026-06-01 12:00:00+00');
            CREATE OR REPLACE FUNCTION game_now() RETURNS timestamptz LANGUAGE sql VOLATILE
            AS 'SELECT now FROM test_time';""")
        await self.db.execute("SELECT set_bankroll($1)", self.bankroll)
        self.client = Nahubet(self.nahubet.url, SECRET, self.patience)
        self.desk = Desk(self.pool.acquire, self.client, self.settings, lambda: self.time)
        self.clock, self.board = Clock(self.url, KEY, self.games), Board(self.url, self.games)
        self.cashier = Cashier(self.url, self.games, self.client)
        await self.wait(0)
        return self

    async def __aexit__(self, *error):
        self.nahubet.stop()
        await self.client.close()
        await self.pool.release(self.db)
        await self.pool.close()
        assert not self.nahubet.wrong, self.nahubet.wrong

    async def set_time(self, seconds):
        """Move the clock without doing anything that is due."""
        self.time = await self.db.fetchval("UPDATE test_time SET now = now + $1 * interval '1 second' RETURNING now",
                                           seconds)

    async def work(self):
        """Do everything that is due now. Returns the rounds that are stuck."""
        self.clock.stuck, self.cashier.stuck, self.cashier.asked = {}, {}, 0
        for duty in (self.clock, self.cashier):
            while await duty.tick(self.db):
                pass
        await self.board.refresh(self.db)
        return self.clock.stuck.keys() | self.cashier.stuck.keys()

    async def wait(self, seconds):
        await self.set_time(seconds)
        stuck = await self.work()
        assert not stuck, f"stuck: {stuck}"

    def player(self, credit=1000_00):
        return self.nahubet.add_player(credit)

    async def bet(self, player, market, selection, stake="10.00", key=None, round_id=None):
        """Returns (bet, what Nahubet said, whether it is new). On the first game's current round unless round_id is
        given."""
        r = await self.round(round_id or self.current()["id"])
        if r is None:
            raise refusal("unknown_round")
        bet = check(self.settings, self.games[r["game"]], json.loads(r["odds"]), market, selection, stake)
        return await self.desk.place(player, key or secrets.token_hex(8), r["id"], bet)

    def current(self, game=None):
        return self.board.live(game or self.all_games[0].id)[0]

    async def round(self, round_id):
        async with self.pool.acquire() as connection:
            return await connection.fetchrow("SELECT * FROM rounds WHERE id = $1", round_id)

    async def states(self):
        """How many bets there are in each state."""
        return {b["state"]: b["n"] for b in await self.db.fetch("SELECT state, count(*) AS n FROM bets GROUP BY state")}

    async def audit(self, key=KEY):
        """What the audit finds wrong, looking at the data as this world's own connection sees it."""
        async with self.db.transaction():
            return (await audit(self.db, key, self.all_games, self.client))[1]


class Client:
    """One keep-alive HTTP/1.1 connection. Just enough for these tests, and light enough to open thousands."""

    def __init__(self, port, token=None):
        self.port, self.token, self.reader, self.writer = port, token, None, None

    async def open(self):
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)

    def close(self):
        if self.writer:
            self.writer.close()
        self.reader = self.writer = None

    async def send(self, method, path, body=None, **headers):
        if self.writer is None:
            await self.open()
        data = b"" if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        lines = [f"{method} {path} HTTP/1.1", "Host: localhost", f"Content-Length: {len(data)}",
                 "Content-Type: application/json"]
        if self.token:
            lines.append(f"Authorization: Bearer {self.token}")
        lines += [f"{k.replace('_', '-')}: {v}" for k, v in headers.items()]
        self.writer.write("\r\n".join([*lines, "", ""]).encode() + data)
        await self.writer.drain()

    async def head(self):
        """Reads the status line and headers of an answer."""
        lines = (await self.reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
        return int(lines[0].split()[1]), {k.lower(): v for k, v in (line.split(": ", 1) for line in lines[1:] if line)}

    async def ask(self, method, path, body=None, **headers):
        """Returns (status, decoded JSON)."""
        await self.send(method, path, body, **headers)
        status, answer = await self.head()
        data = json.loads(await self.reader.readexactly(int(answer["content-length"])))
        if answer.get("connection") == "close":
            self.close()
        return status, data

    def sign_in(self, player):
        """Get a pass for this player, as their page does from Nahubet."""
        self.token = make_pass(player)

    async def bet(self, round_id, market, selection, stake="10.00", key=None):
        return await self.ask("POST", "/v1/bets", {"round": round_id, "market": market, "selection": selection,
                                                   "stake": stake}, Idempotency_Key=key or secrets.token_hex(8))

    async def events(self):
        """What /v1/stream sends, as it comes: ("round", {...}) or ("bets", {...})."""
        await self.send("GET", "/v1/stream")
        status, _ = await self.head()
        assert status == 200, status
        kind = None
        while line := await self.reader.readline():
            if line.startswith(b"event: "):
                kind = line[7:].strip().decode()
            elif line.startswith(b"data: "):
                yield kind, json.loads(line[6:])
