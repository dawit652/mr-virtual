"""Many players on a running server at once: python -m tests.load_test --players 10000

Each player has their own live stream, as their page would, follows one game and bets on most of its rounds, half
of the time in the last three seconds. With --late they all bet in the last two seconds of a round, which is the
hardest moment. With --rush they bet without a pause, to find the most bets the server can take.

It signs the players in itself, so it needs the server's NAHUBET_SECRET in the environment, and it places bets for
them. Only use it on a server that you can throw away, with tests/fake_nahubet.py in Nahubet's place or a test copy
of Nahubet. --port can be given more than once, to spread the players over several servers that share a database.
"""
import argparse
import asyncio
import collections
import contextlib
import functools
import json
import os
import random
import time
import uuid
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime

from game_service.__main__ import allow_many_connections
from tests.fake_nahubet import make_pass
from tests.helpers import Client

PICKS = {"race": [("win", "1"), ("win", "4"), ("place", "2"), ("forecast", "3-5")],
         "football": [("result", "home"), ("result", "draw"), ("goals", "over"), ("score", "1-1")],
         "keno": [("picks", "7"), ("picks", "3,14,15"), ("picks", "2,9,21,40,77"), ("picks", "1,2,3,4,5,6,7,8,9,10")],
         "wheel": [("colour", "red"), ("colour", "black"), ("number", "17"), ("dozen", "2")]}
GAMES = list(PICKS)
STAKES = ["10.00", "15.00", "20.00"]
CONNECTIONS = 1000  # for the requests of all the players of one process, as a proxy in front of the server would do


@functools.lru_cache(10_000)
def seconds(text):
    return datetime.fromisoformat(text).timestamp()


@functools.lru_cache(1000)
def read(data):
    """An event. Everyone on one server process gets the same bytes, so most of them are only read once."""
    return json.loads(data)


class Totals:
    def __init__(self):
        self.answers, self.moments, self.failures = collections.Counter(), collections.Counter(), collections.Counter()
        self.waits, self.delays, self.paid_delays = [], collections.defaultdict(list), []
        self.joined = self.connected = self.cut = self.owed = self.told = self.bytes = 0


class Player(asyncio.Protocol):
    """One player, who is also the receiving end of their live stream."""
    __slots__ = ("load", "token", "game", "round", "waiting", "rest", "transport")

    def __init__(self, load, token):
        self.load, self.token, self.game = load, token, random.choice(GAMES)
        self.round, self.waiting, self.rest = None, set(), b""

    def connection_made(self, transport):
        self.transport = transport
        self.load.totals.connected += 1
        transport.write(f"GET /v1/stream HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {self.token}\r\n\r\n"
                        .encode())

    def connection_lost(self, error):
        self.load.totals.cut += not self.load.over

    def data_received(self, data):
        self.load.totals.bytes += len(data)
        *events, self.rest = (self.rest + data).split(b"\n\n")
        for event in events:
            at = event.find(b"\ndata: ")
            if at > 0 and event.endswith(b"event: round", 0, at):
                self.see_round(read(event[at + 7:]))
            elif at > 0:
                self.see_results(json.loads(event[at + 7:]))

    def see_round(self, event):
        r, load = event["round"], self.load
        if r["game"] != self.game:
            return
        if r["phase"] == "open" and self.round != r["id"]:
            self.round = r["id"]
            load.closes[r["id"]], load.settles[r["id"]] = seconds(r["closes_at"]), seconds(r["settles_at"])
            if load.playing:
                self.plan_a_bet()
        elif r["phase"] == "closed" and "outcome" in r and self.round == r["id"]:
            load.totals.delays[r["id"]].append(time.time() - load.closes[r["id"]])
        elif r["phase"] == "settled" and r["id"] in self.waiting:
            load.totals.owed += 1

    def plan_a_bet(self):
        """On 7 of 10 rounds: half of the time at any moment, half of the time in the last three seconds."""
        round_id, load = self.round, self.load
        left = load.closes[round_id] - time.time()
        if load.how != "rush" and left > 3 and random.random() < 0.7:
            delay = random.uniform(0, left - 1)
            if load.how == "late" or random.random() < 0.5:
                delay = left - random.uniform(0.2, 2 if load.how == "late" else 3)
            load.loop.call_later(max(0, delay), lambda: load.start(load.bet(self, round_id)))

    def see_results(self, event):
        if event["round"] in self.waiting:  # and not a bet from before this test, that could only be paid now
            self.waiting.discard(event["round"])
            self.load.totals.told += 1
            self.load.totals.paid_delays.append(time.time() - self.load.settles[event["round"]])


