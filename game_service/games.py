"""The games: how each round is set up, its odds, its result, and which bets win.

A game never sees the bets, the players or the clock. The engine asks it for:

  setup(rand)                      what differs from round to round (the runners, the teams) and the chances
  odds(setup)                      the odds of everything that can be bet on, in hundredths
  terms(odds, market, selection)   one bet's selection, tidied up, and its odds: {tier: odds}
  draw(setup, draw)                the result
  tier(market, selection, outcome) which of the bet's tiers the result hits, if any

Most bets have one tier, "win". A keno bet has one per number of hits that pays.
"""
from fractions import Fraction
from itertools import permutations
from math import exp, factorial

MAX_ODDS = 1000_00  # longer shots than this aren't offered (keno has its own paytable)


class BadSelection(ValueError):
    """Nothing like that can be bet on. The message is for the player."""


def price(chance, returned):
    """The odds, rounded down, that pay back the share `returned` of the stakes on average.
    None if they would be no more than the stake, or longer than MAX_ODDS."""
    odds = int(returned * 100 / chance) if chance else 0
    return odds if 100 < odds <= MAX_ODDS else None


class Game:
    """Rounds follow each other without a gap: `betting` seconds to bet, then `show` seconds to show the
    result before the bets are paid."""

    id = name = ""
    markets = {}    # market -> what a bet on it says
    shares = False  # whether a round's wins are paid from one sum, which they share if it isn't enough (see Keno)

    def __init__(self, betting, show):
        self.betting, self.show = betting * 1000, show * 1000

    @property
    def period(self):
        return self.betting + self.show

    def check_market(self, market):
        if market not in self.markets:
            raise BadSelection(f"{self.name} has no market {market!r}. Choose from: {', '.join(self.markets)}.")


class FixedOdds(Game):
    """A game whose possible results can all be listed.

    A selection's chance is the sum of the chances of the results that wins() accepts, and wins() also
    settles the bet, so the odds and the payouts can't follow different rules.
    """

    returned = Fraction(95, 100)

    def results(self, setup):
        """Every (outcome, exact chance)."""
        raise NotImplementedError

    def selections(self, setup):
        """{market: [selection, ...]}"""
        raise NotImplementedError

    def wins(self, market, selection, outcome):
        raise NotImplementedError

    def chances(self, setup):
        results = list(self.results(setup))
        return {market: {s: sum(p for outcome, p in results if self.wins(market, s, outcome)) for s in selections}
                for market, selections in self.selections(setup).items()}

    def odds(self, setup):
        priced = {market: {s: price(chance, self.returned) for s, chance in chances.items()}
                  for market, chances in self.chances(setup).items()}
        return {market: {s: odds for s, odds in selections.items() if odds} for market, selections in priced.items()}

    def terms(self, odds, market, selection):
        self.check_market(market)
        if selection not in odds[market]:
            raise BadSelection(f"{selection!r} isn't offered in the {market} market of this round.")
        return selection, {"win": odds[market][selection]}

    def tier(self, market, selection, outcome):
        return "win" if self.wins(market, selection, outcome) else None


class Race(FixedOdds):
    """Eight runners. First place goes to a runner with a chance equal to its share of the weights, then
    second place among the rest in the same way, and so on."""

    id, name = "race", "Camel Race"
    markets = {"win": "This runner finishes first", "place": "This runner finishes in the first three",
               "forecast": "These two finish first and second, in this order, like 3-5"}
    RUNNERS = 8
    NAMES = ("Salt Road", "Amber Dune", "Quick Shadow", "Morning Drum", "Blue Lantern", "Long Stride",
             "Silver Bell", "Old Compass", "Red Kettle", "Night Caravan", "Tall Story", "Paper Kite",
             "Loud Thunder", "Sweet Tea", "Lost Sandal", "Seven Wells")

    def setup(self, rand):
        return {"runners": [{"number": i, "name": name, "weight": rand.randint(4, 30)}
                            for i, name in enumerate(rand.sample(self.NAMES, self.RUNNERS), 1)]}

    def results(self, setup):
        weight = {r["number"]: r["weight"] for r in setup["runners"]}
        total = sum(weight.values())
        for a, b, c in permutations(weight, 3):  # no bet depends on the places after third
            yield {"order": [a, b, c]}, (Fraction(weight[a], total) * Fraction(weight[b], total - weight[a])
                                         * Fraction(weight[c], total - weight[a] - weight[b]))

    def selections(self, setup):
        runners = [str(r["number"]) for r in setup["runners"]]
        return {"win": runners, "place": runners, "forecast": [f"{a}-{b}" for a, b in permutations(runners, 2)]}

    def wins(self, market, selection, outcome):
        first, second, third = map(str, outcome["order"][:3])
        if market == "win":
            return selection == first
        if market == "place":
            return selection in (first, second, third)
        return selection == f"{first}-{second}"

    def draw(self, setup, draw):
        runners, order = list(setup["runners"]), []
        while runners:
            order.append(runners.pop(draw.weighted([r["weight"] for r in runners]))["number"])
        return {"order": order}


