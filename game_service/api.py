"""The HTTP API that the players' pages use. /docs on a running server lists every request and lets you try them.

The server decides the time, the odds and the results, and Nahubet the balances. A request that tries to send one of
those is refused.
"""
import asyncio
import contextlib
import functools
import gc
import json
import os
from typing import Annotated

import asyncpg
from fastapi import Depends, FastAPI, Header, Path, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException

from .bets import Desk, Refused, check, refusal
from .board import Board
from .cashier import Cashier
from .clock import Clock
from .db import PATIENCE, SETTINGS, install, log
from .games import all_games
from .nahubet import Nahubet, read_pass
from .settings import Settings
from .show import dumps, show_balance, show_bet, show_round
from .units import amount, iso

MAX_BODY = 4096
Limit = Annotated[int, Query(ge=1, le=100)]
ROUND_ID = "^[!-~]{1,60}$"
read_odds = functools.lru_cache(64)(json.loads)  # a round's odds, read once instead of for every bet


class NewBet(BaseModel):
    model_config = ConfigDict(extra="forbid")
    round: str = Field(pattern=ROUND_ID, examples=["wheel-1798020000"])
    market: str = Field(max_length=20, examples=["colour"])
    selection: str = Field(max_length=40, examples=["red"])
    stake: str = Field(max_length=20, description="In birr, as text", examples=["10.00"])


