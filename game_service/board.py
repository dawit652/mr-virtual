"""This process's own copy of the live rounds, and the players who are watching them.

Everyone plays the same rounds, so a process reads each change from the database once, writes it as text once,
and sends that text to all its players. When a round is settled it looks up the bets of everyone who is watching
in one go, so that thousands of players don't have to ask for their results at the same moment.
"""
import asyncio
import itertools
import random
import time
from datetime import timedelta

from .db import stay_connected
from .show import dumps, phase, show_balance, show_bet, show_change, show_round
from .units import iso

QUIET = 15    # seconds without a message before one is sent anyway, so that nothing on the way closes the stream
BEHIND = 100  # messages. A stream that is this far behind is ended; the player can connect again
SLICE = 200   # players who are told something in one go. In between, this process takes care of bets and the rest


class Watcher:
    """One open stream, and what is still to be sent on it."""

    def __init__(self, player):
        self.player, self.messages, self.ready, self.behind = player, [], asyncio.Event(), False

    def send(self, message):
        self.behind = self.behind or len(self.messages) == BEHIND
        if not self.behind:
            self.messages.append(message)
        self.ready.set()


class Board:
    def __init__(self, url, games):
        self.url, self.games = url, games
        self.rounds = {}      # id -> row, in the order they open
        self.keys = {}        # id -> (state, phase) at the last refresh
        self.cache = {}       # id -> (state, phase), JSON
        self.time = None      # the database's time at the last refresh, and this computer's stopwatch then
        self.watchers = set()
        self.last_sent = 0
        self.reach = timedelta(milliseconds=max(g.period for g in games.values())) + timedelta(seconds=30)

    async def run(self):
        await stay_connected("live board", self.url, self.follow)

    async def follow(self, db):
        while True:
            await self.refresh(db)
            if time.monotonic() - self.last_sent > QUIET:
                await self.send_all([b": still here\n\n"])
            await asyncio.sleep(0.2)

    async def refresh(self, db):
        """Read what has changed, and tell the watchers."""
        self.time = await db.fetchval("SELECT game_now()"), time.monotonic()
        states = {r["id"]: r["state"] for r in await db.fetch(
            "SELECT id, state FROM rounds WHERE game = ANY ($1) AND opens_at > $2 ORDER BY opens_at",
            list(self.games), self.time[0] - self.reach)}
        new = [i for i, state in states.items() if i not in self.rounds or self.rounds[i]["state"] != state]
        rows = {r["id"]: r for r in await db.fetch("SELECT * FROM rounds WHERE id = ANY ($1)", new)} if new else {}
        self.rounds = {i: rows.get(i) or self.rounds[i] for i in states}
        self.cache = {i: self.cache[i] for i in states if i in self.cache}

        before, now = self.keys, self.now()
        keys = {i: (r["state"], phase(r, now)) for i, r in self.rounds.items()}
        changed = [i for i, key in keys.items() if key != before.get(i) and key[1] != "upcoming"]
        finished = [i for i in changed if self.rounds[i]["state"] in ("settled", "refunded")]
        results = await self.results(db, finished) if finished else {}
        self.keys = keys  # not before the results are there: if that fails, all of this is done again
        if changed:
            shown = {i for i in changed if i in before and before[i][1] != "upcoming"}
            await self.send_all([self.message(dumps(show_change(self.rounds[i], now)) if i in shown
                                              else self.show(self.rounds[i])) for i in changed], results)

    async def results(self, db, rounds):
        """What these rounds paid the players who are watching: {watcher: message}"""
        watching = {}
        for w in self.watchers:
            if w.player is not None:
                watching.setdefault(w.player, []).append(w)
        rows = await db.fetch("SELECT * FROM bets WHERE round = ANY ($1) AND player = ANY ($2) AND state <> 'refused' "
                              "ORDER BY player, round, id", rounds, list(watching))
        messages = {}
        for n, ((player, round_id), bets) in enumerate(itertools.groupby(rows, lambda b: (b["player"], b["round"]))):
            if n % SLICE == SLICE - 1:
                await asyncio.sleep(0)
            bets = list(bets)
            newest = max(bets, key=lambda b: b["moves"] or 0)
            text = dumps({"round": round_id, **show_balance(newest), "bets": [show_bet(b) for b in bets]})
            for w in watching[player]:
                messages[w] = messages.get(w, b"") + f"event: bets\ndata: {text}\n\n".encode()
        return messages

    def now(self):
        """The database's time, worked out from the last refresh."""
        when, stopwatch = self.time
        return when + timedelta(seconds=time.monotonic() - stopwatch)

    def is_fresh(self):
        return self.time is not None and time.monotonic() - self.time[1] < 5

    def show(self, r):
        """The round as JSON text, made again only when its state or phase changes."""
        now = self.now()
        key = r["state"], phase(r, now)
        cached = self.cache.get(r["id"])
        if cached is None or cached[0] != key:
            cached = self.cache[r["id"]] = key, dumps(show_round(r, now))
        return cached[1]

    def live(self, game_id):
        """The game's round being played or shown now, then the ones after it."""
        now = self.now()
        return [r for r in self.rounds.values() if r["game"] == game_id and r["settles_at"] > now]

    def message(self, round_text):
        return f'event: round\ndata: {{"server_time":"{iso(self.now())}","round":{round_text}}}\n\n'.encode()

    async def send_all(self, messages, results={}):
        """Send everyone the messages, and those with results also theirs."""
        self.last_sent = time.monotonic()
        text, watchers = b"".join(messages), list(self.watchers)
        for i in range(0, len(watchers), SLICE):
            for w in watchers[i:i + SLICE]:
                w.send(text + results.get(w, b""))
            await asyncio.sleep(0)

    async def watch(self, player=None):
        """Server-sent events: each game's current round, then every round that opens, closes or settles, and what
        the player's own bets paid."""
        watcher = Watcher(player)
        self.watchers.add(watcher)
        try:
            # How many ms a browser waits before connecting again if it gets cut off. It differs, so that players
            # don't all come back in the same instant after the server was restarted.
            yield f"retry: {random.randint(1000, 8000)}\n\n".encode() + b"".join(
                self.message(self.show(r)) for game_id in self.games for r in self.live(game_id)[:1])
            while not watcher.behind:
                await watcher.ready.wait()
                watcher.ready.clear()
                messages, watcher.messages = watcher.messages, []
                yield b"".join(messages)
        finally:
            self.watchers.discard(watcher)
