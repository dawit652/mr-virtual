"""A stand-in for Nahubet's server, which the tests can make slow, forgetful or unreachable.

It keeps the players' money in memory and answers the games the way the real one does. GAME_SERVICE.md describes what
the two say to each other. `python -m tests.fake_nahubet PORT` runs one for the load test, where every player is rich.
"""
import asyncio
import base64
import collections
import contextlib
import hashlib
import hmac
import json
import sys
import time
import uuid

SECRET = b"a-secret-that-only-the-tests-know"


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def make_pass(player, secret=SECRET, **claims):
    """What Nahubet gives a player who is signed in there."""
    claims = {"sub": str(player), "aud": "mr-virtual", "exp": int(time.time()) + 600} | claims
    text = ".".join(encode(json.dumps(part).encode()) for part in ({"alg": "HS256", "typ": "JWT"}, claims))
    return f"{text}.{encode(hmac.new(secret, text.encode(), hashlib.sha256).digest())}"


class FakeNahubet:
    def __init__(self, credit=0):
        self.accounts = collections.defaultdict(lambda: [credit, 0])  # player -> [balance, how often it changed]
        self.bets = {}               # id -> what was asked for, its state, and what it paid
        self.moves = set()           # (what, bet) of every change of a balance
        self.excluded = set()        # players who may not bet
        self.tax = 0                 # percent of what a bet wins
        self.troubles = collections.deque()  # what goes wrong with the next requests, or None for nothing
        self.trouble = None          # what goes wrong with every request
        self.asked = collections.Counter()
        self.wrong = []              # requests that the games should never send

    # ---- its rules

    def add_player(self, credit=1000_00):
        player = uuid.uuid4()
        self.accounts[str(player)] = [credit, 1]
        return player

    def balance(self, player):
        return self.accounts[str(player)][0]

    def move(self, what, bet, change):
        assert (what, bet["id"]) not in self.moves, f"{what} {bet['id']} twice"
        self.moves.add((what, bet["id"]))
        account = self.accounts[bet["player"]]
        account[0] += change
        account[1] += 1

    def same(self, bet, known):
        for name in ("player", "stake", "round", "game", "market", "selection"):
            assert bet[name] == known[name], f"{name} of {bet['id']} was {known[name]} and is now {bet[name]}"

    def stakes(self, bet):
        known = self.bets.get(bet["id"])
        if known is None:
            known = self.bets[bet["id"]] = bet | {"state": "open", "refusal": None, "paid": 0}
            if bet["player"] in self.excluded:
                known |= {"state": "refused", "refusal": {"code": "self_excluded", "message": "You excluded yourself."}}
            elif self.accounts[bet["player"]][0] < int(bet["stake"]):
                known |= {"state": "refused", "refusal": {"code": "insufficient_funds", "message": "Add money first."}}
            else:
                self.move("stake", known, -int(bet["stake"]))
        self.same(bet, known)
        if known["state"] == "void" and ("stake", bet["id"]) not in self.moves:
            known = known | {"refusal": {"code": "cancelled", "message": "This bet was cancelled."}}
        balance, moves = self.accounts[bet["player"]]
        return {"id": bet["id"], "refusal": known["refusal"], "balance": str(balance), "moves": str(moves)}

    def results(self, bet):
        known = self.bets.get(bet["id"])
        if known is None and bet["state"] != "void":
            return {"id": bet["id"], "error": "unknown_bet"}
        if known is None or known["state"] == "refused":
            if bet["state"] != "void":
                return {"id": bet["id"], "error": "refused_bet"}
            self.bets[bet["id"]] = known or bet | {"refusal": None, "paid": 0}
            return {"id": bet["id"], "paid": "0", "balance": None, "moves": None}
        self.same(bet, known)
        if known["state"] == "open":
            stake, payout = int(bet["stake"]), int(bet["payout"])
            known |= {"state": bet["state"], "payout": bet["payout"],
                      "paid": payout - (max(0, payout - stake) * self.tax // 100 if bet["state"] == "won" else 0)}
            if known["paid"]:
                self.move("pay", known, known["paid"])
        elif (known["state"], known["payout"]) != (bet["state"], bet["payout"]):
            return {"id": bet["id"], "error": "already_settled"}
        balance, moves = self.accounts[bet["player"]] if known["paid"] else (None, None)
        return {"id": bet["id"], "paid": str(known["paid"]), "balance": balance and str(balance),
                "moves": moves and str(moves)}

    def totals(self, asked):
        bets = [b for b in self.bets.values() if b["round"] == asked["id"] and ("stake", b["id"]) in self.moves]
        return {"id": asked["id"], "bets": len(bets), "stakes": str(sum(int(b["stake"]) for b in bets)),
                "paid": str(sum(b["paid"] for b in bets))}

    # ---- its web server

    async def start(self, port=0):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", port, limit=2 ** 20)
        self.port = self.server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/internal/virtuals"
        return self

    def stop(self):
        self.server.close()

    async def serve(self, reader, writer):
        with contextlib.suppress(OSError, asyncio.IncompleteReadError):
            while True:
                first, *lines = (await reader.readuntil(b"\r\n\r\n")).decode().split("\r\n")
                headers = {k.lower(): v for k, _, v in (line.partition(": ") for line in lines)}
                data = await reader.readexactly(int(headers["content-length"]))
                what = first.split()[1].rpartition("/")[2]
                self.asked[what] += 1
                trouble = self.troubles.popleft() if self.troubles else self.trouble
                if trouble == "unreachable":     # nothing is done, and there is no answer
                    break
                if trouble == "error":
                    status, answer = "500 Internal Server Error", '{"code":"internal"}'
                else:
                    status, answer = "200 OK", self.answer(what, headers, data)
                if trouble == "lost":            # it is done, but the answer never arrives
                    break
                if trouble == "slow":            # the same, and nobody hears that the connection is gone
                    await asyncio.sleep(2)
                if trouble == "nonsense":
                    answer = '{"stakes":[{"id":"?"}],"results":[{"id":"?"}],"totals":[{"id":"?"}]}'
                writer.write(f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
                             f"Content-Length: {len(answer.encode())}\r\n\r\n{answer}".encode())
                await writer.drain()
        writer.close()

    def answer(self, what, headers, data):
        try:
            t, v1 = (part.partition("=")[2] for part in headers["x-virtuals-signature"].split(","))
            assert v1 == hmac.new(SECRET, f"{t}.".encode() + data, hashlib.sha256).hexdigest(), "wrong signature"
            assert abs(time.time() - int(t)) < 300, "old signature"
            items = json.loads(data)[what]
            assert len({item["id"] for item in items}) == len(items), "the same thing twice in one request"
            assert len(items) <= 500, "too many at once"
            return json.dumps({what: [getattr(self, what)(item) for item in items]})
        except Exception as e:
            self.wrong.append(f"{what}: {type(e).__name__}: {e}")
            return "{}"


async def main(port):
    await (await FakeNahubet(credit=1_000_000_000_00).start(port)).server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1])))
