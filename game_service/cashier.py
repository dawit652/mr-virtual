"""The cashier: once a round's result has been shown it settles the bets, has Nahubet pay the players, and only then
calls the round settled. It also asks again about stakes that Nahubet hasn't confirmed, so a lost answer or a crash
doesn't cost a player their bet.
"""
import asyncio
import json
import time
import uuid
from datetime import timedelta

from .bets import write_down
from .db import CASHIER_LOCK, log
from .duty import RETRY, Duty
from .nahubet import NoAnswer
from .units import payout

BATCH = 500                      # bets settled in one transaction and paid with one request
UNANSWERED = timedelta(seconds=6)  # a stake that has waited this long isn't being asked for any more
FIRST = uuid.UUID(int=0)


class Cashier(Duty):
    name, lock, gone = "cashier", CASHIER_LOCK, "30s"  # it waits for Nahubet's answers

    def __init__(self, url, games, nahubet):
        super().__init__(url)
        self.games, self.nahubet = games, nahubet
        self.done = {}  # round id -> (player, id) of the last bet that was dealt with
        self.cuts = {}  # round id -> what cut() says
        self.asked = 0

    async def tick(self, db):
        """One batch of each round that is due, so a round with many bets doesn't make the other games late."""
        if time.monotonic() - self.asked > 1:
            self.asked = time.monotonic()
            await self.ask_again(db)
        more = False
        for r in await db.fetch("SELECT id, game, state, outcome, reserve, shares FROM rounds WHERE state = 'void' "
                                "OR (state = 'drawn' AND settles_at <= game_now()) ORDER BY closes_at"):
            more |= bool(await self.attempt(db, r, self.settle))
        return more

    async def ask_again(self, db):
        bets = await db.fetch("SELECT b.* FROM rounds r JOIN bets b ON b.round = r.id WHERE r.state = 'undrawn' "
                              "AND r.opens_at <= game_now() AND b.state = 'pending' "
                              "AND b.placed_at < game_now() - $1::interval LIMIT $2", UNANSWERED, BATCH)
        if bets:
            try:
                await write_down(db, await self.nahubet.take_stakes(bets))
            except NoAnswer as e:
                log.warning("%s stakes are still not confirmed. %s", len(bets), e)

    async def settle(self, db, r):
        """Settle and pay the round's next batch of bets, or finish the round. Returns whether to come straight back."""
        if r["id"] not in self.cuts:
            self.cuts[r["id"]] = await self.cut(db, r)
        cut = self.cuts[r["id"]]
        bets = await db.fetch("SELECT * FROM bets WHERE round = $1 AND (player, id) > ($2, $3) AND paid IS NULL "
                              "AND state <> 'refused' ORDER BY player, id LIMIT $4",
                              r["id"], *self.done.get(r["id"], (FIRST, FIRST)), BATCH)
        if not bets:
            await db.execute("SELECT finish_round($1, $2)", r["id"], cut and json.dumps(cut))
            self.done.pop(r["id"], None)
            self.cuts.pop(r["id"])
            return False
        ended = {b["id"]: self.result(r, b, cut) if b["state"] == "open" else (b["state"], b["payout"]) for b in bets}
        now = [b["id"] for b in bets if b["state"] == "open"]
        if now:  # written down before anything is paid
            await db.execute("SELECT settle_bets($1, $2, $3)", now, *zip(*(ended[i] for i in now)))

        answers = await self.nahubet.pay([dict(b, state=ended[b["id"]][0], payout=ended[b["id"]][1]) for b in bets])
        await db.execute(
            "UPDATE bets b SET paid = a.paid, balance = a.balance, moves = a.moves FROM json_to_recordset($1) "
            "a (id uuid, paid bigint, balance bigint, moves bigint) WHERE b.id = a.id AND b.paid IS NULL",
            json.dumps([a for a in answers.values() if "error" not in a]))
        for b in bets:
            if "paid" not in answers.get(str(b["id"]), {}):
                log.error("Nahubet doesn't accept that bet %s of player %s is %s and returns %s santim: %s",
                          b["id"], b["player"], *ended[b["id"]], answers.get(str(b["id"])))
        self.done[r["id"]] = bets[-1]["player"], bets[-1]["id"]
        return True

    async def cut(self, db, r):
        """If the round's wins come to more than the prize money they share: {"from": all wins, "to": prize money}.
        Bets that are settled already count too, so after a restart it is still the same."""
        if not r["shares"] or r["state"] == "void":
            return None
        bets = await db.fetch("SELECT market, selection, stake, terms FROM bets WHERE round = $1 "
                              "AND state IN ('open', 'won', 'lost')", r["id"])
        wins = await asyncio.to_thread(lambda: sum(self.result(r, b)[1] for b in bets))
        there = r["reserve"] + sum(b["stake"] for b in bets)
        return {"from": wins, "to": there} if wins > there else None

    def result(self, r, bet, cut=None):
        if r["state"] == "void":
            return "void", bet["stake"]
        tier = self.games[r["game"]].tier(bet["market"], bet["selection"], json.loads(r["outcome"]))
        returns = payout(bet["stake"], json.loads(bet["terms"]).get(tier, 0))
        if cut:
            returns = returns * cut["to"] // cut["from"]
        return "won" if returns else "lost", returns

    def explain(self, r, e):
        if isinstance(e, NoAnswer):
            log.warning("The bets on %s can't be paid yet; trying again in %s s. %s", r["id"], RETRY, e)
        else:
            super().explain(r, e)
