"""Rechecks everything the service has recorded: that the money adds up, that every result is the one that was
promised, that every bet was taken in time, at the published odds, and returned what it should have, and that Nahubet
took and paid the same amounts.
"""
import json

from . import fair
from .nahubet import NoAnswer
from .units import amount, payout

# Each finds rows that shouldn't exist, as (what, detail)
CHECKS = """
SELECT 'house', 'balance is ' || h.balance || ' but the ledger adds up to ' || l.total
FROM house h, (SELECT COALESCE(sum(CASE 'house' WHEN to_account THEN amount WHEN from_account THEN -amount ELSE 0 END),
                               0) AS total FROM ledger) l
WHERE h.balance <> l.total
;
SELECT 'round ' || r.id, 'its pot should hold ' || r.should_hold || ' but holds ' || COALESCE(l.holds, 0)
FROM (SELECT r.id, CASE WHEN r.state IN ('settled', 'refunded') THEN 0
                        ELSE r.reserve + COALESCE(sum(b.stake - COALESCE(b.payout, 0)), 0) END AS should_hold
      FROM rounds r LEFT JOIN bets b ON b.round = r.id AND b.state IN ('open', 'won', 'lost', 'void') GROUP BY r.id) r
LEFT JOIN (SELECT account, sum(amount) AS holds
           FROM (SELECT to_account AS account, amount FROM ledger UNION ALL SELECT from_account, -amount FROM ledger) a
           WHERE account LIKE 'round:%' GROUP BY account) l ON l.account = 'round:' || r.id
WHERE r.should_hold <> COALESCE(l.holds, 0)
;
SELECT 'round ' || r.id, 'can still promise ' || COALESCE(p.room, 0) || ' but that should be ' || COALESCE(r.room, 0)
FROM (SELECT r.id, CASE WHEN NOT r.shares THEN r.reserve - COALESCE(sum(b.max_payout - b.stake), 0) END AS room
      FROM rounds r LEFT JOIN bets b ON b.round = r.id AND b.state IN ('pending', 'open')
      WHERE r.state = 'undrawn' GROUP BY r.id) r
LEFT JOIN pots p ON p.round = r.id
WHERE p.room IS DISTINCT FROM r.room
;
SELECT 'bet ' || b.id, 'is ' || b.state || ', which is not what the ledger says about its stake'
FROM bets b LEFT JOIN ledger l ON l.kind = 'bet' AND l.ref = b.id::text
WHERE CASE WHEN b.state IN ('pending', 'refused', 'cancelled') THEN l.id IS NOT NULL
           ELSE (l.from_account, l.to_account, l.amount)
                IS DISTINCT FROM ('player:' || b.player, 'round:' || b.round, b.stake) END
;
SELECT 'bet ' || b.id, 'is ' || b.state || ', which is not what the ledger says about its win or refund'
FROM bets b LEFT JOIN ledger l ON l.kind = CASE b.state WHEN 'void' THEN 'refund' ELSE 'win' END AND l.ref = b.id::text
WHERE CASE WHEN COALESCE(b.payout, 0) = 0 THEN l.id IS NOT NULL
           ELSE (l.from_account, l.to_account, l.amount)
                IS DISTINCT FROM ('round:' || b.round, 'player:' || b.player, b.payout) END
;
SELECT 'ledger row ' || l.id, 'is for ' || l.kind || ' ' || l.ref || ', which does not exist'
FROM ledger l
WHERE NOT CASE WHEN l.kind = 'bankroll' THEN true
               WHEN l.kind IN ('reserve', 'release') THEN EXISTS (SELECT 1 FROM rounds r WHERE r.id = l.ref)
               ELSE EXISTS (SELECT 1 FROM bets b WHERE b.id::text = l.ref) END
;
SELECT 'bet ' || b.id, 'was placed at ' || b.placed_at || ', outside its round''s betting time'
FROM bets b LEFT JOIN rounds r ON r.id = b.round
WHERE r.id IS NULL OR b.placed_at < r.opens_at OR b.placed_at >= r.closes_at
;
SELECT 'round ' || r.id, 'is ' || r.state || ' but still has open bets'
FROM rounds r WHERE r.state IN ('settled', 'refunded') AND EXISTS (
  SELECT 1 FROM bets b WHERE b.round = r.id AND b.state IN ('pending', 'open'))
;
SELECT 'bet ' || b.id, 'of player ' || b.player || ' was never confirmed by Nahubet, which was told that it is '
       || b.state || ' and returns ' || b.payout
FROM bets b JOIN rounds r ON r.id = b.round
WHERE r.state IN ('settled', 'refunded') AND b.paid IS NULL AND b.payout IS NOT NULL
;
SELECT 'bet ' || b.id, 'is ' || b.state || ' and returns ' || b.payout || ' but Nahubet paid ' || b.paid
FROM bets b
WHERE NOT CASE b.state WHEN 'cancelled' THEN b.paid IN (0, b.stake)
                       WHEN 'won' THEN b.paid BETWEEN 1 AND b.payout  -- less the tax
                       ELSE b.paid = b.payout END
"""

