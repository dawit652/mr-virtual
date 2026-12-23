"""What the games and Nahubet's own server say to each other.

Nahubet signs its players in: a player's page gets a pass from Nahubet, and shows it to the games. And Nahubet keeps
the players' money: the games ask it to take each stake, and to put back what each bet returned.

Both are signed with a secret that only the two servers know.
"""
import base64
import hashlib
import hmac
import json
import time
import uuid

import httpx

AUDIENCE = "mr-virtual"
PATIENCE = 4  # seconds to wait for an answer. The clock and the cashier must not lose their locks meanwhile


class NoAnswer(Exception):
    """Nahubet didn't give a clear answer, so whether it did what was asked is unknown. Asking again is always safe: it
    knows every bet by its id, and does nothing twice."""


def sign(secret, text):
    return hmac.new(secret, text, hashlib.sha256)


def read_pass(secret, text):
    """The id of the player a pass is for, or None if Nahubet didn't sign it or it has run out.

    A pass is a JSON Web Token (HS256) that says who it is for (sub), what it is good for (aud) and until when (exp).
    """
    body, _, signature = text.rpartition(".")
    right = base64.urlsafe_b64encode(sign(secret, body.encode()).digest()).rstrip(b"=")
    if not hmac.compare_digest(right, signature.encode()):
        return None
    claims = body.partition(".")[2]
    claims = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))
    if claims.get("aud") != AUDIENCE or claims.get("exp", 0) <= time.time():
        return None
    return uuid.UUID(claims["sub"])


class Nahubet:
    def __init__(self, url, secret, patience=PATIENCE):
        self.secret = secret
        self.http = httpx.AsyncClient(base_url=url, timeout=httpx.Timeout(patience, connect=2), trust_env=False,
                                      limits=httpx.Limits(max_keepalive_connections=20, keepalive_expiry=60))

    async def close(self):
        await self.http.aclose()

    async def ask(self, what, items, needed):
        """Nahubet's answer about each item, by its id. Each has to say what is `needed`."""
        data = json.dumps({what: items}, separators=(",", ":")).encode()
        for last_try in (False, True):
            now = str(int(time.time()))
            signature = f"t={now},v1={sign(self.secret, now.encode() + b'.' + data).hexdigest()}"
            try:
                r = await self.http.post(what, content=data, headers={"Content-Type": "application/json",
                                                                      "X-Virtuals-Signature": signature})
                if r.status_code != 200:
                    raise NoAnswer(f"Nahubet answered {r.status_code}: {r.text[:200]}")
                answers = {answer["id"]: answer for answer in r.json()[what]}
                if not all(needed(answer) for answer in answers.values()):
                    raise ValueError(r.text[:200])
                return answers
            except httpx.TimeoutException as e:  # it may be very busy, so it isn't asked again right away
                raise NoAnswer(f"Nahubet didn't answer in time ({type(e).__name__})") from None
            except httpx.TransportError as e:    # mostly a connection that was closed while nobody used it
                if last_try:
                    raise NoAnswer(f"Nahubet can't be reached ({type(e).__name__}: {e})") from None
            except (ValueError, KeyError, TypeError) as e:
                raise NoAnswer(f"Nahubet's answer makes no sense ({type(e).__name__}: {e})") from None

    @staticmethod
    def about(bet):
        return {"id": str(bet["id"]), "player": str(bet["player"]), "stake": str(bet["stake"]),
                "game": bet["round"].rpartition("-")[0], "round": bet["round"], "market": bet["market"],
                "selection": bet["selection"]}

    async def take_stakes(self, bets):
        """Asks Nahubet to take these bets' stakes. For each bet it says why it refused ("refusal"), or else what the
        player's balance is now. Whether it refused a bet is always the same, however often it is asked."""
        return await self.ask("stakes", [self.about(b) for b in bets], lambda answer: (
            "balance" in answer if answer["refusal"] is None else {"code", "message"} <= answer["refusal"].keys()))

    async def pay(self, bets):
        """Tells Nahubet how these bets ended, and it pays the players. A bet that was cancelled counts as void there:
        its stake goes back if it was ever taken, and can't be taken any more. For each bet it says what it paid, or
        what is wrong ("error")."""
        return await self.ask("results", [
            {**self.about(b), "state": "void", "payout": str(b["stake"])} if b["state"] == "cancelled" else
            {**self.about(b), "state": b["state"], "payout": str(b["payout"])} for b in bets],
            lambda answer: "error" in answer or int(answer["paid"]) >= 0)

    async def totals(self, rounds):
        """What Nahubet has recorded for these rounds, for the audit: the number of bets whose stakes it took, the sum
        of those stakes, and what it paid."""
        return await self.ask("totals", [{"id": r} for r in rounds], lambda answer: "paid" in answer)
