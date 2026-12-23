"""Taking bets.

What is bet on, and at what odds, is checked here against the round as it was published. place_bets in schema.sql
checks the clock and what the house and the player can still win, and records the bet as pending. Then Nahubet is asked
for the stake, and the bet counts from the moment that is written down.
"""
import asyncio
import json
import secrets
import time
import uuid

from . import fair
from .db import log
from .games import BadSelection
from .nahubet import NoAnswer
from .units import amount, parse_amount, payout

MOST_BETS = 50  # that one player can try to place on one round
GROUP = 200     # bets that are taken together at most
AT_ONCE = 2     # groups that one process works on at the same time: Nahubet is asked for one while the next is placed

REFUSALS = {
    "key_reused": (409, "This Idempotency-Key was already used for a different bet. Use a new one for each bet."),
    "unknown_round": (404, "There is no such round."),
    "not_open": (409, "Betting on this round hasn't started yet."),
    "closed": (409, "Betting on this round is over."),
    "too_many": (409, f"You can place at most {MOST_BETS} bets on one round."),
    "round_limit": (422, "Together, your bets on this round could return more than one player can win on a round."),
    "house_limit": (409, "This round can't take any more bets this large. Try a smaller stake or the next round."),
    "cancelled": (409, "Your stake wasn't confirmed before the draw, so this bet doesn't count. If the stake was "
                       "taken, it goes back into your balance."),
    "unconfirmed": (503, "Your stake isn't confirmed yet. Send the same request again, with the same Idempotency-Key, "
                         "to find out whether the bet counts."),
}


class Refused(Exception):
    """A request the rules don't allow. code is for programs, the message for people."""

    def __init__(self, status, code, message):
        super().__init__(message)
        self.status, self.code = status, code


def refusal(code):
    status, message = REFUSALS[code]
    return Refused(status, code, message)


def new_id():
    """A random UUID that starts with the time (version 7), so that new bets are together in the database's indexes."""
    return uuid.UUID(int=time.time_ns() // 1_000_000 << 80 | 7 << 76 | secrets.randbits(12) << 64 | 2 << 62
                     | secrets.randbits(62))


def check(settings, game, odds, market, selection, stake_text):
    """The bet that is asked for, at the odds of its round. Raises Refused."""
    try:
        stake = parse_amount(stake_text)
    except ValueError:
        raise Refused(422, "bad_stake", 'Write the stake as text in birr, like "10.00".') from None
    if not settings.min_stake <= stake <= settings.max_stake:
        raise Refused(422, "bad_stake", f"The stake must be {amount(settings.min_stake)} to "
                                        f"{amount(settings.max_stake)}.")
    try:
        tidy, terms = game.terms(odds, market, selection)
    except BadSelection as e:
        raise Refused(422, "bad_selection", str(e)) from None
    best = max(terms.values())
    most = payout(stake, best)
    if most > settings.max_payout:
        raise Refused(422, "bad_stake", f"This bet could return {amount(most)}, and a round returns at most "
                                        f"{amount(settings.max_payout)} to one player. Stake "
                                        f"{amount(settings.max_payout * 100 // best)} or less.")
    return {"market": market, "selection": tidy, "terms": terms, "stake": stake, "max_payout": most}


async def write_down(db, answers):
    """Puts Nahubet's answers about stakes on their bets. Returns those bets as they are now, by id."""
    answers = [{"id": bet_id, "refusal": answer["refusal"]} for bet_id, answer in answers.items()]
    return {str(b["id"]): b for b in await db.fetch("SELECT * FROM answer_bets($1)", json.dumps(answers))}


class Desk:
    """Takes this process's bets. The ones that come in while others are being taken wait and then go together, so in
    a rush each group is larger and a bet costs less, for this database and for Nahubet's. A process places one group
    at a time: in the database two would only wait for each other, and out here the second one still grows."""

    def __init__(self, database, nahubet, settings, now):
        self.database, self.nahubet, self.settings = database, nahubet, settings
        self.now = now  # tells the time that the database has
        self.waiting, self.busy, self.tasks = [], 0, set()
        self.placing = asyncio.Lock()

    async def place(self, player, key, round_id, bet):
        """Returns (the bet, what Nahubet said about the balance if it was asked now, whether the bet is new). Raises
        Refused. A repeat of an earlier request returns the bet that one placed, so a player who didn't get the answer
        can safely ask again.
        """
        bet = {"id": str(new_id()), "arrived": self.now().isoformat(), "player": str(player), "key": key,
               "round": round_id, **bet,
               "request": fair.canonical([round_id, bet["market"], bet["selection"], bet["stake"]])}
        answer = asyncio.get_running_loop().create_future()
        self.waiting.append((bet, answer))
        if self.busy < AT_ONCE:
            self.busy += 1
            task = asyncio.create_task(self.work())
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        return await answer

    async def work(self):
        try:
            while self.waiting:
                group = []
                try:
                    async with self.placing:
                        group, self.waiting = self.waiting[:GROUP], self.waiting[GROUP:]
                        rows = await self.record([bet for bet, _ in group])
                    results = await self.confirm(rows)
                except Exception as e:
                    results = [e] * len(group)
                for (_, answer), result in zip(group, results):
                    if answer.done():  # the player didn't wait for it
                        continue
                    if isinstance(result, Exception):
                        answer.set_exception(result)
                    else:
                        answer.set_result(result)
        finally:
            self.busy -= 1

    async def record(self, group):
        """Checks the bets against the clock and what can still be won, and records those that pass as pending."""
        if not group:  # the other group took them all
            return []
        async with self.database() as db:
            return await db.fetch("SELECT * FROM place_bets($1, $2, $3)", json.dumps(group),
                                  self.settings.max_payout, MOST_BETS)

    async def confirm(self, rows):
        """Asks Nahubet for the stakes. For each bet what `place` returns, or the exception it raises."""
        pending = {r["bet"]["id"]: r["bet"] for r in rows
                   if r["result"] in ("new", "repeat") and r["bet"]["state"] == "pending"}
        said, now = {}, {}
        if pending:
            try:
                said = await self.nahubet.take_stakes(list(pending.values()))
            except NoAnswer as e:
                log.warning("%s new bets are not confirmed. %s", len(pending), e)
            else:
                async with self.database() as db:
                    now = await write_down(db, said)
        return [self.result(r["result"], r["bet"], now, said) for r in rows]

    @staticmethod
    def result(result, bet, now, said):
        if result not in ("new", "repeat"):
            return refusal(result)
        bet = now.get(str(bet["id"]), bet)
        if bet["state"] == "refused":
            why = json.loads(bet["refusal"])
            return Refused(409, why["code"], why["message"])
        if bet["state"] in ("pending", "cancelled"):
            return refusal("cancelled" if bet["state"] == "cancelled" else "unconfirmed")
        return bet, said.get(str(bet["id"])), result == "new"
