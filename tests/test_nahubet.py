"""What happens to bets and money when Nahubet is slow, unreachable, or its answers get lost."""
import asyncio
import base64
import json
import logging
import random
import time
import unittest
import uuid

from game_service.bets import Refused
from game_service.games import Wheel, all_games
from game_service.nahubet import NoAnswer, read_pass
from tests.fake_nahubet import SECRET, encode, make_pass
from tests.helpers import DatabaseTest, World

WHEEL = Wheel(30, 15)


class PassTest(unittest.TestCase):
    def test_only_a_valid_pass_signs_a_player_in(self):
        player, now = uuid.uuid4(), int(time.time())
        good = make_pass(player)
        self.assertEqual(player, read_pass(SECRET, good))
        header, claims, signature = good.split(".")
        other = json.loads(base64.urlsafe_b64decode(claims + "==")) | {"sub": str(uuid.uuid4())}
        forged = f"{header}.{encode(json.dumps(other).encode())}.{signature}"
        for bad in (make_pass(player, b"another secret"), make_pass(player, exp=now - 1), make_pass(player, exp=0),
                    make_pass(player, aud="something else"), forged, f"{header}.{claims}.", f"{header}.{claims}",
                    f".{claims}.{signature}", good[:-2], good + "A", good + "=", "", ".", "..", "nonsense",
                    "\xe9.\xe9.\xe9"):
            self.assertIsNone(read_pass(SECRET, bad), bad)


