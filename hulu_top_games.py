#!/usr/bin/env python3
"""Rank hulusport.com games by the popularity signals the site exposes.

Hulusport is an Ethiopian operator (/configurations/ says country ETH,
currency ETB) and its big-win players have masked 2519*****NN phone numbers.
Its own popularity data is the best public proxy for which games Ethiopian
players favour. Exact play counts are not public.

Signals and points (see TOP_30_ETHIOPIA.md):
  live big win in /casino-new/top-wins/        +1 per different player (max 5)
  home page "Top Games" strip                   +3
  lobby "Top Hits"                              +3
  lobby "Most Played"                           +3
  lobby "Popular Picks" / "Player Favourites"   +2
  lobby "Worth a Spin" / "More to Explore" /
        "Discover More" (discovery lists)       +1
  lobby "Hulusport Originals" (house promo)     +0
  operator priority `order` 0-10 / 11-50        +2 / +1
Ties: more players with big wins, then more wins, then the strongest list,
then lower `order`, then earlier list position. Players are counted, not
wins, so one heavy player cannot push a game to the top.

Usage:
  python3 hulu_top_games.py --top 30 --samples 20 --interval 30
  python3 hulu_top_games.py --topwins-file wins.json --top 30
"""
import argparse
import json
import re
import time
import urllib.request

BASE = "https://api.hulusport.com/player"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

# Home page "Top Games" strip: hard-coded in assets/CategoryNav-*.js.
HOME_TOP_GAMES = [
    ("hulu-lada", "Hulu Lada"), ("keno-fast-keno", "Fast Keno"),
    ("crash-aviator-spribe-games", "Aviator"), ("slots-multihot5-smartsoft-gaming", "MultiHot5"),
    ("crash-jetx-smartsoft-gaming", "JetX"), ("keno-classic-keno", "Classic Keno"),
    ("crash-chicken-road-2", "Chicken Road 2"), ("slots-crown-coins-tada-gaming", "Crown Coins"),
    ("slots-habeshafortune5-smartsoft-gaming", "Habesha Fortune 5"),
    ("slots-safarisimba-smartsoft-gaming", "Safari Simba"), ("slots-27-eternal-hot", "27 Eternal Hot"),
    ("slot-burning-chilli-x-amusenet", "Burning Chilli X"), ("slots-foxyhot20-smart_soft", "Foxy Hot 20"),
    ("end-2021hitslot-end", "2021 Hit Slot"),
]

LIST_POINTS = {
    "home-top-games": 3, "hulu-special": 3, "most-popular": 3,
    "pragamatic-play": 2, "booming": 2,
    "insa-games": 1, "smartsoft": 1, "atlas-v": 1,
    "hulu-originals": 0,  # the operator's own new games: promotion, not popularity
}
LIST_NAMES = {
    "home-top-games": "Home Top Games", "hulu-special": "Top Hits", "most-popular": "Most Played",
    "pragamatic-play": "Popular Picks", "booming": "Player Favourites",
    "hulu-originals": "Hulusport Originals", "insa-games": "Worth a Spin",
    "smartsoft": "More to Explore", "atlas-v": "Discover More",
}
# Same game listed under two names (provider build vs. "Core Games" build).
ALIASES = {"jetx new": "jetx", "fortune habesha": "5 fortune habesha"}


# The API's provider is often the aggregator ("Core Games"); the real studio is
# in the slug or in descriptions like "RTP: 95% - Keno game by Atlas".
STUDIO_PATTERNS = [
    (r"spribe|^spb-", "Spribe"), (r"smartsoft|smart_soft|^sms-", "SmartSoft"), (r"tada|^tad-", "TaDa"),
    (r"amusenet", "Amusnet"), (r"^end-", "Endorphina"), (r"^pp[cl]-", "Pragmatic Play"),
    (r"booming", "Booming"), (r"^beo-", "Beon Gaming"), (r"^glx-", "Galaxsys"), (r"^waz-", "Wazdan"),
    (r"^hab-", "Habanero"), (r"^amg-", "Amigo Gaming"), (r"^prg-", "Prospect Gaming"),
    (r"^abc-", "AbraCadabra"), (r"^gzx-", "Gamzix"),
]


def studio(e):
    if "hulu-originals" in e["lists"]:
        return "Hulusport (original)"
    m = re.search(r"game by ([A-Z][A-Za-z0-9 ]{1,30})$", e.get("desc") or "")
    if m:
        return m.group(1).strip()
    for slug in sorted(e["slugs"]):
        for pat, name in STUDIO_PATTERNS:
            if re.search(pat, slug):
                return name
    return e["provider"] or ""


