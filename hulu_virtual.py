#!/usr/bin/env python3
"""Small client for the hulusport.com virtual-games (casino-new) API.

Endpoints were found by reading the site's JS bundle (assets/index-*.js).
See ENDPOINTS.md for the full list.

Usage:
  python3 hulu_virtual.py category          # games in the "Virtual" category
  python3 hulu_virtual.py providers         # all game providers
  python3 hulu_virtual.py lobby             # lobby tags (Golden Race tag = "v")
  python3 hulu_virtual.py search virtual    # keyword search
  python3 hulu_virtual.py provider kiron_lite
  python3 hulu_virtual.py all > all.json    # every game (~158 pages of 100)
  HULU_TOKEN=... python3 hulu_virtual.py launch 10111-goldenrace
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request

BASE = "https://api.hulusport.com/player"
VIRTUAL_CATEGORY_ID = "8f0f1402-dae5-4201-8c3a-e70d66318728"
HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json",
    "Origin": "https://hulusport.com",
    "Referer": "https://hulusport.com/",
}


def get(path, params=None, token=None):
    url = f"{BASE}{path}"
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    headers = dict(HEADERS)
    if token:
        headers["Authorization"] = f"Token {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def games(device="mobile", limit=100, page=1, **filters):
    """GET /casino-new/games/  filters: keyword, provider, category (id!), tag_slugs."""
    return get("/casino-new/games/", {"device": device, "limit": limit, "page": page, **filters})


def all_games(device="mobile", **filters):
    out, page = [], 1
    while True:
        d = games(device=device, page=page, **filters)
        out += d["results"]
        if not d.get("next"):
            return out
        page += 1
        time.sleep(0.3)


def lobby(device="mobile"):
    return get("/casino-new/lobby/", {"device": device})


def providers():
    return get("/casino-new/providers/")


def top_wins():
    return get("/casino-new/top-wins/")


def launch(slug, token, device="mobile"):
    """GET /casino-new/game/<slug>/detail/  -> {"launcher_url": ...}. Needs a logged-in token."""
    return get(f"/casino-new/game/{slug}/detail/", {"mode": "real", "device": device}, token=token)


def _brief(gs):
    return [{"slug": g["slug"], "game_id": g["game_id"], "name": g["name"],
             "provider": g["provider"]["slug"]} for g in gs]


def main(argv):
    if not argv:
        print(__doc__)
        return
    cmd, args = argv[0], argv[1:]
    if cmd == "category":
        res = _brief(all_games(category=VIRTUAL_CATEGORY_ID))
    elif cmd == "providers":
        res = [{"slug": p["slug"], "name": p["name"]} for p in providers()]
    elif cmd == "lobby":
        res = [{"slug": t["slug"], "name": t["name"], "games": len(t.get("games", []))} for t in lobby()]
    elif cmd == "search":
        res = _brief(all_games(keyword=args[0]))
    elif cmd == "provider":
        res = _brief(all_games(provider=args[0]))
    elif cmd == "all":
        res = all_games()
    elif cmd == "topwins":
        res = top_wins()
    elif cmd == "launch":
        token = os.environ.get("HULU_TOKEN")
        if not token:
            sys.exit("Set HULU_TOKEN to your own logged-in API token.")
        res = launch(args[0], token)
    else:
        sys.exit(f"unknown command: {cmd}")
    json.dump(res, sys.stdout, indent=1, ensure_ascii=False)
    print()


if __name__ == "__main__":
    main(sys.argv[1:])