class NahubetTest(DatabaseTest):
    def setUp(self):
        logging.disable(logging.ERROR)  # the service says a lot when Nahubet is gone, and here it often is
        self.addCleanup(logging.disable, logging.NOTSET)

    async def assertRefused(self, code, bet):
        with self.assertRaises(Refused) as caught:
            await bet
        self.assertEqual(code, caught.exception.code)

    # ---- taking the stake

    async def test_asking_again_after_no_answer(self):
        """However a request fails, the player can repeat it, and the bet counts once and is paid for once."""
        async with World(WHEEL, patience=0.5) as w:
            for n, trouble in enumerate(("unreachable", "error", "lost", "slow", "nonsense"), 1):
                with self.subTest(trouble):
                    p, key = w.player(), f"key-of-{trouble}"
                    w.nahubet.trouble = trouble
                    await self.assertRefused("unconfirmed", w.bet(p, "colour", "red", key=key))
                    await self.assertRefused("unconfirmed", w.bet(p, "colour", "red", key=key))
                    self.assertEqual({"pending": 1} | ({"open": n - 1} if n > 1 else {}), await w.states())
                    w.nahubet.trouble = None
                    bet, said, is_new = await w.bet(p, "colour", "red", key=key)
                    self.assertEqual(("open", "99000", False), (bet["state"], said["balance"], is_new))
                    self.assertEqual(990_00, w.nahubet.balance(p))
            await self.assertSound(w)
            await w.wait(45)
            await self.assertSound(w)

    async def assertSound(self, world):
        self.assertEqual([], await world.audit())

    async def test_a_connection_that_was_closed_is_no_trouble(self):
        """The player notices nothing: the same request is sent again on a new connection."""
        async with World(WHEEL) as w:
            for trouble in ("unreachable", "lost"):
                p = w.player()
                w.nahubet.troubles.append(trouble)
                bet, said, is_new = await w.bet(p, "colour", "red")
                self.assertEqual(("open", "99000", True), (bet["state"], said["balance"], is_new))
            await self.assertSound(w)

    async def test_an_unconfirmed_stake_is_asked_for_again(self):
        """The player is gone, and so may be the process that took the bet. The cashier finds out what became of it."""
        async with World(WHEEL) as w:
            rich, poor = w.player(), w.player(5_00)
            w.nahubet.trouble = "unreachable"
            for p in (rich, poor):
                await self.assertRefused("unconfirmed", w.bet(p, "colour", "red"))
            await w.wait(7)
            self.assertEqual({"pending": 2}, await w.states())
            w.nahubet.trouble = None
            await w.work()
            self.assertEqual({"open": 1, "refused": 1}, await w.states())
            self.assertEqual((990_00, 5_00), (w.nahubet.balance(rich), w.nahubet.balance(poor)))
            await self.assertSound(w)

    async def test_no_answer_until_the_draw(self):
        """The draw waits a little for the last stakes. Then their bets are out, and what was taken goes back."""
        async with World(WHEEL) as w:
            r = w.current()
            sure, taken, unheard = w.player(), w.player(), w.player()
            await w.set_time(29.9)
            await w.bet(sure, "colour", "red")
            w.nahubet.trouble = "lost"
            await self.assertRefused("unconfirmed", w.bet(taken, "colour", "red", key="taken-key"))
            w.nahubet.trouble = "unreachable"
            await self.assertRefused("unconfirmed", w.bet(unheard, "colour", "red", key="unheard-key"))
            await w.wait(2)
            self.assertEqual("undrawn", (await w.round(r["id"]))["state"])
            self.assertEqual("closed", json.loads(w.board.show(w.current()))["phase"])
            await w.wait(2)
            self.assertEqual("drawn", (await w.round(r["id"]))["state"])
            self.assertEqual({"open": 1, "cancelled": 2}, await w.states())
            w.nahubet.trouble = None
            late = w.nahubet.stakes  # a request that was on its way all the time, and arrives after everything else
            asked = [w.client.about(b) for b in await w.db.fetch("SELECT * FROM bets WHERE player = $1", unheard)]
            for p, key in ((taken, "taken-key"), (unheard, "unheard-key")):
                await self.assertRefused("cancelled", w.bet(p, "colour", "red", key=key, round_id=r["id"]))
            self.assertEqual((990_00, 1000_00), (w.nahubet.balance(taken), w.nahubet.balance(unheard)))
            await w.wait(12)
            self.assertEqual((1000_00, 1000_00), (w.nahubet.balance(taken), w.nahubet.balance(unheard)))
            self.assertEqual("cancelled", late(asked[0])["refusal"]["code"])
            self.assertEqual(1000_00, w.nahubet.balance(unheard))
            await self.assertSound(w)

    async def test_the_answer_comes_after_the_draw(self):
        """Nahubet takes the stake, but its answer comes when the bet is already out."""
        async with World(WHEEL) as w:
            r, p = w.current(), w.player()
            await w.set_time(29.9)
            w.nahubet.troubles.append("slow")
            bet = asyncio.create_task(w.bet(p, "colour", "red"))
            while not await w.states():
                await asyncio.sleep(0.05)
            await w.wait(4)
            self.assertEqual({"cancelled": 1}, await w.states())
            await self.assertRefused("cancelled", bet)
            await w.wait(12)
            self.assertEqual({"cancelled": 1}, await w.states())
            self.assertEqual("settled", (await w.round(r["id"]))["state"])
            self.assertEqual(1000_00, w.nahubet.balance(p))
            await self.assertSound(w)

    # ---- paying

    async def test_paying_waits_until_nahubet_answers(self):
        """The bets are settled in time, and paid once Nahubet is back. The round isn't called settled before that."""
        async with World(WHEEL, patience=0.5) as w:
            r, p = w.current(), w.player()
            for n in range(37):
                await w.bet(p, "number", str(n))
            await w.wait(30)
            await w.set_time(15)
            for trouble in ("unreachable", "error", "nonsense", "slow", "lost"):
                w.nahubet.trouble = trouble
                self.assertEqual({r["id"]}, await w.work())
                self.assertEqual("drawn", (await w.round(r["id"]))["state"])
                self.assertEqual({"lost": 36, "won": 1}, await w.states())
                self.assertEqual(37, await w.db.fetchval("SELECT count(*) FROM bets WHERE paid IS NULL"))
                self.assertEqual([], await w.audit() if trouble == "error" else [])
            self.assertEqual("closed", json.loads(w.board.show(w.board.rounds[r["id"]]))["phase"])
            w.nahubet.trouble = None
            await w.wait(5)
            self.assertEqual("settled", (await w.round(r["id"]))["state"])
            self.assertEqual(990_00, w.nahubet.balance(p), "it was paid once, although it was asked for many times")
            await self.assertSound(w)

    async def test_tax_is_taken_from_wins(self):
        async with World(WHEEL) as w:
            p, w.nahubet.tax = w.player(), 15
            for n in range(37):
                await w.bet(p, "number", str(n))
            await w.wait(45)
            won = await w.db.fetchrow("SELECT * FROM bets WHERE state = 'won'")
            self.assertEqual((360_00, 360_00 - 52_50), (won["payout"], won["paid"]), "15% of the 350 that were won")
            self.assertEqual((630_00 + 307_50, w.nahubet.accounts[str(p)][1]), (won["balance"], won["moves"]))
            await self.assertSound(w)

    async def test_a_result_that_nahubet_does_not_accept(self):
        """As after Nahubet's database came back from an old backup. The others are paid, and the audit names it."""
        async with World(WHEEL) as w:
            r, p, other = w.current(), w.player(), w.player()
            for player in (p, other):
                for n in range(37):
                    await w.bet(player, "number", str(n))
            forgotten = await w.db.fetchval("SELECT id FROM bets WHERE player = $1 AND selection = '7'", p)
            del w.nahubet.bets[str(forgotten)]
            await w.wait(45)
            self.assertEqual("settled", (await w.round(r["id"]))["state"])
            self.assertEqual(990_00, w.nahubet.balance(other))
            self.assertEqual([forgotten], [b["id"] for b in await w.db.fetch("SELECT id FROM bets WHERE paid IS NULL")])
            problems = await w.audit()
            self.assertEqual(2, len(problems), problems)
            self.assertIn(f"bet {forgotten}: of player {p} was never confirmed by Nahubet", problems[0])
            self.assertIn(f"round {r['id']}: here it has", problems[1])

    async def test_the_audit_says_when_it_can_not_compare(self):
        async with World(WHEEL) as w:
            await w.bet(w.player(), "colour", "red")
            await w.wait(45)
            w.nahubet.trouble = "unreachable"
            problems = await w.audit()
            self.assertEqual(1, len(problems), problems)
            self.assertIn("could not be checked", problems[0])
            w.nahubet.trouble = None
            await self.assertSound(w)

    # ---- everything at once

    async def test_a_bad_connection_all_day(self):
        """All games and many players, while a third of all requests to Nahubet go wrong in some way."""
        async with World(*all_games()) as w:
            rand, players, waiting = random.Random(5), [w.player(20_000_00) for _ in range(15)], []
            kinds = ("unreachable", "lost", "error", "nonsense")

            async def bet(p, key, round_id, market, pick):
                try:
                    return (await w.bet(p, market, pick, key=key, round_id=round_id))[0]
                except Refused as e:
                    self.assertIn(e.code, ("unconfirmed", "closed", "cancelled"))
                    if e.code == "unconfirmed":
                        waiting.append((p, key, round_id, market, pick))
            for step in range(30):
                w.nahubet.troubles.extend(rand.choice(kinds) if rand.random() < 0.33 else None for _ in range(40))
                again, waiting[:] = [x for x in waiting if rand.random() < 0.6], []  # the others never ask again
                for i, p in enumerate(players):
                    r = w.current(rand.choice(w.all_games).id)
                    odds = json.loads(r["odds"])
                    market = rand.choice(list(odds))
                    pick = "3,14,15" if r["game"] == "keno" else rand.choice(list(odds[market]))
                    again.append((p, f"step-{step}-{i}", r["id"], market, pick))
                await asyncio.gather(*(bet(*x) for x in again))
                await w.set_time(rand.choice((3, 7, 20)))
                await w.work()
            self.assertGreater(sum((await w.states()).values()), 200)
            w.nahubet.troubles.clear()
            await w.wait(100)
            await w.wait(100)
            states = await w.states()
            self.assertLessEqual({"won", "lost", "cancelled"}, states.keys())
            self.assertFalse({"pending", "open"} & states.keys(), states)
            self.assertEqual(0, await w.db.fetchval("SELECT count(*) FROM bets WHERE paid IS NULL"))
            self.assertNotIn("open", {b["state"] for b in w.nahubet.bets.values()})
            await self.assertSound(w)

    async def test_no_answer_is_never_taken_for_one(self):
        async with World(WHEEL) as w:
            for trouble in ("unreachable", "error", "nonsense"):
                w.nahubet.trouble = trouble
                for ask in (w.client.take_stakes([]), w.client.pay([]), w.client.totals(["wheel-1"])):
                    with self.assertRaises(NoAnswer):
                        await ask


if __name__ == "__main__":
    unittest.main()
