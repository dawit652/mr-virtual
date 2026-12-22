#!/usr/bin/env python3
"""Save info, logos and (optionally) launcher URLs for the games in data/virtual_games.csv.

Usage:
  python3 fetch_games.py info        # data/games.json: full API record per game
  python3 fetch_games.py logos       # data/logos/<slug>.<ext>
  HULU_TOKEN=... python3 fetch_games.py launch   # data/launchers.json (links expire)
"""
import csv
import json
import mimetypes
import os
import sys
import time
import urllib.request

import hulu_virtual as hv

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
CSV_PATH = os.path.join(DATA, "virtual_games.csv")


def csv_games():
    with open(CSV_PATH, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def save_json(name, obj):
    with open(os.path.join(DATA, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
        f.write("\n")


def info():
    """The catalog has no public per-game endpoint, so walk every page and keep our slugs."""
    wanted = {g["slug"] for g in csv_games()}
    found = {g["slug"]: g for g in hv.all_games() if g["slug"] in wanted}
    save_json("games.json", [found[s] for s in sorted(found)])
    missing = sorted(wanted - found.keys())
    print(f"games.json: {len(found)} games, {len(missing)} no longer in the catalog")
    for s in missing:
        print("  missing:", s)


def logos():
    out = os.path.join(DATA, "logos")
    os.makedirs(out, exist_ok=True)
    ok = 0
    for g in csv_games():
        req = urllib.request.Request(g["logo"], headers={"User-Agent": hv.HEADERS["User-Agent"]})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read()
                ctype = r.headers.get_content_type()
        except Exception as e:
            print(f"  {g['slug']}: {e}")
            continue
        ext = mimetypes.guess_extension(ctype) or os.path.splitext(g["logo"].split("?")[0])[1] or ".img"
        ext = {".jpe": ".jpg"}.get(ext, ext)
        with open(os.path.join(out, g["slug"] + ext), "wb") as f:
            f.write(body)
        ok += 1
        time.sleep(0.1)
    print(f"logos: {ok} saved to {out}")


def launch():
    token = os.environ.get("HULU_TOKEN")
    if not token:
        sys.exit("Set HULU_TOKEN to your own logged-in API token.")
    res = {}
    for g in csv_games():
        try:
            res[g["slug"]] = hv.launch(g["slug"], token).get("launcher_url")
        except Exception as e:
            res[g["slug"]] = None
            print(f"  {g['slug']}: {e}")
        time.sleep(0.3)
    save_json("launchers.json", res)
    print(f"launchers.json: {sum(1 for v in res.values() if v)} of {len(res)} links")


if __name__ == "__main__":
    cmds = {"info": info, "logos": logos, "launch": launch}
    if len(sys.argv) != 2 or sys.argv[1] not in cmds:
        sys.exit(__doc__)
    cmds[sys.argv[1]]()
