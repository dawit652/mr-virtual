"""Rounds, bets and money in a real database whose clock only moves when a test moves it."""
import asyncio
import collections
import json
import logging
import unittest
import unittest.mock
from datetime import timedelta

import asyncpg

from game_service import fair
from game_service.bets import MOST_BETS, Refused, check, new_id
from game_service.cashier import BATCH, Cashier
from game_service.clock import Clock
from game_service.db import ROUND_LOCKS
from game_service.games import Football, Keno, Race, Wheel, all_games
from game_service.show import phase
from tests.helpers import KEY, DatabaseTest, World

WHEEL = Wheel(30, 15)


class MoneyTest(DatabaseTest):
    async def assertRefused(self, code, bet):
        with self.assertRaises(Refused) as caught:
            await bet
        self.assertEqual(code, caught.exception.code)

    async def assertSound(self, world, key=KEY):
        self.assertEqual([], await world.audit(key))

    # ---- the clock

    async def test_a_round_from_start_to_end(self):
        async with World(WHEEL) as w:
            rounds = w.board.live("wheel")
            self.assertEqual(3, len(rounds), "the current round and two more are published")
            r = rounds[0]
            self.assertEqual("open", phase(r, w.board.now()))
            self.assertEqual(["upcoming"] * 2, [phase(x, w.board.now()) for x in rounds[1:]])
            self.assertEqual(rounds[0]["settles_at"], rounds[1]["opens_at"], "there is no gap between rounds")

            secret = fair.make_seed(KEY, r["id"], r["nonce"])
            everything = " ".join(str(dict(x)) for x in await w.db.fetch("SELECT * FROM rounds"))
            self.assertNotIn(secret, everything, "the seed is nowhere in the database before the draw")
            self.assertNotIn(secret, w.board.show(r))
            self.assertIsNone(json.loads(w.board.show(r))["document"])

            await w.wait(29)
            self.assertEqual("open", phase(await w.round(r["id"]), w.board.now()))
            await w.wait(1.5)
            closed = json.loads(w.board.show(w.current()))
            self.assertEqual((r["id"], "closed", None), (closed["id"], closed["phase"], closed["outcome"]))
            await w.wait(0.5)
            drawn = json.loads(w.board.show(w.current()))
            self.assertEqual((r["id"], "closed"), (drawn["id"], drawn["phase"]))
            self.assertEqual(r["commitment"], fair.sha256(drawn["document"]))
            self.assertEqual(secret, json.loads(drawn["document"])["seed"])
            await w.wait(14)
            self.assertEqual("settled", (await w.round(r["id"]))["state"])
            self.assertEqual("open", phase(w.current(), w.board.now()))
            await self.assertSound(w)

    async def test_bets_only_while_the_round_is_open(self):
        async with World(WHEEL) as w:
            now, following = w.board.live("wheel")[:2]
            p = w.player()
            await self.assertRefused("not_open", w.bet(p, "colour", "red", round_id=following["id"]))
            await w.set_time(29.999)
            await w.bet(p, "colour", "red", round_id=now["id"])
            await w.set_time(0.001)  # the draw hasn't happened yet, but time is up
            self.assertEqual("undrawn", (await w.round(now["id"]))["state"])
            await self.assertRefused("closed", w.bet(p, "colour", "red", round_id=now["id"]))
            await self.assertRefused("unknown_round", w.bet(p, "colour", "red", round_id="wheel-1"))
            await self.assertSound(w)

    async def test_a_bet_that_had_to_wait_in_the_server(self):
        """In a rush the server gets to some bets only after the close. They count if they arrived before it."""
        async with World(WHEEL) as w:
            r, p = w.current(), w.player()
            await w.set_time(29.9)
            arrived = w.time
            w.desk.now = lambda: arrived
            await w.wait(0.9)
            bet = (await w.bet(p, "colour", "red", round_id=r["id"]))[0]
            self.assertEqual(("open", arrived), (bet["state"], bet["placed_at"]))
            await w.wait(0.3)
            self.assertEqual("drawn", (await w.round(r["id"]))["state"])
            await self.assertRefused("closed", w.bet(p, "colour", "red", round_id=r["id"]))
            w.desk.now = lambda: w.time + timedelta(seconds=99)  # as if this computer's stopwatch ran far too fast
            await w.wait(14)
            bet = (await w.bet(p, "colour", "red"))[0]
            self.assertEqual(w.time, bet["placed_at"], "nobody bets in the future")
            await self.assertSound(w)

    async def test_the_draw_waits_for_bets_being_placed(self):
        async with World(WHEEL) as w:
            r, p, late = w.current(), w.player(), w.player()
            bet = {"id": str(new_id()), "player": str(p), "key": "k" * 8, "request": "", "round": r["id"],
                   "arrived": w.time.isoformat(),
                   **check(w.settings, WHEEL, json.loads(r["odds"]), "colour", "red", "10.00")}
            await w.set_time(30.9)
            async with w.pool.acquire() as other:
                unfinished = other.transaction()
                await unfinished.start()
                await other.execute("SELECT * FROM place_bets($1, $2, $3)", json.dumps([bet]), w.settings.max_payout, 1)
                await w.set_time(0.1)
                draw = asyncio.create_task(w.clock.tick(w.db))
                await asyncio.sleep(0.4)
                self.assertFalse(draw.done(), "drew while a bet was still being placed")
                after = asyncio.create_task(w.bet(late, "colour", "red", round_id=r["id"]))
                await asyncio.sleep(0.1)
                await unfinished.commit()
                await draw
            await self.assertRefused("closed", after)
            self.assertEqual("undrawn", (await w.round(r["id"]))["state"], "the bet's stake isn't confirmed yet")
            await w.wait(2)
            self.assertEqual("drawn", (await w.round(r["id"]))["state"])
            self.assertEqual({"cancelled": 1}, await w.states())
            await w.wait(12)
            await self.assertSound(w)

    async def test_after_a_long_stop(self):
        """Rounds with bets are drawn and paid late, and the ones nobody could play are left out."""
        async with World(WHEEL) as w:
            r, p = w.current(), w.player()
            for n in range(37):
                await w.bet(p, "number", str(n))
            await w.set_time(3 * 3600)
            w.clock = Clock(w.url, KEY, w.games)
            await w.wait(0)
            self.assertEqual("settled", (await w.round(r["id"]))["state"])
            self.assertEqual(1000_00 - 370_00 + 360_00, w.nahubet.balance(p))
            self.assertEqual(6, await w.db.fetchval("SELECT count(*) FROM rounds"))
            await self.assertSound(w)

    async def test_setting_the_clock_back_opens_nothing_again(self):
        async with World(WHEEL) as w:
            r, p = w.current(), w.player()
            await w.wait(45)
            await w.set_time(-45)
            await w.wait(0)
            self.assertEqual("settled", (await w.round(r["id"]))["state"])
            await self.assertRefused("closed", w.bet(p, "colour", "red", round_id=r["id"]))

    async def test_a_game_that_is_switched_off(self):
        """Its published rounds are played to the end, and no more are made."""
        async with World(WHEEL, Keno(20, 10)) as w:
            w.clock, p = Clock(w.url, KEY, w.games, ["wheel"]), w.player()
            for n in range(3):
                await w.bet(p, "picks", "7", round_id=w.current("keno")["id"])
                await w.wait(30)
            self.assertEqual([], w.board.live("keno"))
            self.assertEqual("open", phase(w.current("wheel"), w.time))
            self.assertEqual({"settled": 3}, dict(await w.db.fetch("SELECT state, count(*) FROM rounds "
                                                                   "WHERE game = 'keno' GROUP BY state")))
            self.assertEqual({}, {s: n for s, n in (await w.states()).items() if s not in ("won", "lost")})
            await self.assertSound(w)

    async def test_two_clocks_and_two_cashiers_at_once(self):
        """Even if two processes both believed they did a job, nothing would be drawn or paid twice."""
        async with World(WHEEL, Keno(20, 10)) as w:
            players = [w.player() for _ in range(5)]
            for p in players:
                for n in range(0, 37, 3):
                    await w.bet(p, "number", str(n))
            both = (w.clock, w.cashier), (Clock(w.url, KEY, w.games), Cashier(w.url, w.games, w.client))
            logging.disable(logging.ERROR)

            async def work(db, duties):
                for duty in duties:
                    duty.stuck = {}
                    await duty.tick(db)
            try:
                async with w.pool.acquire() as other:
                    for _ in range(12):
                        await w.set_time(15)
                        for _ in range(3):
                            await asyncio.gather(work(w.db, both[0]), work(other, both[1]), return_exceptions=True)
            finally:
                logging.disable(logging.NOTSET)
            await w.wait(0)
            self.assertLessEqual((await w.states()).keys(), {"won", "lost"})
            await self.assertSound(w)

    # ---- results

    async def test_the_result_does_not_depend_on_the_bets(self):
        async with World(*all_games()) as w:
            expected, p = {}, w.player(100_000_00)
            for game in w.all_games:
                r = w.current(game.id)
                draw = fair.Draw(fair.make_seed(KEY, r["id"], r["nonce"]), r["id"])
                expected[r["id"]] = game.draw(json.loads(r["setup"]), draw)
                market, selections = next(iter(json.loads(r["odds"]).items()))
                selection = "1,2,3" if game.id == "keno" else next(iter(selections))
                await w.bet(p, market, selection, "500.00", round_id=r["id"])
            await w.wait(80)
            for round_id, outcome in expected.items():
                self.assertEqual(outcome, json.loads((await w.round(round_id))["outcome"]))
            await self.assertSound(w)

    async def test_without_the_key_bets_are_refunded(self):
        async with World(WHEEL) as w:
            r, p = w.current(), w.player()
            await w.bet(p, "colour", "red", "250.00")
            other = bytes(32)
            w.clock = Clock(w.url, other, w.games)
            with self.assertLogs("uvicorn.game_service", "ERROR"):
                await w.wait(31)
            self.assertEqual("refunded", (await w.round(r["id"]))["state"])
            self.assertEqual("void", phase(await w.round(r["id"]), w.board.now()))
            self.assertEqual(1000_00, w.nahubet.balance(p))
            self.assertEqual({"void": 1}, await w.states())
            self.assertEqual([], [x for x in await w.audit(other) if r["id"] in x or "bet" in x])

    # ---- bets and money

    async def test_a_bet_on_every_number(self):
        async with World(WHEEL) as w:
            house = """SELECT balance + (SELECT sum(reserve) FROM rounds WHERE state <> 'settled') FROM house"""
            p, before = w.player(), await w.db.fetchval(house)
            for n in range(37):
                _, said, _ = await w.bet(p, "number", str(n))
            self.assertEqual("63000", said["balance"], "the player hears their new balance with each bet")
            await w.wait(31)
            self.assertEqual(630_00, w.nahubet.balance(p), "nothing is paid until the result has been shown")
            await w.wait(14)
            self.assertEqual(990_00, w.nahubet.balance(p), "one of the 37 bets pays 36 times its stake")
            self.assertEqual({"lost": 36, "won": 1}, await w.states())
            self.assertEqual(before + 10_00, await w.db.fetchval(house))
            await self.assertSound(w)

    async def test_keno_pays_by_hits(self):
        async with World(Keno(45, 15)) as w:
            r, p = w.current(), w.player(10_000_00)
            numbers = Keno(45, 15).draw({}, fair.Draw(fair.make_seed(KEY, r["id"], r["nonce"]), r["id"]))["numbers"]
            missed = [n for n in range(1, 81) if n not in numbers]
            pick = ",".join(map(str, numbers[:3] + missed[:2]))  # 3 of 5 pays 2.00
            await w.bet(p, "picks", pick, "100.00")
            await w.bet(p, "picks", ",".join(map(str, missed[:5])), "100.00")
            await w.bet(p, "picks", ",".join(map(str, numbers[:5])), "10.00")  # 5 of 5 pays 800.00
            await w.wait(60)
            self.assertEqual(10_000_00 - 210_00 + 200_00 + 8000_00, w.nahubet.balance(p))
            await self.assertSound(w)

    async def test_keno_wins_share_the_prize_money(self):
        """Keno takes every bet, whatever it promises, and still never pays more than it has. A cashier that starts
        again in the middle goes on with the same share."""
        game = Keno(45, 15)
        async with World(game, bankroll=100_000_00) as w:
            r, lucky, others = w.current(), w.player(), [w.player() for _ in range(6)]
            self.assertEqual("5000.00", json.loads(w.board.show(r))["prize_money"])
            numbers = game.draw({}, fair.Draw(fair.make_seed(KEY, r["id"], r["nonce"]), r["id"]))["numbers"]
            hit, missed = ",".join(map(str, numbers[:5])), [n for n in range(1, 81) if n not in numbers]
            await w.bet(lucky, "picks", hit, "20.00")  # 5 of 5 pays 800.00
            for p in others:
                await w.bet(p, "picks", hit, "10.00")
                await w.bet(p, "picks", ",".join(map(str, numbers[:3] + missed[:2])), "30.00")  # 3 of 5 pays 2.00
                await w.bet(p, "picks", ",".join(map(str, missed[:10])), "10.00")  # could have won 100,000
            await w.wait(31)
            with unittest.mock.patch("game_service.cashier.BATCH", 4):
                await w.set_time(29)
                await w.clock.tick(w.db)
                await w.cashier.tick(w.db)
                self.assertEqual(15, (await w.states())["open"], "one batch is settled")
                w.cashier = Cashier(w.url, w.games, w.client)
                await w.wait(0)
            wins, there = 16_000_00 + 6 * (8_000_00 + 60_00), 5000_00 + 20_00 + 6 * 50_00
            shown = json.loads(w.board.show(await w.round(r["id"])))
            self.assertEqual(({"from": "64360.00", "to": "5320.00"}, "settled"), (shown["wins_cut"], shown["phase"]))
            self.assertEqual(980_00 + 16_000_00 * there // wins, w.nahubet.balance(lucky))
            self.assertEqual({950_00 + 8_000_00 * there // wins + 60_00 * there // wins},
                             {w.nahubet.balance(p) for p in others})
            await self.assertSound(w)
            for change, found in (("UPDATE rounds SET cut = NULL WHERE cut IS NOT NULL", "about cut wins"),
                                  ("UPDATE bets SET payout = payout + 1 WHERE state = 'won'", "should be won with"),
                                  ("UPDATE pots SET room = 1", "can still promise 1 ")):
                attempt = w.db.transaction()
                await attempt.start()
                await w.db.execute("SET LOCAL session_replication_role = replica")  # switches the triggers off
                await w.db.execute(change)
                self.assertTrue([x for x in await w.audit() if found in x], change)
                await attempt.rollback()

    async def test_asking_twice_places_one_bet(self):
        async with World(WHEEL) as w:
            r, p = w.current(), w.player()
            first, _, is_new = await w.bet(p, "colour", "red", key="same-key")
            self.assertEqual(("open", True), (first["state"], is_new))
            again = await asyncio.gather(*(w.bet(p, "colour", "red", key="same-key") for _ in range(10)))
            self.assertEqual({(first["id"], False)}, {(bet["id"], new) for bet, _, new in again})
            self.assertEqual(990_00, w.nahubet.balance(p))
            await self.assertRefused("key_reused", w.bet(p, "colour", "black", key="same-key"))
            await w.wait(45)
            late, _, is_new = await w.bet(p, "colour", "red", key="same-key", round_id=r["id"])
            self.assertEqual((first["id"], False), (late["id"], is_new), "still answered once the round is over")
            self.assertNotEqual("open", late["state"])
            other = w.player()
            self.assertTrue((await w.bet(other, "colour", "red", key="same-key"))[2], "keys belong to one player")
            await self.assertSound(w)

    async def test_the_same_request_at_the_same_moment(self):
        async with World(WHEEL) as w:
            p = w.player()
            answers = await asyncio.gather(*(w.bet(p, "colour", "red", key="same-key") for _ in range(20)))
            self.assertEqual(1, sum(is_new for _, _, is_new in answers))
            self.assertEqual({"open": 1}, await w.states())
            self.assertEqual(990_00, w.nahubet.balance(p))

    async def test_no_one_can_bet_more_than_they_have(self):
        async with World(WHEEL) as w:
            p = w.player()
            answers = await asyncio.gather(*(w.bet(p, "colour", "red", "100.00", key=f"wish-{n}") for n in range(40)),
                                           return_exceptions=True)
            self.assertEqual(10, sum(isinstance(a, tuple) for a in answers))
            self.assertEqual({"insufficient_funds"}, {a.code for a in answers if isinstance(a, Exception)})
            self.assertEqual(0, w.nahubet.balance(p))
            self.assertEqual({"open": 10, "refused": 30}, await w.states())
            refused = next(n for n, a in enumerate(answers) if isinstance(a, Exception))
            await self.assertRefused("insufficient_funds", w.bet(p, "colour", "red", "100.00", key=f"wish-{refused}"))
            await self.assertSound(w)
            await w.wait(45)
            await self.assertSound(w)

    async def test_a_player_can_only_try_so_often(self):
        async with World(WHEEL) as w:
            p = w.player()
            w.nahubet.excluded.add(str(p))
            answers = await asyncio.gather(*(w.bet(p, "colour", "red") for _ in range(MOST_BETS + 5)),
                                           return_exceptions=True)
            self.assertEqual({"self_excluded": MOST_BETS, "too_many": 5}, collections.Counter(a.code for a in answers))
            await self.assertSound(w)

    async def test_the_house_never_promises_more_than_it_has(self):
        async with World(WHEEL, bankroll=100_000_00) as w:
            players = [w.player() for _ in range(20)]
            w.nahubet.excluded |= {str(p) for p in players[:5]}  # what they ask for has to become free again
            for attempt in range(3):
                answers = await asyncio.gather(*(w.bet(p, "number", "7") for p in players for _ in range(4)),
                                               return_exceptions=True)
                self.assertLessEqual({a.code for a in answers if isinstance(a, Exception)},
                                     {"house_limit", "self_excluded"})
            # 5% of the house's 100,000 is kept for the round, and each bet can win 350 of it. So there is room for 14
            # bets, also where a refused one was for a moment.
            self.assertEqual(5000_00, w.current()["reserve"])
            while (await w.states())["open"] < 14:
                await w.bet(players[-1], "number", "7")
            await self.assertRefused("house_limit", w.bet(players[-1], "number", "7"))
            await self.assertSound(w)
            await w.wait(45)
            await self.assertSound(w)

    async def test_what_the_owner_sets_aside(self):
        """The bankroll can be raised and lowered, but never below what the house still has."""
        async with World(WHEEL, bankroll=100_000_00) as w:
            for total in (100_000_00, 150_000_00, 150_000_00, 60_000_00):
                await w.db.execute("SELECT set_bankroll($1)", total)
                await self.assertSound(w)
            reserves = await w.db.fetchval("SELECT sum(reserve)::bigint FROM rounds")
            self.assertEqual(60_000_00 - reserves, await w.db.fetchval("SELECT balance FROM house"))
            self.assertEqual(3, await w.db.fetchval("SELECT count(*) FROM ledger WHERE kind = 'bankroll'"))
            await w.db.execute("SELECT set_bankroll(0)")
            self.assertEqual(0, await w.db.fetchval("SELECT balance FROM house"))
            await self.assertSound(w)
            await w.wait(200)
            self.assertEqual(0, w.current()["reserve"])
            await self.assertRefused("house_limit", w.bet(w.player(), "colour", "red"))
            await w.db.execute("SELECT set_bankroll(0)")  # the reserves of the rounds back then have come home
            self.assertEqual(0, await w.db.fetchval("SELECT balance FROM house"))
            await self.assertSound(w)

    async def test_a_player_can_win_only_so_much_on_a_round(self):
        async with World(WHEEL) as w:
            p = w.player(1_000_000_00)
            await w.bet(p, "number", "7", "10000.00")
            await self.assertRefused("round_limit", w.bet(p, "number", "7", "10000.00"))
            left = w.settings.max_payout - 360_000_00
            await w.bet(p, "number", "7", f"{left // 36 // 100}.{left // 36 % 100:02d}")
            await self.assertRefused("round_limit", w.bet(p, "colour", "red"))
            await w.bet(w.player(), "colour", "red")
            await self.assertSound(w)

    async def test_stakes_and_selections(self):
        async with World(WHEEL, Keno(45, 15)) as w:
            p = w.player(100_000_00)
            for stake in ("9.99", "0", "10000.01", "-10", "10.001", "1e2", "10,00", "", "ten", "NaN", "٥٠"):
                await self.assertRefused("bad_stake", w.bet(p, "colour", "red", stake))
            for market, selection in (("colour", "green"), ("color", "red"), ("number", "37"), ("number", "07")):
                await self.assertRefused("bad_selection", w.bet(p, market, selection))
            keno = w.current("keno")["id"]
            await self.assertRefused("bad_stake", w.bet(p, "picks", "1,2,3,4,5,6,7,8,9,10", "50.01", round_id=keno))
            await w.bet(p, "picks", "1,2,3,4,5,6,7,8,9,10", "50.00", round_id=keno)
            self.assertEqual(100_000_00 - 50_00, w.nahubet.balance(p))

    async def test_a_round_with_many_bets(self):
        """More bets than fit in one batch, several for each player."""
        async with World(WHEEL) as w:
            players = [w.player(100_000_00) for _ in range(40)]
            await asyncio.gather(*(w.bet(p, "colour", colour) for p in players for colour in ["red", "black"] * 16))
            self.assertEqual({"open": 40 * 32}, await w.states())
            self.assertGreater(40 * 32, 2 * BATCH)
            self.assertLess(w.nahubet.asked["stakes"], 40, "bets that come at the same time share a request")
            await w.wait(45)
            self.assertLessEqual((await w.states()).keys(), {"won", "lost"})
            self.assertEqual(3, w.nahubet.asked["results"])
            await self.assertSound(w)

    async def test_bets_that_wait_go_together(self):
        """While a process places one group of bets, no second one waits for it in the database. It still grows."""
        async with World(WHEEL) as w:
            def bet():
                return asyncio.create_task(w.bet(w.player(), "colour", "red"))

            async with w.pool.acquire() as draw, draw.transaction(), asyncio.timeout(15):
                await draw.execute("SELECT pg_advisory_xact_lock($1, hashtext($2))", ROUND_LOCKS, w.current()["id"])
                bets = [bet()]
                while not w.desk.busy or w.desk.waiting:  # until it waits for the draw
                    await asyncio.sleep(0.01)
                bets += [bet() for _ in range(59)]
                while len(w.desk.waiting) < 59:
                    await asyncio.sleep(0.01)
            await asyncio.gather(*bets)
            self.assertEqual({"open": 60}, await w.states())
            self.assertEqual(2, w.nahubet.asked["stakes"])
            await self.assertSound(w)

    async def test_random_play_adds_up(self):
        """All games, many players, bets of every kind, for ten minutes of game time."""
        async with World(*all_games()) as w:
            players = [w.player(20_000_00) for _ in range(12)]
            for step in range(24):
                bets = []
                for i, p in enumerate(players):
                    r = w.current(w.all_games[(i + step) % 4].id)
                    odds = json.loads(r["odds"])
                    market = list(odds)[(i * 7 + step) % len(odds)]
                    names = list(odds[market])
                    pick = ",".join(str((i * k + step) % 80 + 1) for k in range(1, 2 + step % 6)) \
                        if r["game"] == "keno" else names[(i * 13 + step * 5) % len(names)]
                    bets.append(w.bet(p, market, pick, f"{10 + (i * step) % 40}.{i:02d}", round_id=r["id"]))
                for answer in await asyncio.gather(*bets, return_exceptions=True):
                    if isinstance(answer, Exception):
                        self.assertIsInstance(answer, Refused)
                        self.assertIn(answer.code, ("closed", "bad_selection"))
                await w.wait(25)
            await self.assertSound(w)
            await w.wait(200)
            states = await w.states()
            self.assertGreater(states["won"], 20)
            self.assertEqual({"won", "lost"}, states.keys())
            await self.assertSound(w)

    # ---- history

    async def test_history_cannot_be_changed(self):
        async with World(WHEEL) as w:
            p = w.player()
            await w.bet(p, "colour", "red")
            await w.wait(45)
            await w.bet(p, "colour", "red")
            for change in ("UPDATE ledger SET amount = amount + 1", "DELETE FROM ledger", "TRUNCATE ledger",
                           "DELETE FROM bets", "TRUNCATE bets", "UPDATE bets SET stake = 1 WHERE state = 'open'",
                           "UPDATE bets SET selection = 'black', state = 'won', payout = 1, settled_at = now() "
                           "WHERE state = 'open'",
                           "UPDATE bets SET payout = 2000, state = 'won' WHERE state <> 'open'",
                           "UPDATE bets SET paid = 1 WHERE state <> 'open'", "UPDATE bets SET paid = 1",
                           "UPDATE bets SET state = 'open', payout = NULL, settled_at = NULL, paid = NULL "
                           "WHERE state <> 'open'",
                           "UPDATE bets SET state = 'pending' WHERE state = 'open'",
                           "DELETE FROM rounds", "UPDATE rounds SET odds = '{}' WHERE state = 'undrawn'",
                           "UPDATE rounds SET commitment = 'x', state = 'void' WHERE state = 'undrawn'",
                           "UPDATE rounds SET outcome = '{\"number\": 1}' WHERE state = 'settled'",
                           "UPDATE rounds SET shares = true WHERE state = 'settled'",
                           "UPDATE rounds SET state = 'undrawn', seed = NULL, outcome = NULL WHERE state = 'settled'",
                           "UPDATE house SET balance = -1", "UPDATE pots SET room = -1"):
                with self.assertRaises((asyncpg.RaiseError, asyncpg.CheckViolationError), msg=change):
                    await w.db.execute(change)
            await self.assertSound(w)

    async def test_the_audit_notices_tampering(self):
        async with World(WHEEL, Football(45, 30), Race(40, 20)) as w:
            p = w.player()
            for n in range(37):
                await w.bet(p, "number", str(n))
            await w.wait(45)
            await w.bet(p, "colour", "red")
            await self.assertSound(w)
            won, lost = [await w.db.fetchval(f"SELECT max(id::text) FROM bets WHERE state = '{state}'")
                         for state in ("won", "lost")]
            for change, found in (
                    ("UPDATE house SET balance = balance + 100", "house"),
                    (f"UPDATE ledger SET amount = 9 WHERE kind = 'win' AND ref = '{won}'", f"bet {won}: is won, which"),
                    (f"DELETE FROM ledger WHERE kind = 'bet' AND ref = '{lost}'", f"bet {lost}: is lost, which"),
                    ("INSERT INTO ledger (at, kind, ref, from_account, to_account, amount) "
                     "VALUES (now(), 'win', '999', 'house', 'bank', 5)", "does not exist"),
                    ("UPDATE ledger SET amount = amount - 1 WHERE kind = 'release'", "its pot"),
                    ("UPDATE pots SET room = room + 1", "can still promise"),
                    (f"UPDATE bets SET payout = 36000, state = 'won' WHERE id = '{lost}'", f"bet {lost}: is won"),
                    (f"UPDATE bets SET terms = '{{\"win\": 9900}}' WHERE id = '{won}'", "published odds"),
                    (f"UPDATE bets SET max_payout = 99900 WHERE id = '{won}'", "highest payout"),
                    (f"UPDATE bets SET placed_at = placed_at + interval '40 seconds' WHERE id = '{won}'",
                     "betting time"),
                    ("UPDATE bets SET state = 'open', payout = NULL, settled_at = NULL, paid = NULL "
                     f"WHERE id = '{won}'", "still has open bets"),
                    (f"UPDATE bets SET paid = NULL WHERE id = '{won}'", "never confirmed by Nahubet"),
                    (f"UPDATE bets SET paid = 0 WHERE id = '{won}'", "but Nahubet paid 0"),
                    (f"UPDATE bets SET paid = paid - 1 WHERE id = '{won}'", "but at Nahubet"),
                    ("UPDATE rounds SET odds = '{}' WHERE state = 'undrawn' AND game = 'race'", "commitment"),
                    ("UPDATE rounds SET outcome = '{\"number\": 38, \"colour\": \"red\"}' WHERE state = 'settled'",
                     "not the one its seed gives")):
                attempt = w.db.transaction()
                await attempt.start()
                await w.db.execute("SET LOCAL session_replication_role = replica")  # switches the triggers off
                self.assertNotIn(await w.db.execute(change), ("UPDATE 0", "DELETE 0"), change)
                problems = await w.audit()
                self.assertTrue([x for x in problems if found in x], (change, problems))
                await attempt.rollback()
            await self.assertSound(w)


if __name__ == "__main__":
    unittest.main()