# What a finished round took from the players' balances and put back
TOTALS = """
SELECT r.id, count(b.id) AS bets, COALESCE(sum(b.stake), 0)::bigint AS stakes,
       COALESCE(sum(b.paid), 0)::bigint AS paid
FROM rounds r LEFT JOIN bets b ON b.round = r.id AND (b.state IN ('won', 'lost', 'void') OR b.paid > 0)
WHERE r.state IN ('settled', 'refunded') GROUP BY r.id ORDER BY r.id
"""


def check_round(r, seed, game):
    if fair.sha256(fair.document(r, seed)) != r["commitment"]:
        if r["state"] not in ("void", "refunded"):
            yield f"round {r['id']}: does not match its commitment"
    elif r["outcome"] and (r["seed"], json.loads(r["outcome"])) != (
            seed, game.draw(json.loads(r["setup"]), fair.Draw(seed, r["id"]))):
        yield f"round {r['id']}: the result is not the one its seed gives"


def check_cut(r, bets, game):
    """(how the wins of a round that share its prize money have to be cut, or None; what is wrong with what the round
    says about it)"""
    if not (r["shares"] and r["outcome"]):
        return None, []
    outcome, played = json.loads(r["outcome"]), [b for b in bets if b["state"] in ("open", "won", "lost")]
    wins = sum(payout(b["stake"], json.loads(b["terms"]).get(game.tier(b["market"], b["selection"], outcome), 0))
               for b in played)
    there = r["reserve"] + sum(b["stake"] for b in played)
    cut = {"from": wins, "to": there} if wins > there else None
    if r["state"] == "settled" and json.loads(r["cut"] or "null") != cut:
        return cut, [f"round {r['id']}: says about cut wins {r['cut']}, but should say {cut}"]
    return cut, []


def check_bet(b, r, game, cut):
    terms = json.loads(b["terms"])
    if (b["selection"], terms) != game.terms(json.loads(r["odds"]), b["market"], b["selection"]):
        yield f"bet {b['id']}: was not taken at the published odds"
    if b["max_payout"] != payout(b["stake"], max(terms.values())):
        yield f"bet {b['id']}: has the wrong highest payout"
    if b["state"] in ("pending", "open", "refused"):
        return
    right = "void", b["stake"]
    if b["state"] == "cancelled":
        right = "cancelled", 0
    elif r["outcome"]:
        returns = payout(b["stake"], terms.get(game.tier(b["market"], b["selection"], json.loads(r["outcome"])), 0))
        if cut:
            returns = returns * cut["to"] // cut["from"]
        right = "won" if returns else "lost", returns
    if (b["state"], b["payout"]) != right:
        yield f"bet {b['id']}: is {b['state']} with {b['payout']}, but should be {right[0]} with {right[1]}"


async def compare(db, nahubet):
    """What Nahubet has recorded for the finished rounds, against what is recorded here."""
    rounds = await db.fetch(TOTALS)
    for i in range(0, len(rounds), 500):
        try:
            theirs = await nahubet.totals([r["id"] for r in rounds[i:i + 500]])
        except NoAnswer as e:
            yield f"Nahubet's own records could not be checked. {e}"
            return
        for r in rounds[i:i + 500]:
            ours = {name: r[name] for name in ("bets", "stakes", "paid")}
            nahubets = {name: int(theirs.get(r["id"], {}).get(name, 0)) for name in ours}
            if ours != nahubets:
                yield f"round {r['id']}: here it has {ours}, but at Nahubet {nahubets}"


async def audit(db, key, games, nahubet):
    """Returns (a summary, a list of problems). Run it in a repeatable-read transaction, so that everything is
    from the same moment and the service can keep running."""
    games = {g.id: g for g in games}
    problems = []
    for check in CHECKS.split(";"):
        problems += [f"{what}: {detail}" for what, detail in await db.fetch(check)]

    rounds = count = 0
    async for r in db.cursor("SELECT * FROM rounds", prefetch=100):
        rounds += 1
        game, bets = games[r["game"]], await db.fetch("SELECT * FROM bets WHERE round = $1", r["id"])
        problems += check_round(r, fair.make_seed(key, r["id"], r["nonce"]), game)
        cut, wrong = check_cut(r, bets, game)
        problems += wrong
        for b in bets:
            count += 1
            problems += check_bet(b, r, game, cut)
    problems += [problem async for problem in compare(db, nahubet)]

    totals = await db.fetchrow(
        "SELECT (SELECT count(*) FROM ledger) AS moves, count(DISTINCT player) AS players, "
        "COALESCE(sum(stake), 0)::bigint AS staked, COALESCE(sum(payout), 0)::bigint AS returned, "
        "COALESCE(sum(paid), 0)::bigint AS paid FROM bets WHERE state IN ('open', 'won', 'lost', 'void')")
    return (f"Checked {rounds} rounds, {count} bets and {totals['moves']} movements of money.\n"
            f"{totals['players']} players staked {amount(totals['staked'])}. Their bets returned "
            f"{amount(totals['returned'])}, of which Nahubet paid out {amount(totals['paid'])}."), problems
