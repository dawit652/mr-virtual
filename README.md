# mr-virtual

Notes and tools for the games on hulusport.com, and a game server of its own for Nahubet.

| File | What it is |
|---|---|
| [`ENDPOINTS.md`](ENDPOINTS.md) | The site's API endpoints for games and sports |
| [`VIRTUAL_GAMES.md`](VIRTUAL_GAMES.md), [`data/virtual_games.csv`](data/virtual_games.csv) | The 226 virtual games |
| [`data/working_games.csv`](data/working_games.csv), [`data/working_games.json`](data/working_games.json) | The 68 virtual games that launched on 2026-12-22 |
| [`data/all_games.csv`](data/all_games.csv) | All 15,713 games in the catalog |
| [`TOP_30_ETHIOPIA.md`](TOP_30_ETHIOPIA.md), [`data/top30_ethiopia.json`](data/top30_ethiopia.json) | The 30 games Hulusport's players favour, and how they were ranked |
| [`hulu_virtual.py`](hulu_virtual.py) | Python client for the game API |
| [`hulu_top_games.py`](hulu_top_games.py) | Re-runs the top-30 ranking |
| [`fetch_games.py`](fetch_games.py) | Downloads the virtual games' details and logos |
| [`serve.py`](serve.py), [`index.html`](index.html), [`wall.html`](wall.html) | Open the virtual games on your own computer, with your Hulusport login |
| [`game_assets.js`](game_assets.js) | Loads the virtual games and their logos, for those pages or in Node |
| [`cache_games.py`](cache_games.py), [`cdp.py`](cdp.py) | Save the working games' files to `local_mirror/` |
| [`list_game_files.js`](list_game_files.js) | Lists the files each game loads on a phone |
| [`GAME_SERVICE.md`](GAME_SERVICE.md), [`game_service/`](game_service) | A server that runs its own virtual games for Nahubet's players, thousands at once. It owns the clock, odds, results and ledger; Nahubet keeps the players' money |
| [`tests/`](tests) | Tests for the game service |

## List the files each game loads

`list_game_files.js` opens each game the way the site does: inside a hulusport.com frame, on an emulated Pixel 7 phone. It waits until the game stops downloading, then records every file by type: .js, .css, .png, .svg, .json, audio, 3D models (.glb/.gltf), other images, fonts and more. It also records what the game saves in the phone's browser storage.

Run it on your own computer, because opening a game needs your Hulusport login:

- Your token stays on your computer. It is sent only to api.hulusport.com to get each game's launch address, and it is never printed or saved.
- Nothing is clicked or tapped inside the games, so no bet is placed. Each game is opened in real-money mode, the same as when you open it on the site.
- Addresses are saved without their `?query` part, which can hold session tokens, so the results are safe to share. If a game gets stuck, the message it shows is saved too, without anything that looks like a token, an account ID, a phone number or an email address.

### 1. Install (once)

Install [Node.js](https://nodejs.org) 18 or newer and [Git](https://git-scm.com). Then, in a terminal (PowerShell on Windows):

```bash
git clone https://github.com/dawit652/mr-virtual
```

```bash
cd mr-virtual
```

```bash
npm install
```

```bash
npx playwright install chromium
```

### 2. Copy your token

In Chrome on a computer, log in to hulusport.com and open DevTools (F12). Go to **Application** → **Local Storage** → `https://hulusport.com` → `mulasport_session`. The value looks like `{"token":"…","tgUserId":""}`: copy the token text. Copying the whole value also works.

### 3. Run

```bash
node list_game_files.js
```

Paste the token when it asks; it isn't shown on screen. By default it checks the top 30 games in [`data/top30_ethiopia.json`](data/top30_ethiopia.json), at about 20 to 60 seconds per game. Other choices:

```bash
node list_game_files.js --virtual
```

```bash
node list_game_files.js crash-aviator-spribe-games keno-fast-keno
```

`--virtual` checks the 20 games in the site's Virtual tab, and you can also name the games' slugs. `node list_game_files.js --help` lists every option, including `--headed` to watch the browser and `--desktop` to load the games as a desktop browser.

### 4. Results

They are written to the `game_assets/` folder:

- `summary.md`: one table with the number of files and their size, per type, for each game, followed by the hosts, largest files, live connections and phone storage for each game
- `summary.csv`: the same table for a spreadsheet
- `<slug>.json`: every file one game loaded, with its address, type and size

A game is marked as failed in both summaries, with the reason, if its page doesn't load or if the game then gets stuck: its screen stays blank or almost empty, a loading screen or an error message never goes away, its play area never finishes loading, its live connection never answers, or its code hits an error before it reaches its server. A game that looks stuck gets 15 more seconds to start before it is marked. The files it did load are still listed in its JSON file, along with the measurements behind the verdict (`signs`).

"Not ready after 60 s" means the time ran out first, which can also be a slow connection. Run that game again with a longer `--wait`.

The script can't see everything, so this can be wrong. For example, it can miss a game that draws its loading screen as one picture, or shows an error in a language other than English. Use `--headed` to watch a game yourself.

If the token stops working, the script stops and asks you to log in again and copy the new token. When you're done, log out of hulusport.com to end the session that the token belongs to.
