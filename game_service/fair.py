"""Results that are fixed before anyone bets and can be checked by anyone afterwards.

A round is published together with its commitment: the SHA-256 of a document holding the round's times,
its odds and a secret seed. The result follows from the seed and the published setup, never from the bets.
Once betting is over the document is published too, so anyone can hash it and redo the draw. The steps
are written out in GAME_SERVICE.md.
"""
import hashlib
import hmac
import json

from .units import iso


def canonical(value):
    """value as JSON text that always comes out the same: sorted keys, no spaces, ASCII only."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def sha256(text):
    return hashlib.sha256(text.encode()).hexdigest()


def make_seed(key, round_id, nonce):
    """The round's secret seed, as hex.

    It is worked out when needed and only stored once the round is drawn. That takes the key, which is
    kept outside the database, so a copy of the database doesn't give away upcoming results.
    """
    return hmac.new(key, f"{round_id}|{nonce}".encode(), hashlib.sha256).hexdigest()


def document(round_, seed):
    """The exact text a round's commitment is the SHA-256 of. round_ is a row of the rounds table."""
    return canonical({
        "round": round_["id"], "opens_at": iso(round_["opens_at"]), "closes_at": iso(round_["closes_at"]),
        "settles_at": iso(round_["settles_at"]), "setup": json.loads(round_["setup"]),
        "odds": json.loads(round_["odds"]), "seed": seed,
    })


class Draw:
    """Random whole numbers made from a round's seed: the same seed always gives the same numbers.

    HMAC-SHA256(seed, "<round id>|0"), then "|1" and so on, are cut into 8-byte big-endian numbers.
    """

    def __init__(self, seed, round_id):
        self.seed, self.round_id = bytes.fromhex(seed), round_id
        self.block, self.numbers = 0, []

    def _next(self):
        if not self.numbers:
            digest = hmac.new(self.seed, f"{self.round_id}|{self.block}".encode(), hashlib.sha256).digest()
            self.numbers = [int.from_bytes(digest[i:i + 8], "big") for i in range(0, 32, 8)]
            self.block += 1
        return self.numbers.pop(0)

    def below(self, n):
        """0 to n-1, all equally likely. Numbers from the uneven tail of the 64-bit range are skipped:
        keeping them would make the low results slightly more likely."""
        limit = 2 ** 64 - 2 ** 64 % n
        while True:
            x = self._next()
            if x < limit:
                return x % n

    def weighted(self, weights):
        """An index into weights, each as likely as its share of the total."""
        x = self.below(sum(weights))
        for i, weight in enumerate(weights):
            if x < weight:
                return i
            x -= weight
