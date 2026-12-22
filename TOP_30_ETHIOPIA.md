# Top 30 favourite games on Hulusport (Ethiopia)

Ranked on 2026-12-22 from the popularity data that hulusport.com exposes. Hulusport is an Ethiopian operator: its configuration (`GET /configurations/`) says `country: ETH`, `currency: ETB`, `country_code: 251`, and every winner in its live big-win feed has a masked Ethiopian mobile number (`2519*****46`). Its player data is the best public stand-in for Ethiopian preferences.

**Limits:** the API does not publish play counts or bet volumes. This ranking combines the operator's own "Top" and "Most Played" lists with the wins we could see. It shows what Hulusport's players favour, not a nationwide survey. To refresh it, run `python3 hulu_top_games.py --top 30 --samples 20 --interval 30`.

## How games are scored

| Signal | Source | Points |
|---|---|---|
| Live big win | `GET /casino-new/top-wins/`, sampled 20 times over 10 minutes | +1 per different player who won (max 5) |
| Home page "Top Games" strip | hard-coded list in `assets/CategoryNav-*.js` | +3 |
| Lobby "Top Hits" | `GET /casino-new/lobby/` | +3 |
| Lobby "Most Played" | `GET /casino-new/lobby/` | +3 |
| Lobby "Popular Picks" or "Player Favourites" | `GET /casino-new/lobby/` | +2 |
| Lobby discovery lists ("Worth a Spin", "More to Explore", "Discover More") | `GET /casino-new/lobby/` | +1 |
| Lobby "Hulusport Originals" | the operator's own new games: promotion, not popularity | 0 |
| Operator priority (`order` field, lower = shown first) | `GET /casino-new/games/` | 0–10: +2, 11–50: +1 |

Ties go to more players with big wins, then more wins, then the stronger list, then the lower `order`. Players are counted rather than wins, so one heavy player can't push a game to the top.
The same game listed twice under different names is counted once. For example, "JetX" and "Jetx new" are merged, and so are "Habesha Fortune 5" and "Habesha fortune".

## Ranking

