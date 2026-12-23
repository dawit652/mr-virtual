"""How rounds and bets look to the players."""
import json

from . import fair
from .units import amount, iso


def dumps(value):
    return json.dumps(value, separators=(",", ":"))


def phase(r, now):
    """upcoming -> open -> closed -> settled. The outcome appears a moment after a round closes.
    void: the round could not be drawn, and its bets are refunded."""
    if r["state"] == "undrawn":
        return "upcoming" if now < r["opens_at"] else "open" if now < r["closes_at"] else "closed"
    return {"drawn": "closed", "settled": "settled"}.get(r["state"], "void")


def show_odds(odds):
    """The same structure with each number of hundredths as text: 420 -> '4.20'."""
    return {k: show_odds(v) for k, v in odds.items()} if isinstance(odds, dict) else amount(odds)


def show_cut(r):
    """What the round's wins came to and what they were cut to, if there wasn't enough prize money for all of them."""
    return {k: amount(v) for k, v in json.loads(r["cut"]).items()} if r["cut"] else None


def show_round(r, now):
    """prize_money is for games whose wins share it. What is staked on the round comes on top."""
    drawn = r["outcome"] is not None
    return {"id": r["id"], "game": r["game"], "phase": phase(r, now), "opens_at": iso(r["opens_at"]),
            "closes_at": iso(r["closes_at"]), "settles_at": iso(r["settles_at"]), "setup": json.loads(r["setup"]),
            "odds": show_odds(json.loads(r["odds"])), "commitment": r["commitment"],
            "prize_money": amount(r["reserve"]) if r["shares"] else None,
            "outcome": json.loads(r["outcome"]) if drawn else None, "wins_cut": show_cut(r),
            "document": fair.document(r, r["seed"]) if drawn else None}


def show_change(r, now):
    """What is new about a round that was already shown in full."""
    change = {"id": r["id"], "game": r["game"], "phase": phase(r, now)}
    if r["outcome"]:
        change["outcome"] = json.loads(r["outcome"])
    if r["cut"]:
        change["wins_cut"] = show_cut(r)
    return change


def show_bet(b):
    """payout is what the round gives for the bet, and paid what has reached the player's balance, after tax. Both are
    None until that has happened."""
    terms = json.loads(b["terms"])
    return {"id": str(b["id"]), "round": b["round"], "market": b["market"], "selection": b["selection"],
            "odds": show_odds(terms.get("win", terms)), "stake": amount(b["stake"]),
            "max_payout": amount(b["max_payout"]), "placed_at": iso(b["placed_at"]), "state": b["state"],
            "payout": None if b["payout"] is None else amount(b["payout"]),
            "paid": None if b["paid"] is None else amount(b["paid"]),
            "settled_at": b["settled_at"] and iso(b["settled_at"])}


def show_balance(said):
    """What Nahubet said the balance became, and a number that goes up with every change of it: of two answers, the
    one with the higher number is the newer. None when nothing new is known."""
    if not said or said["balance"] is None:
        return {"balance": None, "moves": None}
    return {"balance": amount(int(said["balance"])), "moves": int(said["moves"])}