class Football(FixedOdds):
    """One match. Each team's goals are drawn on their own: goals[n] is the weight of scoring n."""

    id, name = "football", "Football Match"
    markets = {"result": "The match ends this way: home, draw or away",
               "goals": "The teams score over or under 2.5 goals together",
               "both_score": "Both teams score: yes or no", "score": "The match ends with this score, like 2-1"}
    MAX_GOALS = 6
    TEAMS = ("Amberton", "Kettle Bay", "Marrow Hill", "Eastfold", "Juniper Park", "Tallow Green", "Quarry Lane",
             "Lantern Cross", "Copper Ridge", "Old Harbour", "Windmill Town", "Ferry Point")

    def setup(self, rand):
        home, away = rand.sample(self.TEAMS, 2)
        return {"home": {"team": home, "goals": self.weights(rand.uniform(0.8, 2.4))},
                "away": {"team": away, "goals": self.weights(rand.uniform(0.5, 2.0))}}

    def weights(self, average):
        """Poisson chances of 0 to MAX_GOALS goals, as whole numbers so that the draw is exact."""
        return [round(1_000_000 * exp(-average) * average ** n / factorial(n)) for n in range(self.MAX_GOALS + 1)]

    def results(self, setup):
        home, away = setup["home"]["goals"], setup["away"]["goals"]
        for h, home_weight in enumerate(home):
            for a, away_weight in enumerate(away):
                yield {"home": h, "away": a}, Fraction(home_weight, sum(home)) * Fraction(away_weight, sum(away))

    def selections(self, setup):
        goals = range(self.MAX_GOALS + 1)
        return {"result": ["home", "draw", "away"], "goals": ["over", "under"], "both_score": ["yes", "no"],
                "score": [f"{h}-{a}" for h in goals for a in goals]}

    def wins(self, market, selection, outcome):
        home, away = outcome["home"], outcome["away"]
        if market == "result":
            return selection == ("home" if home > away else "away" if away > home else "draw")
        if market == "goals":
            return selection == ("over" if home + away > 2.5 else "under")
        if market == "both_score":
            return selection == ("yes" if home and away else "no")
        return selection == f"{home}-{away}"

    def draw(self, setup, draw):
        return {"home": draw.weighted(setup["home"]["goals"]), "away": draw.weighted(setup["away"]["goals"])}


class Wheel(FixedOdds):
    """One number from 0 to 36, all equally likely. Zero only pays bets on the number 0."""

    id, name = "wheel", "Number Wheel"
    markets = {"number": "This number, 0 to 36", "colour": "red or black", "parity": "odd or even",
               "half": "low (1 to 18) or high (19 to 36)", "dozen": "1 (1 to 12), 2 (13 to 24) or 3 (25 to 36)"}
    returned = Fraction(36, 37)
    RED = {1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36}

    def setup(self, rand):
        return {}

    def outcome(self, n):
        return {"number": n, "colour": "green" if n == 0 else "red" if n in self.RED else "black"}

    def results(self, setup):
        return [(self.outcome(n), Fraction(1, 37)) for n in range(37)]

    def selections(self, setup):
        return {"number": [str(n) for n in range(37)], "colour": ["red", "black"], "parity": ["odd", "even"],
                "half": ["low", "high"], "dozen": ["1", "2", "3"]}

    def wins(self, market, selection, outcome):
        n = outcome["number"]
        if market == "number":
            return selection == str(n)
        if n == 0:
            return False
        return selection == {"colour": outcome["colour"], "parity": "odd" if n % 2 else "even",
                             "half": "low" if n <= 18 else "high", "dozen": str((n + 11) // 12)}[market]

    def draw(self, setup, draw):
        return self.outcome(draw.below(37))


class Keno(Game):
    """Twenty different numbers from 1 to 80 are drawn. A bet picks 1 to 10 and is paid by how many it hits.

    The best results are so rare and pay so much that no house could keep every bet's best win aside. So the wins of a
    round are paid from its prize money: what the house set aside for the round, and everything staked on it. If the
    wins ever come to more than that, each is cut by the same share.
    """

    id, name, shares = "keno", "Keno", True
    markets = {"picks": "1 to 10 different numbers from 1 to 80, like 3,14,15"}
    # picks -> {hits: odds}. Each line pays back between 92% and 95% on average.
    PAYTABLE = {
        "1": {"1": 3_75},
        "2": {"2": 15_50},
        "3": {"2": 2_00, "3": 47_00},
        "4": {"2": 1_00, "3": 5_00, "4": 165_00},
        "5": {"3": 2_00, "4": 20_00, "5": 800_00},
        "6": {"3": 1_00, "4": 7_00, "5": 90_00, "6": 2500_00},
        "7": {"3": 1_00, "4": 2_00, "5": 20_00, "6": 400_00, "7": 8000_00},
        "8": {"4": 2_00, "5": 12_00, "6": 80_00, "7": 2000_00, "8": 10000_00},
        "9": {"4": 1_00, "5": 6_00, "6": 40_00, "7": 380_00, "8": 5000_00, "9": 10000_00},
        "10": {"5": 3_00, "6": 20_00, "7": 180_00, "8": 1700_00, "9": 5000_00, "10": 10000_00},
    }

    def setup(self, rand):
        return {}

    def odds(self, setup):
        return {"picks": self.PAYTABLE}

    def terms(self, odds, market, selection):
        self.check_market(market)
        parts = selection.split(",")
        numbers = {int(p) for p in parts if len(p) <= 2 and p.isascii() and p.isdigit() and 1 <= int(p) <= 80}
        if len(numbers) != len(parts) or len(parts) > 10:
            raise BadSelection("Pick 1 to 10 different numbers from 1 to 80, like 3,14,15.")
        return ",".join(map(str, sorted(numbers))), odds["picks"][str(len(numbers))]

    def tier(self, market, selection, outcome):
        return str(len(set(map(int, selection.split(","))) & set(outcome["numbers"])))

    def draw(self, setup, draw):
        left = list(range(1, 81))
        return {"numbers": [left.pop(draw.below(len(left))) for _ in range(20)]}


def all_games():
    """Every game with its normal timing: seconds to bet, seconds to show the result."""
    return [Race(40, 20), Football(45, 30), Keno(45, 15), Wheel(30, 15)]
