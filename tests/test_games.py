"""The games on their own: odds, draws and which bets win. And amounts and settings. No database needed."""
import hashlib
import hmac
import json
import random
import unittest
from datetime import datetime, timezone
from fractions import Fraction
from math import comb, sqrt

from game_service import fair, units
from game_service.games import BadSelection, Football, Keno, Race, Wheel, all_games
from game_service.settings import BadSetting, Settings

SETUPS = 15
FIXED = [Race(40, 20), Football(45, 30), Wheel(30, 15)]


def seed(n):
    return hashlib.sha256(str(n).encode()).hexdigest()


class OddsTest(unittest.TestCase):
    def test_every_bet_returns_what_it_should(self):
        """The exact average return of everything on offer is just under the target, and never over it."""
        rand = random.Random(1)
        for game in FIXED:
            for _ in range(SETUPS):
                setup = game.setup(rand)
                self.assertEqual(1, sum(p for _, p in game.results(setup)))
                chances, odds = game.chances(setup), game.odds(setup)
                for market, selections in odds.items():
                    self.assertTrue(selections, f"nothing to bet on in {game.id} {market}")
                    for selection, price in selections.items():
                        returned = chances[market][selection] * price / 100
                        self.assertLessEqual(returned, game.returned, (game.id, market, selection))
                        self.assertGreater(returned, game.returned - Fraction(1, 100), (game.id, market, selection))

    def test_keno_paytable(self):
        self.assertEqual([str(n) for n in range(1, 11)], list(Keno.PAYTABLE))
        for picks, line in Keno.PAYTABLE.items():
            k = int(picks)
            chance = {h: Fraction(comb(20, h) * comb(60, k - h), comb(80, k)) for h in range(k + 1)}
            self.assertEqual(1, sum(chance.values()))
            returned = sum(chance[int(hits)] * odds / 100 for hits, odds in line.items())
            self.assertTrue(Fraction(92, 100) <= returned <= Fraction(95, 100), (picks, float(returned)))

    def test_draws_follow_the_odds(self):
        """What is drawn happens as often as the odds assume, within 5 standard errors."""
        n, rand = 6000, random.Random(2)
        for game in FIXED:
            setup = game.setup(rand)
            drawn = [game.draw(setup, fair.Draw(seed(i), game.id)) for i in range(n)]
            for market, selections in game.chances(setup).items():
                for selection, p in selections.items():
                    p, wins = float(p), sum(game.wins(market, selection, outcome) for outcome in drawn)
                    self.assertLess(abs(wins / n - p), 5 * sqrt(p * (1 - p) / n) + 1e-9, (game.id, market, selection))

    def test_keno_draws_follow_the_odds(self):
        n, game, hits = 6000, Keno(45, 15), [0] * 11
        for i in range(n):
            numbers = game.draw({}, fair.Draw(seed(i), "keno"))["numbers"]
            self.assertEqual(20, len(set(numbers) & set(range(1, 81))))
            hits[int(game.tier("picks", "1,2,3,11,25,40,41,66,79,80", {"numbers": numbers}))] += 1
        for h, count in enumerate(hits):
            p = comb(20, h) * comb(60, 10 - h) / comb(80, 10)
            self.assertLess(abs(count / n - p), 5 * sqrt(p * (1 - p) / n) + 1e-9, h)


class WinsTest(unittest.TestCase):
    def check(self, game, outcome, winners):
        """Of everything on offer, exactly these win."""
        setup = game.setup(random.Random(3))
        won = {(m, s) for m, sels in game.selections(setup).items() for s in sels if game.tier(m, s, outcome) == "win"}
        self.assertEqual(winners, won)

    def test_race(self):
        self.check(FIXED[0], {"order": [3, 5, 1, 2, 4, 6, 7, 8]},
                   {("win", "3"), ("place", "3"), ("place", "5"), ("place", "1"), ("forecast", "3-5")})

    def test_football(self):
        self.check(FIXED[1], {"home": 2, "away": 1},
                   {("result", "home"), ("goals", "over"), ("both_score", "yes"), ("score", "2-1")})
        self.check(FIXED[1], {"home": 0, "away": 0},
                   {("result", "draw"), ("goals", "under"), ("both_score", "no"), ("score", "0-0")})
        self.check(FIXED[1], {"home": 0, "away": 2},
                   {("result", "away"), ("goals", "under"), ("both_score", "no"), ("score", "0-2")})

    def test_wheel(self):
        game = FIXED[2]
        self.check(game, game.outcome(0), {("number", "0")})
        self.check(game, game.outcome(12), {("number", "12"), ("colour", "red"), ("parity", "even"), ("half", "low"),
                                            ("dozen", "1")})
        self.check(game, game.outcome(35), {("number", "35"), ("colour", "black"), ("parity", "odd"),
                                            ("half", "high"), ("dozen", "3")})

    def test_keno(self):
        game = Keno(45, 15)
        numbers, line = game.terms({"picks": Keno.PAYTABLE}, "picks", "80,07,3")
        self.assertEqual("3,7,80", numbers)
        self.assertEqual(Keno.PAYTABLE["3"], line)
        self.assertEqual("2", game.tier("picks", numbers, {"numbers": [7, 80, *range(20, 38)]}))

    def test_nonsense_is_refused(self):
        rand = random.Random(4)
        for game in all_games():
            odds = json.loads(json.dumps(game.odds(game.setup(rand))))
            for market in game.markets:
                for selection in ("", " ", "99", "0-0-0", "1,1", "1,81", "0,5", "1,2,3,4,5,6,7,8,9,10,11", "-1", "²",
                                  "1;", "win", "None"):
                    if (game.id, market, selection) in {("keno", "picks", "99")} or selection not in odds[market]:
                        with self.assertRaises(BadSelection, msg=(game.id, market, selection)):
                            game.terms(odds, market, selection)
            for market in ("", "wins", "__class__"):
                with self.assertRaises(BadSelection):
                    game.terms(odds, market, "1")