class SmallBodies:
    """Refuses a request body that is over MAX_BODY, or doesn't say how long it is, before reading it."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            length = headers.get(b"content-length", b"0")
            if b"transfer-encoding" in headers or not length.isdigit() or int(length) > MAX_BODY:
                message = f"Send at most {MAX_BODY} bytes, with a Content-Length."
                answer = JSONResponse({"error": "too_large", "message": message}, 413, {"Connection": "close"})
                return await answer(scope, receive, send)
        await self.app(scope, receive, send)


async def keep(connection):
    """What the pool does with a connection between two requests. Nothing: no request changes its settings, and the
    usual reset would be one more trip to the database each time."""


def create_app(settings=None, games=None):
    """The server, set up from `settings` or else from the environment."""
    settings = settings or Settings.from_env()
    url, games = settings.database_url, {g.id: g for g in games or all_games()}
    offered = [i for i in games if i in settings.games]
    board = Board(url, games)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        # All opened now: opening them during a rush of bets would hold that rush up.
        size = int(os.environ.get("DB_POOL", 10))
        async with asyncpg.create_pool(url, min_size=size, max_size=size, max_inactive_connection_lifetime=0,
                                       command_timeout=PATIENCE, reset=keep,
                                       server_settings=SETTINGS) as app.state.pool:
            async with app.state.pool.acquire() as db:
                await install(db)
                await db.execute("SELECT set_bankroll($1)", settings.bankroll)
                await board.refresh(db)
            nahubet = Nahubet(settings.nahubet_url, settings.nahubet_secret)
            app.state.desk = Desk(database, nahubet, settings, board.now)
            tasks = [asyncio.create_task(job.run()) for job in
                     (board, Clock(url, settings.game_key, games, offered), Cashier(url, games, nahubet))]
            # With thousands of players connected, Python's usual full clean-up of memory stops everything for up to
            # half a second. This looks at new objects in small portions, and at all of them hardly ever.
            gc.freeze()
            gc.set_threshold(10_000, 5, 1000)
            yield
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await nahubet.close()

    app = FastAPI(title="mr-virtual game service", lifespan=lifespan, redoc_url=None,
                  description="Amounts are text in birr and odds are decimal, like \"4.20\". Times are UTC and come "
                              "from the server. Players sign in at Nahubet, which also keeps their money.")
    app.add_middleware(SmallBodies)
    if settings.allowed_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.allowed_origins, allow_methods=["GET", "POST"],
                           allow_headers=["Authorization", "Content-Type", "Idempotency-Key"], max_age=600)

    # ---- answers

    def answer(body, status=200):
        """body with the server's time in front, so players can line their countdowns up with it."""
        return JSONResponse({"server_time": iso(board.now()), **body}, status, {"Cache-Control": "no-store"})

    def problem(status, code, message):
        return JSONResponse({"error": code, "message": message}, status, {"Cache-Control": "no-store"})

    @app.exception_handler(Refused)
    async def refused(request, e):
        return problem(e.status, e.code, str(e))

    @app.exception_handler(RequestValidationError)
    async def invalid(request, e):
        first = e.errors()[0]
        return problem(422, "bad_request", f"{first['loc'][-1]}: {first['msg']}.")

    @app.exception_handler(HTTPException)
    async def not_found(request, e):
        return problem(e.status_code, "not_found" if e.status_code == 404 else "bad_request", f"{e.detail}.")

    @app.exception_handler(Exception)
    async def broken(request, e):  # the server logs the error itself
        return problem(500, "error", "Something went wrong on the server.")

    async def busy(request, e):
        log.warning("%s %s: %s: %s", request.method, request.url.path, type(e).__name__, e)
        return problem(503, "busy", "The server is too busy or can't reach its database. Try again; a bet is safe "
                                    "to repeat with the same Idempotency-Key.")

    # What a busy, restarting or unreachable database looks like from here. A timeout is an OSError.
    for error in (OSError, asyncpg.InterfaceError, asyncpg.InternalClientError, asyncpg.PostgresConnectionError,
                  asyncpg.OperatorInterventionError, asyncpg.InsufficientResourcesError):
        app.add_exception_handler(error, busy)

    def database():
        """`async with database() as db`: a connection, for a moment. Waits at most 5 seconds for a free one."""
        return app.state.pool.acquire(timeout=5)

    # ---- who is asking

    Pass = Annotated[HTTPAuthorizationCredentials | None,
                     Depends(HTTPBearer(auto_error=False, description="The pass that Nahubet gave the player"))]

    async def signed_in(shown: Pass):
        """The id of the player whose pass this is."""
        player = shown and read_pass(settings.nahubet_secret, shown.credentials)
        if not player:
            raise Refused(401, "not_signed_in", "Send the player's pass as 'Authorization: Bearer <pass>'. Passes run "
                                                "out: get a new one from Nahubet if this is an old one.")
        return player

    Player = Annotated[object, Depends(signed_in)]

    def find_game(game: str):
        if game not in games:
            raise Refused(404, "unknown_game", f"There is no such game. Choose from: {', '.join(offered)}.")
        return games[game]

    Game = Annotated[object, Depends(find_game)]

    # ---- games and rounds, for everyone

    @app.get("/", include_in_schema=False)
    async def home():
        return RedirectResponse("/docs")

    @app.get("/healthz", tags=["server"], summary="Whether this server is up to date with its database")
    async def health():
        ok = board.is_fresh() and all(board.live(game_id) for game_id in offered)
        return answer({"ok": True}) if ok else problem(503, "not_ready", "The live rounds aren't up to date.")

    @app.get("/v1/games", tags=["rounds"], summary="The games, what can be bet on, and the stake limits")
    async def list_games():
        return answer({"games": [{"id": g.id, "name": g.name, "betting_seconds": g.betting / 1000,
                                  "show_seconds": g.show / 1000, "markets": g.markets,
                                  "wins_share_prize_money": g.shares} for g in map(games.get, offered)],
                       "min_stake": amount(settings.min_stake), "max_stake": amount(settings.max_stake),
                       "max_payout_per_round": amount(settings.max_payout)})

    @app.get("/v1/games/{game}/current", tags=["rounds"], summary="The round being played now, and those after it")
    async def current(game: Game):
        live = board.live(game.id)
        if not live and game.id not in offered:
            raise Refused(404, "unknown_game", "This game isn't offered at the moment.")
        if not live:
            raise Refused(503, "not_ready", "The next round isn't ready yet. Try again in a moment.")
        after = [{"id": r["id"], "opens_at": iso(r["opens_at"]), "commitment": r["commitment"]} for r in live[1:]]
        return Response(f'{{"server_time":"{iso(board.now())}","round":{board.show(live[0])},"next":{dumps(after)}}}',
                        media_type="application/json", headers={"Cache-Control": "no-store"})

    @app.get("/v1/games/{game}/results", tags=["rounds"], summary="The latest results, newest first")
    async def results(game: Game, limit: Limit = 20):
        async with database() as db:
            rows = await db.fetch("SELECT id, closes_at, outcome FROM rounds WHERE game = $1 AND outcome IS NOT NULL "
                                  "ORDER BY opens_at DESC LIMIT $2", game.id, limit)
        return answer({"results": [{"round": r["id"], "closes_at": iso(r["closes_at"]),
                                    "outcome": json.loads(r["outcome"])} for r in rows]})

    @app.get("/v1/rounds/{round_id}", tags=["rounds"], summary="One round, with its proof once betting is over")
    async def one_round(round_id: Annotated[str, Path(pattern=ROUND_ID)]):
        async with database() as db:
            r = await db.fetchrow("SELECT * FROM rounds WHERE id = $1", round_id)
        if r is None:
            raise Refused(404, "unknown_round", "There is no such round.")
        return answer({"round": show_round(r, board.now())})

    @app.get("/v1/stream", tags=["rounds"], response_class=StreamingResponse,
             summary="Every round as it opens, closes and settles, and with a pass what the player's bets paid")
    async def stream(shown: Pass):
        player = await signed_in(shown) if shown else None
        # no-transform: a proxy that compresses would keep a large buffer for each player
        return StreamingResponse(board.watch(player), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"})

    # ---- a player's bets

    @app.get("/v1/me/bets", tags=["bets"], summary="The player's bets, newest first")
    async def my_bets(player: Player, round: Annotated[str | None, Query(pattern=ROUND_ID)] = None, limit: Limit = 20):
        async with database() as db:
            if round is None:
                mine = await db.fetch("SELECT * FROM bets WHERE player = $1 AND state <> 'refused' "
                                      "ORDER BY id DESC LIMIT $2", player, limit)
            else:
                mine = await db.fetch("SELECT * FROM bets WHERE round = $1 AND player = $2 AND state <> 'refused' "
                                      "ORDER BY id DESC LIMIT $3", round, player, limit)
        return answer({"bets": [show_bet(b) for b in mine]})

    @app.post("/v1/bets", tags=["bets"], status_code=201, summary="Place a bet")
    async def place_bet(bet: NewBet, player: Player, idempotency_key: Annotated[str, Header(
            pattern="^[!-~]{8,100}$", description="A new random text for each bet. If you get no answer, send the "
                                                  "same request with the same key: the bet is only placed once.")]):
        r = board.rounds.get(bet.round)
        if r is None:
            async with database() as db:
                r = await db.fetchrow("SELECT game, odds FROM rounds WHERE id = $1", bet.round)
        if r is None:
            raise refusal("unknown_round")
        checked = check(settings, games[r["game"]], read_odds(r["odds"]), bet.market, bet.selection, bet.stake)
        placed, said, is_new = await app.state.desk.place(player, idempotency_key, bet.round, checked)
        return answer({"bet": show_bet(placed), **show_balance(said)}, 201 if is_new else 200)

    return app
