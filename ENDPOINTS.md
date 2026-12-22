# hulusport.com: virtual games API endpoints

Found by reading the site's JS bundle (`https://hulusport.com/assets/index-BgOjZo0h.js` plus its lazy chunks) and checked against the live API on 2026-12-22.

**Base URL:** `https://api.hulusport.com/player`
(in the bundle: `Se = "https://api.hulusport.com/player/"`)

## Virtual / casino games (`/casino-new/`)

| Method | Path | Auth | Notes |
|---|---|---|---|
| GET | `/casino-new/games/?device=mobile&page=1&limit=100` | none | Paginated game catalog (`count`, `next`, `previous`, `results`). Max `limit` is 100. About 15,700 games across 158 pages. |
| GET | `/casino-new/games/?category=<category_id>` | none | Filter by category **id**. Passing a name or slug returns a 500 error. Virtual = `8f0f1402-dae5-4201-8c3a-e70d66318728` (20 games). |
| GET | `/casino-new/games/?keyword=virtual` | none | Name search (34 hits for `virtual`). |
| GET | `/casino-new/games/?provider=<slug>` | none | Works for some providers only (for example `kiron_lite`). It returns 0 for `glr-qtech`, `kir-qtech` and `goldenrace-golden_race`. |
| GET | `/casino-new/games/?tag_slugs=<slug>` | none | Lobby tag filter (for example `hulu-originals`). |
| GET | `/casino-new/lobby/?device=mobile` | none | Lobby tags with their games. The Golden Race tag is slug `v`, named "Golden Race Games". |
| GET | `/casino-new/providers/` | none | 161 providers. |
| GET | `/casino-new/top-wins/` | none | Recent big wins. |
| GET | `/casino-new/game/<game_slug>/detail/?mode=real&device=mobile` | `Authorization: Token <token>` | Returns `launcher_url`, the provider iframe for the game. Without a token it returns 403. |

The front-end route `https://hulusport.com/games?tag=virtual` is the "Virtual Games" menu item. It is a client-side filter on the lobby and does not call a separate API.

### Virtual game providers

| Provider slug | Name | Games |
|---|---|---|
| `spinmatic-golden_race` | SPINMATIC | 98 |
| `glr-qtech` | Golden Race (via QTech) | 47 |
| `kir-qtech` | Kiron Interactive (via QTech) | 25 |
| `goldenrace-golden_race` | GOLDENRACE (direct) | 22 |
| `kiron_lite` | KironLite | 6 |
| plus `brg-qtech`, `km-qtech`, `btl-qtech`, `1x2-qtech` | games with "Virtual" in the name | 28 |

The full list (226 games, with slug, game_id, provider and logo) is in [`data/virtual_games.csv`](data/virtual_games.csv), and as readable tables in [`VIRTUAL_GAMES.md`](VIRTUAL_GAMES.md). The whole catalog of 15,713 games from 160 providers is in [`data/all_games.csv`](data/all_games.csv).

Golden Race direct game ids include: `10111` Horse Races, `10110` Dog Races, `10105` Football, `10158` Champions, `10159` Spin2Win, `10166` Keno On Demand, `10176` Italia League, `10177` England League, `10179` Spain League, `10203` Horses 6, `10174` Dog 6. Their slug is `<id>-goldenrace`.

## Sports endpoints (the requests in your DevTools screenshot)

The `79028/?locale=en` requests in the Network tab are **sports** event details, not virtual games:

- Sport base: `https://api.hulusport.com/player/sport`
- `GET /sport/events/<event_id>/?locale=en`: one event with its markets
- `GET /sport/events/prematch/?locale=en&date=&sport_id=&tournament_id=`
- `GET /sport/events/live/` and `GET /sport/events/live/changes/`
- `GET /sport/config/`, `/sport/features/`, `/sport/featured-tournaments/`
- `POST /sport/bet/place/`, `/sport/bet/book/`, `GET /sport/bet/<code>/`
- Legacy: `/sport-data/coredata/?ln=en`, `/sport-data/matches/?ln=en`
- Health: `https://api.hulusport.com/webhooks/internal/sport/health/`

## Not covered

Each virtual game's own data (rounds, odds, results) is served by the provider inside the `launcher_url` iframe: Golden Race, Kiron, or Spinmatic, on their own domains. To see those requests, log in, open a virtual game, and in DevTools pick the game iframe from the frame dropdown, then filter Fetch/XHR and WS.
