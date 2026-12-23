"""The clock: publishes the rounds, and draws each one when its betting is over."""
import asyncio
import json
import random
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from . import fair
from .db import CLOCK_LOCK, ROUND_LOCKS, log
from .duty import Duty

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MS = timedelta(milliseconds=1)
AHEAD = 2                        # rounds of each game that are published before they open
RESERVE_SHARE = Decimal("0.05")  # of the house's balance, set aside for each round
PAUSE = timedelta(seconds=1)     # between the end of betting and the draw, for bets that a busy server still has
GRACE = timedelta(seconds=3)     # the longest a draw waits for Nahubet's answers about the last stakes


class Clock(Duty):
    name, lock = "clock", CLOCK_LOCK

    def __init__(self, url, key, games, offered=None):
        """Only the games whose ids are in offered get new rounds (None: all of them). The rounds that the others
        already have are still drawn."""
        super().__init__(url)
        self.key, self.games = key, games
        self.offered = [g for g in games.values() if offered is None or g.id in offered]
        self.published = set()  # ids of rounds known to be in the database
        self.rand = random.SystemRandom()

    async def tick(self, db):
        for r in await db.fetch("SELECT * FROM rounds WHERE state = 'undrawn' AND closes_at <= game_now() - "
                                "$1::interval ORDER BY closes_at", PAUSE):
            await self.attempt(db, r, self.draw)
        await self.publish(db)
        return False

    async def draw(self, db, r):
        seed = fair.make_seed(self.key, r["id"], r["nonce"])
        async with db.transaction():
            # Waits for the bets that are being recorded right now. Any after them find the round drawn.
            await db.execute("SELECT pg_advisory_xact_lock($1, hashtext($2))", ROUND_LOCKS, r["id"])
            # The result must not be known while a bet can still turn out to count or not. So the last stakes get a
            # moment to be confirmed, and the bets of those that aren't are out before the draw.
            if await db.fetchval("SELECT game_now() < $2 AND EXISTS (SELECT 1 FROM bets WHERE round = $1 "
                                 "AND state = 'pending')", r["id"], r["closes_at"] + GRACE):
                return
            await db.execute("SELECT cancel_pending($1)", r["id"])
            if fair.sha256(fair.document(r, seed)) == r["commitment"]:
                outcome = self.games[r["game"]].draw(json.loads(r["setup"]), fair.Draw(seed, r["id"]))
                await db.execute("UPDATE rounds SET state = 'drawn', seed = $2, outcome = $3 WHERE id = $1",
                                 r["id"], seed, json.dumps(outcome))
            else:
                await db.execute("UPDATE rounds SET state = 'void' WHERE id = $1", r["id"])
                log.error("%s can't be drawn as promised, so its bets are refunded. Was GAME_KEY changed?", r["id"])

    async def publish(self, db):
        """Make sure each offered game's current round and the next AHEAD ones are in the database.

        A game's rounds follow each other from the start of 1970, so the timetable never depends on when
        the servers were started.
        """
        now = (await db.fetchval("SELECT game_now()") - EPOCH) // MS
        wanted = {}
        for game in self.offered:
            current = now // game.period * game.period
            for opens in range(current, current + (AHEAD + 1) * game.period, game.period):
                round_id = f"{game.id}-{opens // 1000}"
                if opens + game.betting > now and round_id not in self.published:
                    wanted[round_id] = game, EPOCH + opens * MS
        if not wanted:
            return
        there = {r["id"] for r in await db.fetch("SELECT id FROM rounds WHERE id = ANY ($1)", list(wanted))}
        for round_id, (game, opens_at) in wanted.items():
            if round_id not in there:
                await self.publish_round(db, round_id, game, opens_at)
        self.published |= wanted.keys()
        if len(self.published) > 10_000:
            self.published = set(wanted)

    async def publish_round(self, db, round_id, game, opens_at):
        setup = game.setup(self.rand)
        odds = await asyncio.to_thread(game.odds, setup)  # takes a moment for a race; players are served meanwhile
        r = {"id": round_id, "opens_at": opens_at, "closes_at": opens_at + game.betting * MS,
             "settles_at": opens_at + game.period * MS, "setup": json.dumps(setup), "odds": json.dumps(odds)}
        nonce = secrets.token_hex(16)
        commitment = fair.sha256(fair.document(r, fair.make_seed(self.key, round_id, nonce)))
        await db.execute("SELECT publish_round($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)",
                         round_id, game.id, r["opens_at"], r["closes_at"], r["settles_at"], r["setup"], r["odds"],
                         nonce, commitment, RESERVE_SHARE, game.shares)