class ProofTest(unittest.TestCase):
    def test_anyone_can_check_a_round(self):
        """Follows the steps in GAME_SERVICE.md without the service's own code."""
        at = datetime(2026, 6, 1, 12, tzinfo=timezone.utc)
        for game in all_games():
            setup = game.setup(random.Random(5))
            row = {"id": f"{game.id}-1", "opens_at": at, "closes_at": at, "settles_at": at,
                   "setup": json.dumps(setup), "odds": json.dumps(game.odds(setup))}
            document = fair.document(row, seed(6))
            commitment, outcome = fair.sha256(document), game.draw(setup, fair.Draw(seed(6), row["id"]))

            self.assertEqual(commitment, hashlib.sha256(document.encode()).hexdigest())
            told = json.loads(document)

            def numbers():
                block = 0
                while True:
                    text = f"{told['round']}|{block}".encode()
                    digest = hmac.new(bytes.fromhex(told["seed"]), text, "sha256").digest()
                    yield from (int.from_bytes(digest[i:i + 8], "big") for i in (0, 8, 16, 24))
                    block += 1
            source = numbers()

            def below(n):
                return next(x for x in source if x < 2 ** 64 // n * n) % n

            def pick(weights):
                x, i = below(sum(weights)), 0
                while x >= weights[i]:
                    x, i = x - weights[i], i + 1
                return i

            if game.id == "wheel":
                redone = below(37)
                outcome = outcome["number"]
            elif game.id == "keno":
                left = list(range(1, 81))
                redone = {"numbers": [left.pop(below(len(left))) for _ in range(20)]}
            elif game.id == "football":
                redone = {side: pick(told["setup"][side]["goals"]) for side in ("home", "away")}
            else:
                left, order = told["setup"]["runners"], []
                while left:
                    order.append(left.pop(pick([r["weight"] for r in left]))["number"])
                redone = {"order": order}
            self.assertEqual(outcome, redone, game.id)

    def test_draw_is_even(self):
        """Numbers below n come out equally often (chi-square test, one in a million by chance)."""
        draw, counts = fair.Draw(seed(7), "x"), [0] * 37
        for _ in range(37_000):
            counts[draw.below(37)] += 1
        self.assertLess(sum((c - 1000) ** 2 / 1000 for c in counts), 93)


class UnitsTest(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual([1000, 1050, 1005, 5, 0], [*map(units.parse_amount, ("10", "10.5", "10.05", "0.05", "0"))])
        for text in ("", "-1", "+1", "1.", ".5", "1.234", "1e3", "1,000", " 1", "1 ", "٣", "0x10", "NaN", "1\n"):
            with self.assertRaises(ValueError, msg=repr(text)):
                units.parse_amount(text)
        self.assertEqual(["12.50", "0.05", "-3.07", "1000000.00"], [units.amount(n) for n in (1250, 5, -307, 10 ** 8)])
        self.assertEqual(2457, units.payout(1003, 245))  # 24.5735 rounds down


class SettingsTest(unittest.TestCase):
    ENV = {"DATABASE_URL": "postgresql://game:password@localhost/game", "GAME_KEY": "ab" * 32, "BANKROLL": "100000",
           "NAHUBET_URL": "http://api:4000/internal/virtuals/", "NAHUBET_SECRET": "s" * 32}

    def read(self, **changes):
        return Settings.from_env(self.ENV | changes)

    def test_what_is_left_out(self):
        s = self.read(MIN_STAKE="", GAMES="", ALLOWED_ORIGINS="")
        self.assertEqual((100_000_00, 10_00, ()), (s.bankroll, s.min_stake, s.allowed_origins))
        self.assertEqual(("race", "football", "keno", "wheel"), s.games)

    def test_what_is_given(self):
        s = self.read(MIN_STAKE="5", GAMES=" football, race,", ALLOWED_ORIGINS="https://a.example/, https://b.example")
        self.assertEqual((5_00, ("race", "football")), (s.min_stake, s.games))
        self.assertEqual(("https://a.example", "https://b.example"), s.allowed_origins)
        self.assertEqual("http://api:4000/internal/virtuals", s.nahubet_url)
        for secret in ("password", "abab", "ssss"):
            self.assertNotIn(secret, repr(s))

    def test_mistakes_are_named(self):
        for name, value in (("DATABASE_URL", ""), ("GAME_KEY", "ab"), ("NAHUBET_URL", "api:4000"), ("BANKROLL", ""),
                            ("NAHUBET_SECRET", "s" * 31), ("MIN_STAKE", "1,5"), ("MAX_STAKE", "5"), ("GAMES", "poker")):
            with self.assertRaisesRegex(BadSetting, name):
                self.read(**{name: value})


if __name__ == "__main__":
    unittest.main()