class Load:
    """The players of one process: `players` are their ids."""

    def __init__(self, port, players, how):
        self.port, self.players, self.how, self.totals = port, players, how, Totals()
        self.loop, self.playing, self.over, self.tasks = asyncio.get_running_loop(), False, False, set()
        self.closes, self.settles, self.free = {}, {}, asyncio.Queue()
        for _ in range(CONNECTIONS):
            self.free.put_nowait(Client(port))

    def start(self, work):
        task = self.loop.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    @contextlib.asynccontextmanager
    async def client(self, token=None):
        client = await self.free.get()
        client.token = token
        try:
            yield client
        except (OSError, asyncio.IncompleteReadError):
            client.close()
            raise
        finally:
            self.free.put_nowait(client)

    async def join(self, player_id, players):
        token = make_pass(player_id, os.environ["NAHUBET_SECRET"].encode(), exp=int(time.time()) + 3600)
        for pause in (0.5, 1, 2, 4, None):
            try:
                _, player = await self.loop.create_connection(lambda: Player(self, token), "127.0.0.1", self.port)
                return players.append(player)
            except OSError as e:
                if pause is None:
                    raise
                self.totals.failures[f"had to connect again: {type(e).__name__}"] += 1
                await asyncio.sleep(pause)

    async def bet(self, player, round_id):
        market, selection = random.choice(PICKS[player.game])
        start = time.perf_counter()
        try:
            async with self.client(player.token) as client:
                status, answer = await client.bet(round_id, market, selection, random.choice(STAKES))
        except (OSError, asyncio.IncompleteReadError):
            self.totals.answers["connection lost"] += 1
            return False
        self.totals.waits.append(time.perf_counter() - start)
        self.totals.moments[int(time.time())] += 1
        self.totals.answers["taken" if status == 201 else answer.get("error", status)] += 1
        if status == 201:
            player.waiting.add(round_id)
        return status == 201 or answer.get("error") not in ("insufficient_funds", "too_many")

    async def bet_nonstop(self, player):
        await asyncio.sleep(random.random())
        while not self.over:
            open_now = player.round and time.time() < self.closes[player.round]
            if not open_now or not await self.bet(player, player.round):
                await asyncio.sleep(0.2)

    async def run(self, start, stop):
        players, joining = [], asyncio.Semaphore(100)

        async def join(player_id):
            async with joining:
                await self.join(player_id, players)
        for e in await asyncio.gather(*map(join, self.players), return_exceptions=True):
            if e:
                self.totals.failures[repr(e)[:100]] += 1
        self.totals.joined, ready = len(players), time.time()
        await asyncio.sleep(max(0, start - time.time()))
        self.playing = True
        for player in players:
            if self.how == "rush":
                self.start(self.bet_nonstop(player))
            elif player.round:
                player.plan_a_bet()
        await asyncio.sleep(max(0, stop - time.time()))
        self.over = True
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        for player in players:
            player.transport.abort()
        return self.totals, ready


def share(port, players, how, start, stop):
    """What one process does. uvloop makes room for more players, where there is one."""
    allow_many_connections()

    async def main():
        return await Load(port, players, how).run(start, stop)
    try:
        import uvloop
    except ImportError:
        return asyncio.run(main())
    return uvloop.run(main())


def spread(values):
    values = sorted(values)
    if not values:
        return "nothing to measure"
    return ", ".join(f"{name} {values[min(len(values) - 1, int(len(values) * p))] * 1000:.0f} ms"
                     for name, p in (("half within", .5), ("95% within", .95), ("99% within", .99), ("slowest", 1)))


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--players", type=int, default=1000)
    p.add_argument("--seconds", type=float, default=60, help="how long to play")
    p.add_argument("--join", type=float, default=0, help="seconds for joining first (default: 5, and 1 more per 500)")
    p.add_argument("--port", type=int, action="append")
    p.add_argument("--processes", type=int, default=0, help="for the players (default: one per 5000)")
    p.add_argument("--late", dest="how", action="store_const", const="late", help="bet in the last two seconds")
    p.add_argument("--rush", dest="how", action="store_const", const="rush", help="bet without a pause")
    p.add_argument("--ids", help="a file with the ids of --players players that Nahubet knows, one on each line")
    args = p.parse_args()
    ports, n = args.port or [8770], args.processes or max(1, args.players // 5000)
    if args.ids:
        with open(args.ids) as f:
            players = f.read().split()[:args.players]
    else:
        players = [str(uuid.uuid4()) for _ in range(args.players)]
    began = time.time()
    start = began + (args.join or 5 + args.players / 500)
    stop = start + args.seconds
    with ProcessPoolExecutor(n) as pool:
        parts = [pool.submit(share, ports[i % len(ports)], players[i::n], args.how, start, stop) for i in range(n)]
        parts, ready = zip(*(part.result() for part in parts))

    def total(name):
        values = [getattr(t, name) for t in parts]
        return sum(values[1:], values[0])
    answers, moments, delays = total("answers"), total("moments"), collections.defaultdict(list)
    for part in parts:
        for round_id, values in part.delays.items():
            delays[round_id] += values
    print(f"{total('joined')} of {args.players} players joined and connected within {max(ready) - began:.0f} s, "
          f"then played for {args.seconds:.0f} s. Streams cut: {total('cut')}")
    if total("failures"):
        print(f"Trouble: {dict(total('failures'))}")
    print(f"Bets: {dict(answers)}. Busiest second: {max(moments.values(), default=0)}")
    print(f"A bet was answered: {spread(total('waits'))}")
    print(f"The result was there after the close: {spread(sum(delays.values(), []))}")
    for round_id, values in sorted(delays.items(), key=lambda x: x[0].split("-")[1]):
        print(f"  {round_id}: {min(values) * 1000:.0f} to {max(values) * 1000:.0f} ms, {len(values)} players")
    print(f"What the bets paid was there after the round's end: {spread(total('paid_delays'))}")
    print(f"  {total('told')} times a player was told, of {total('owed')} rounds that were settled with bets of theirs")
    each = total("bytes") / max(1, total("connected"))
    print(f"Sent to the players: {total('bytes') / 1e6:.0f} MB, or {each / 1000:.1f} KB each")


if __name__ == "__main__":
    main()