def get(path):
    req = urllib.request.Request(BASE + path, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def key(name):
    toks = sorted(re.findall(r"[a-z0-9]+", name.lower().replace(",", "")))
    k = " ".join(toks)
    return ALIASES.get(k, k)


CATEGORY_TYPES = {"Crash Games": "Crash", "Instant wins": "Instant", "Slot": "Slot", "Keno": "Keno",
                  "Roulette": "Roulette", "Mines": "Instant", "Plinko": "Instant", "Virtual": "Virtual"}


def game_type(name, cats=()):
    if cats:
        return CATEGORY_TYPES.get(cats[0], cats[0])
    s = name.lower()
    for pat, t in [(r"aviator|jetx|crash|chicken|aviamaster|spaceman|aero|rocket|fly|flight|taxi|limbo", "Crash"),
                   (r"keno", "Keno"), (r"roulette", "Roulette"), (r"baccarat", "Live table"),
                   (r"lada", "Hulu Original"), (r"\bhilo\b|flip|dice|mines|plinko", "Instant")]:
        if re.search(pat, s):
            return t
    return "Slot"


def sample_top_wins(samples, interval):
    seen = {}
    for i in range(samples):
        for w in get("/casino-new/top-wins/"):
            g = w["game"]
            seen.setdefault((g["slug"], w["player"], w["amount"]),
                            {"slug": g["slug"], "name": g["name"], "provider": g["provider"]["name"],
                             "player": w["player"], "amount": float(w["amount"])})
        if i < samples - 1:
            time.sleep(interval)
    return list(seen.values())


def rank(lobby, catalog_page, wins, top):
    games = {}

    def entry(name, slug=None, provider=None):
        k = key(name)
        e = games.setdefault(k, {"name": name, "slugs": set(), "provider": provider, "lists": {},
                                 "order": 999, "wins": 0, "players": set(), "max_win": 0.0,
                                 "type": None, "desc": ""})
        if slug:
            e["slugs"].add(slug)
            e.setdefault("launch_slug", slug)  # first seen wins: lobby, then catalog
        if provider and not e["provider"]:
            e["provider"] = provider
        return e

    for tag in lobby:
        for pos, g in enumerate(tag.get("games", []), 1):
            if tag["slug"] not in LIST_POINTS:
                continue
            e = entry(g["name"], g["slug"], g["provider"]["name"])
            e["desc"] = e["desc"] or (g.get("description") or "")
            e["lists"].setdefault(tag["slug"], pos)
            e["order"] = min(e["order"], g["order"])
            e["type"] = e["type"] or game_type(g["name"], [c["name"] for c in g["categories"]])
    for g in catalog_page:                       # default sort = operator priority
        if g["order"] < 999:
            e = entry(g["name"], g["slug"], g["provider"]["name"])
            e["desc"] = e["desc"] or (g.get("description") or "")
            e["order"] = min(e["order"], g["order"])
            e["type"] = e["type"] or game_type(g["name"], [c["name"] for c in g["categories"]])
    by_slug = {s: e for e in games.values() for s in e["slugs"]}
    for pos, (slug, name) in enumerate(HOME_TOP_GAMES, 1):
        e = by_slug.get(slug) or entry(name, slug)
        e["lists"].setdefault("home-top-games", pos)
    for w in wins:
        e = by_slug.get(w["slug"]) or entry(w["name"], w["slug"], w["provider"])
        e["wins"] += 1
        e["players"].add(w["player"])
        e["max_win"] = max(e["max_win"], w["amount"])

    for e in games.values():
        pts = min(len(e["players"]), 5) + sum(LIST_POINTS[l] for l in e["lists"])
        pts += 2 if e["order"] <= 10 else 1 if e["order"] <= 50 else 0
        e["score"] = pts
        e["type"] = e["type"] or game_type(e["name"])
        e["studio"] = studio(e)
    ranked = sorted(games.values(), key=lambda e: (
        -e["score"], -len(e["players"]), -e["wins"],
        -max((LIST_POINTS[l] for l in e["lists"]), default=0),
        e["order"], min(e["lists"].values(), default=99)))
    return ranked[:top]


def to_markdown(rows, all_wins, source):
    out = ["| # | Game | Type | Studio | Score | Live big wins | Where the site lists it | Priority |",
           "|---|---|---|---|---|---|---|---|"]
    for i, e in enumerate(rows, 1):
        lists = ", ".join(f"{LIST_NAMES[l]} #{p}" for l, p in sorted(e["lists"].items(), key=lambda kv: -LIST_POINTS[kv[0]]))
        n = len(e["players"])
        wins = (f"{e['wins']} by {n} player{'s' if n != 1 else ''} (max {e['max_win']:,.0f} ETB)"
                if e["wins"] else "0")
        order = "" if e["order"] == 999 else str(e["order"])
        out.append(f"| {i} | {e['name']} | {e['type']} | {e['studio']} | {e['score']} | {wins} | {lists} | {order} |")
    players = len({w["player"] for w in all_wins})
    out.append(f"\nLive big wins: {len(all_wins)} distinct wins by {players} players seen in "
               f"`/casino-new/top-wins/` ({source}).")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=30)
    ap.add_argument("--samples", type=int, default=1)
    ap.add_argument("--interval", type=int, default=30)
    ap.add_argument("--topwins-file", help="reuse wins sampled earlier (JSON list)")
    ap.add_argument("--json", help="also write the ranking as JSON here")
    a = ap.parse_args()
    lobby = get("/casino-new/lobby/?device=mobile")
    catalog = get("/casino-new/games/?device=mobile&limit=100&page=1")["results"]
    wins = json.load(open(a.topwins_file)) if a.topwins_file else sample_top_wins(a.samples, a.interval)
    rows = rank(lobby, catalog, wins, a.top)
    if a.topwins_file:
        source = f"from {a.topwins_file}"
    elif a.samples == 1:
        source = "1 sample"
    else:
        source = f"{a.samples} samples, {a.interval}s apart"
    print(to_markdown(rows, wins, source))
    if a.json:
        for e in rows:
            e["slugs"] = sorted(e["slugs"])
            e["players"] = len(e["players"])  # counts only: no player ids in the output
            e.pop("desc", None)
        json.dump(rows, open(a.json, "w"), indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