| # | Game | Type | Studio | Score | Live big wins | Where the site lists it | Priority |
|---|---|---|---|---|---|---|---|
| 1 | Aviator | Crash | Spribe | 12 | 7 by 4 players (max 37,906 ETB) | Top Hits #2, Home Top Games #3 | 2 |
| 2 | JetX | Crash | SmartSoft | 11 | 4 by 1 player (max 147,910 ETB) | Top Hits #4, Home Top Games #5, Popular Picks #1 | 4 |
| 3 | Eternal hot 27 | Slot | Core Games | 9 | 1 by 1 player (max 22,500 ETB) | Top Hits #8, Home Top Games #11 | 10 |
| 4 | Fast Keno | Keno | Atlas | 8 | 0 | Top Hits #1, Home Top Games #2 | 1 |
| 5 | Multi Hot 5 | Slot | SmartSoft | 8 | 0 | Top Hits #3, Home Top Games #4 | 3 |
| 6 | Classic Keno | Keno | Kiron Interactive | 8 | 0 | Top Hits #5, Home Top Games #6 | 4 |
| 7 | Burning chilli x | Slot | Amusnet | 8 | 0 | Top Hits #6, Home Top Games #12 | 5 |
| 8 | Crown coins | Slot | TaDa | 8 | 0 | Top Hits #7, Home Top Games #8 | 6 |
| 9 | Habesha Fortune 5 | Slot | SmartSoft | 8 | 0 | Top Hits #10, Home Top Games #9, Discover More #1 | 13 |
| 10 | Foxy Hot 20 | Slot | SmartSoft | 7 | 0 | Top Hits #9, Home Top Games #13 | 12 |
| 11 | Safari Simba | Slot | SmartSoft | 7 | 0 | Top Hits #11, Home Top Games #10 | 15 |
| 12 | Chicken Road 2 | Crash | Core Games | 7 | 0 | Top Hits #13, Home Top Games #7 | 18 |
| 13 | 2021 Hit Slot | Slot | Endorphina | 6 | 0 | Top Hits #18, Home Top Games #14 | 100 |
| 14 | Hulu lada | Hulu Original | Hulusport (original) | 5 | 0 | Home Top Games #1, Hulusport Originals #1 | 0 |
| 15 | Clover flames | Slot | Core Games | 5 | 0 | Most Played #1 | 9 |
| 16 | Gold gold gold 5000 | Slot | Booming | 4 | 0 | Most Played #13 | 14 |
| 17 | Multi Hot Ways | Slot | SmartSoft | 4 | 0 | Top Hits #12 | 15 |
| 18 | Fortune Gems 500 | Slot | TaDa | 4 | 0 | Most Played #2 | 17 |
| 19 | Fortune chests | Slot | Core Games | 4 | 0 | Top Hits #14 | 19 |
| 20 | Jackpot Joker | Slot | TaDa | 4 | 0 | Top Hits #15 | 20 |
| 21 | Winning clover 5 | Slot | Core Games | 4 | 0 | Most Played #3 | 23 |
| 22 | Mini Roulette | Roulette | Spribe | 4 | 0 | Top Hits #16 | 24 |
| 23 | Speed Roulette | Roulette | Pragmatic Play | 4 | 0 | Most Played #4 | 25 |
| 24 | Shining crown | Slot | Core Games | 4 | 0 | Most Played #5 | 26 |
| 25 | Clover coins 4x4 | Slot | TaDa | 4 | 0 | Most Played #17 | 27 |
| 26 | Gold gold gold | Slot | Booming | 4 | 0 | Most Played #6 | 28 |
| 27 | Fortune Gems 2 | Slot | TaDa | 4 | 0 | Most Played #7 | 29 |
| 28 | Clover Coins 3x3 | Slot | TaDa | 4 | 0 | Top Hits #17 | 33 |
| 29 | Aztec Gems | Slot | Pragmatic Play | 3 | 0 | Most Played #8 | 100 |
| 30 | Orizon | Slot | Beon Gaming | 3 | 0 | Most Played #9 |  |

Priority is the operator's `order` value; lower numbers are shown first, and an empty cell means no priority was set. Live big wins: the feed always returns its 10 latest big wins. Across 20 samples taken 30 s apart, it showed 12 different wins by 6 players; the 2 new wins appeared in the last sample. The machine-readable version is in [`data/top30_ethiopia.json`](data/top30_ethiopia.json).

## What stands out

- **Crash games lead.** Aviator had 7 big wins by 4 different players (up to 37,906 ETB), the widest spread of any game. JetX had the biggest wins (up to 147,910 ETB), but all 4 came from one player; counted by wins instead of players, JetX would rank first. The operator also puts both on the home page and in Top Hits.
- **Keno comes next.** Fast Keno is first in Top Hits and Classic Keno is fifth.
- **Slots fill most of the list**, mainly SmartSoft titles (Multi Hot 5, Foxy Hot 20, Safari Simba, Multi Hot Ways) and TaDa titles (Crown Coins, Fortune Gems, Clover Coins, Jackpot Joker).
- **Habesha Fortune 5** is an Ethiopia-themed slot ("Habesha" is a common name for Ethiopians and Eritreans). The operator features it in three places.
- **Roulette:** Speed Roulette is Most Played #4 and Mini Roulette is in Top Hits.

## Virtual games

None of the 226 games in the virtual list is in a lobby list or appeared in the big-win feed. Only two have a priority value, and both are Spinmatic slots rather than virtual sports, so the site's data cannot rank the virtual games. The closest games in the top 30 are the two keno draws. Classic Keno (#6) is made by Kiron Interactive, a virtual-games studio. The operator's Virtual tab shows 20 Golden Race games: the rows marked `category` in [`data/virtual_games.csv`](data/virtual_games.csv). The catalog also has an Ethiopia-themed virtual league, Golden Race's "Ethiopia League 2022".
