"""The real server over HTTP: its rules, live updates, and what happens when processes die."""
import asyncio
import collections
import contextlib
import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone

import asyncpg

from game_service import fair
from game_service.audit import audit
from game_service.board import BEHIND, Board
from game_service.clock import Clock
from game_service.db import SETTINGS
from game_service.games import Wheel
from game_service.nahubet import Nahubet
from game_service.units import amount
from tests.fake_nahubet import SECRET, FakeNahubet, make_pass
from tests.helpers import KEY, Client, DatabaseTest, World, free_port, new_database

GAME = Wheel(2, 1)


class Server:
    """tests.fast_server in a process of its own, which can be killed. It has a database and a stand-in for Nahubet, or
    shares those of another server."""

    def __init__(self, other=None):
        self.url, self.nahubet = (other.url, other.nahubet) if other else (None, None)
        self.port, self.log = free_port(), tempfile.TemporaryFile("w+")

    async def __aenter__(self):
        if self.nahubet is None:
            self.url, self.nahubet = await new_database(), await FakeNahubet().start()
        await self.start()
        return self

    async def start(self):
        env = os.environ | {"DATABASE_URL": self.url, "GAME_KEY": KEY.hex(), "BANKROLL": "10000000",
                            "NAHUBET_URL": self.nahubet.url, "NAHUBET_SECRET": SECRET.decode()}
        self.process = subprocess.Popen([sys.executable, "-m", "tests.fast_server", str(self.port)], env=env,
                                        stdout=self.log, stderr=self.log,
                                        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        for _ in range(300):
            with contextlib.suppress(OSError, asyncio.IncompleteReadError):
                client = Client(self.port)
                status, _ = await client.ask("GET", "/healthz")
                client.close()
                if status == 200:
                    return
            await asyncio.sleep(0.1)
        raise AssertionError("the server didn't start:\n" + self.text())

    def text(self):
        self.log.seek(0)
        return self.log.read()

    def stop(self):
        """What Docker and Ctrl+C do: ask the process to finish."""
        self.process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))

    def kill(self):
        """No goodbyes: the process is gone at once, as in a crash."""
        self.process.kill()
        self.process.wait()

    def client(self, credit=1000_00):
        """A connection of a new player."""
        client = Client(self.port)
        client.player = self.nahubet.add_player(credit)
        client.sign_in(client.player)
        return client

    async def problems(self):
        """What the audit finds, and what the stand-in for Nahubet complains about."""
        db, nahubet = await connect(self.url), Nahubet(self.nahubet.url, SECRET)
        try:
            async with db.transaction(isolation="repeatable_read", readonly=True):
                return (await audit(db, KEY, [GAME], nahubet))[1] + self.nahubet.wrong
        finally:
            await nahubet.close()
            await db.close()

    async def __aexit__(self, *error):
        self.kill()
        self.log.close()


async def connect(url):
    return await asyncpg.connect(url, server_settings=SETTINGS)


async def open_round(client, seconds_left=1.0):
    """The id of a round that can be bet on for at least this long."""
    while True:
        status, answer = await client.ask("GET", "/v1/games/wheel/current")
        r = answer.get("round")
        if status == 200 and r["phase"] == "open" and r["closes_at"] > answer["server_time"]:
            left = float(r["closes_at"][17:23]) - float(answer["server_time"][17:23])
            if left % 60 >= seconds_left:
                return r
        await asyncio.sleep(0.05)


async def until(check):
    """Waits for `await check()` to be true and returns it. Tests wait like this, and not for a fixed time, so
    that a slow computer doesn't fail them."""
    async with asyncio.timeout(60):
        while not (result := await check()):
            await asyncio.sleep(0.05)
        return result


async def settled(client):
    """The player's last bet, once it is paid."""
    async def last_bet():
        status, answer = await client.ask("GET", "/v1/me/bets?limit=1")
        return status == 200 and answer["bets"][0]["paid"] is not None and answer["bets"][0]
    return await until(last_bet)


class HttpTest(DatabaseTest):
    async def test_playing_a_round(self):
        async with Server() as server:
            c, other, watcher, stranger = server.client(), server.client(), Client(server.port), Client(server.port)
            watcher.sign_in(c.player)
            server.nahubet.tax = 10
            r = await open_round(c, 1.5)
            seen = []

            async def watch(client):
                """The changes of this round, until the player gets their results or it's over and the game goes on."""
                changes = []
                async for kind, event in client.events():
                    if kind == "bets":
                        return changes, event
                    if event["round"]["id"] == r["id"]:
                        changes.append(event["round"])
                    elif changes and changes[-1]["phase"] == "settled":
                        return changes, None
            watching = asyncio.gather(watch(watcher), watch(other), watch(stranger))
            for left, (market, selection) in zip((990, 980, 970, 960), (("dozen", "1"), ("dozen", "2"), ("dozen", "3"),
                                                                        ("number", "0"))):
                status, answer = await c.bet(r["id"], market, selection)
                self.assertEqual((201, f"{left}.00"), (status, answer["balance"]))
                seen.append(answer["bet"])
            self.assertEqual([("open", None, None)] * 4, [(b["state"], b["payout"], b["paid"]) for b in seen],
                             "one of these four must win")
            self.assertEqual(("36.00", "360.00"), (seen[3]["odds"], seen[3]["max_payout"]))
            (changes, results), *others = await asyncio.wait_for(watching, 30)

            self.assertEqual(["open", "closed", "settled"], list(dict.fromkeys(x["phase"] for x in changes)))
            self.assertEqual((r["odds"], None, None), tuple(changes[0][k] for k in ("odds", "outcome", "document")))
            self.assertFalse([x for x in changes if "odds" in x and x["phase"] != "open"], "only what changed is sent")
            outcome = changes[-1]["outcome"]
            self.assertEqual([None, None], [paid for _, paid in others], "results are for the player only")
            self.assertEqual([outcome] * 2, [changes[-1]["outcome"] for changes, _ in others])

            number = outcome["number"]
            winner, returned, paid, balance = "0", "360.00", "325.00", "1285.00"  # 10% tax on what it won
            if number:
                winner, returned, paid, balance = str((number + 11) // 12), "30.00", "28.00", "988.00"
            won = {b["selection"]: (b["payout"], b["paid"]) for b in results["bets"] if b["state"] == "won"}
            self.assertEqual({winner: (returned, paid)}, won)
            self.assertEqual((r["id"], 4, balance, 6), (results["round"], len(results["bets"]), results["balance"],
                                                        results["moves"]))
            self.assertEqual(balance, amount(server.nahubet.balance(c.player)))
            _, answer = await c.ask("GET", f"/v1/me/bets?round={r['id']}")
            self.assertEqual(results["bets"][::-1], answer["bets"])

            _, answer = await c.ask("GET", f"/v1/rounds/{r['id']}")
            self.assertEqual((r["commitment"], outcome), (fair.sha256(answer["round"]["document"]),
                                                          answer["round"]["outcome"]))
            _, answer = await c.ask("GET", "/v1/games/wheel/results")
            self.assertIn({"round": r["id"], "closes_at": r["closes_at"], "outcome": outcome}, answer["results"])
            self.assertEqual([], await server.problems())
            self.assertNotIn("Traceback", server.text())
            for client in (c, watcher, other, stranger):
                client.close()

    async def test_a_player_who_stops_reading_is_cut_off(self):
        board = Board("", {GAME.id: GAME})
        board.time = datetime.now(timezone.utc), time.monotonic()
        stream = board.watch()
        self.assertIn(b"retry: ", await anext(stream))
        await board.send_all([b"one "])
        self.assertEqual(b"one ", await anext(stream))
        for _ in range(BEHIND):
            await board.send_all([b"more "])
        self.assertEqual(b"more " * BEHIND, await anext(stream))
        for _ in range(BEHIND + 1):
            await board.send_all([b"too many "])
        with self.assertRaises(StopAsyncIteration):  # and not a stream with messages missing
            await anext(stream)
        self.assertFalse(board.watchers)

    async def test_only_the_server_decides(self):
        async with Server() as server:
            c, other = server.client(), server.client()
            r = await open_round(c)
            good = {"round": r["id"], "market": "colour", "selection": "red", "stake": "10.00"}
            for extra in ({"odds": "99.00"}, {"placed_at": "2020-01-01"}, {"payout": "1000.00"},
                          {"player": str(other.player)}):
                status, answer = await c.ask("POST", "/v1/bets", good | extra, Idempotency_Key="k" * 10)
                self.assertEqual((422, "bad_request"), (status, answer["error"]), extra)
            for wrong in ({"stake": 10}, {"stake": 10.0}, {"stake": None}, {"selection": ["red"]}, {"round": ""},
                          {"round": "wheel\0"}, {"market": "\0"}, {"selection": "\0"}, {"stake": "\0"}):
                status, answer = await c.ask("POST", "/v1/bets", good | wrong, Idempotency_Key="k" * 10)
                self.assertEqual(422, status, wrong)
            for key in ("short", "with space in it", "x" * 101):
                self.assertEqual(422, (await c.ask("POST", "/v1/bets", good, Idempotency_Key=key))[0], key)
            self.assertEqual(422, (await c.ask("POST", "/v1/bets", good))[0], "a bet needs a key")
            self.assertEqual(422, (await c.ask("POST", "/v1/bets", b"{not json", Idempotency_Key="k" * 10))[0])
            self.assertEqual(422, (await c.ask("POST", "/v1/bets", b"[" * 4000, Idempotency_Key="k" * 10))[0])
            self.assertEqual(413, (await c.ask("POST", "/v1/bets", b"x" * 5000, Idempotency_Key="k" * 10))[0])

            for token in (None, "nonsense", "' OR 1=1 --", "a.b.c", make_pass(c.player, b"x" * 40),
                          make_pass(c.player, exp=int(time.time()) - 1)):
                stranger = Client(server.port, token)
                self.assertEqual(401, (await stranger.ask("GET", "/v1/me/bets"))[0])
                self.assertEqual(401, (await stranger.ask("POST", "/v1/bets", good, Idempotency_Key="k" * 10))[0])
                if token:
                    self.assertEqual(401, (await stranger.ask("GET", "/v1/stream"))[0])
                stranger.close()
            for path, status in (("/v1/games/poker/current", 404), ("/v1/rounds/wheel-1", 404), ("/nothing", 404),
                                 ("/v1/rounds/%00", 422), ("/v1/me/bets?round=%00", 422), ("/v1/rounds/%FF", 422),
                                 ("/v1/me/bets?round=wheel-1", 200),
                                 ("/v1/bets", 405), ("/v1/me/bets?limit=101", 422), ("/v1/games", 200),
                                 ("/docs", 200), ("/openapi.json", 200)):
                await c.send("GET", path)
                found, head = await c.head()
                await c.reader.readexactly(int(head["content-length"]))
                self.assertEqual(status, found, path)

            self.assertEqual({}, server.nahubet.bets, "Nahubet was not asked for anything")
            self.assertEqual(201, (await c.bet((await open_round(c))["id"], "colour", "red"))[0])
            self.assertEqual([], (await other.ask("GET", "/v1/me/bets"))[1]["bets"], "others can't see it")
            c.close(), other.close()

    async def test_nothing_gives_the_result_away(self):
        """No answer holds a round's seed or nonce until its betting is over."""
        async with Server() as server:
            c, db = server.client(), await connect(server.url)
            for _ in range(2):
                r = await open_round(c, 1.5)
                await c.bet(r["id"], "colour", "red")
                rounds = [x["id"] for x in await db.fetch("SELECT id FROM rounds ORDER BY opens_at DESC LIMIT 5")]
                answers = {}
                for path in ("/v1/games", "/v1/games/wheel/current", "/v1/games/wheel/results", "/v1/me/bets",
                             *(f"/v1/rounds/{i}" for i in rounds)):
                    status, answer = await c.ask("GET", path)
                    self.assertEqual(200, status, path)
                    answers[path] = json.dumps(answer)
                # These were still undrawn after the last answer, so nothing before it may give them away.
                undrawn = await db.fetch("SELECT id, nonce FROM rounds WHERE state = 'undrawn'")
                self.assertGreaterEqual(len({x["id"] for x in undrawn} & set(rounds)), 2)
                for x in undrawn:
                    for path, text in answers.items():
                        self.assertNotIn(x["nonce"], text, path)
                        self.assertNotIn(fair.make_seed(KEY, x["id"], x["nonce"]), text, path)
                self.assertNotIn("nonce", json.dumps(server.nahubet.bets), "and Nahubet doesn't hear it either")
                await settled(c)
            await db.close()
            c.close()

    async def test_the_database_going_away(self):
        """Every database connection is cut. The server says it's busy at worst, and picks up again by itself."""
        async with Server() as server:
            c, db = server.client(), await connect(server.url)
            await db.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                             "WHERE datname = current_database() AND pid <> pg_backend_pid()")
            answers = []

            async def works_again():
                answers.append((await c.ask("GET", "/v1/me/bets"))[0])
                return answers[-3:] == [200] * 3
            await until(works_again)
            self.assertLessEqual(set(answers), {200, 503})
            r = await open_round(c)
            self.assertEqual(201, (await c.bet(r["id"], "colour", "red"))[0])
            await settled(c)
            await db.close()
            self.assertEqual([], await server.problems())
            c.close()


class CrashTest(DatabaseTest):
    async def test_killed_while_players_are_betting(self):
        """The server is killed three times in the middle of a rush of bets, while Nahubet's answers also get lost.
        Players repeat what wasn't answered."""
        async with Server() as server:
            clients = [server.client(100_000_00) for _ in range(20)]
            answered, asked, over = {}, set(), asyncio.Event()

            async def lose_answers():
                while not over.is_set():
                    server.nahubet.troubles = collections.deque(["lost", "lost", None, "unreachable", "unreachable"])
                    await asyncio.sleep(0.3)
                server.nahubet.troubles.clear()

            async def play(c):
                waiting = None
                while waiting or not over.is_set():
                    try:
                        if waiting is None:
                            status, answer = await c.ask("GET", "/v1/games/wheel/current")
                            if status != 200 or answer["round"]["phase"] != "open":
                                await asyncio.sleep(0.02)
                                continue
                            waiting = secrets.token_hex(8), answer["round"]["id"]
                            asked.add(waiting[0])
                        status, answer = await c.bet(waiting[1], "colour", "red", "10.00", waiting[0])
                        if status in (200, 201):
                            self.assertNotIn(waiting[0], answered)
                            answered[waiting[0]] = answer["bet"]["id"]
                        elif status == 503:
                            continue
                        waiting = None
                    except (OSError, asyncio.IncompleteReadError):
                        c.close()
                        await asyncio.sleep(0.1)

            async def rush():
                goal = len(answered) + 100

                async def reached():
                    return len(answered) >= goal
                await until(reached)

            playing = [asyncio.create_task(play(c)) for c in clients] + [asyncio.create_task(lose_answers())]
            for _ in range(3):
                await rush()
                server.kill()
                await server.start()
            await rush()
            over.set()
            await asyncio.wait_for(asyncio.gather(*playing), 60)

            db = await connect(server.url)
            await until(lambda: db.fetchval("SELECT count(*) = 0 FROM bets WHERE paid IS NULL"))
            stored = {b["request_key"]: str(b["id"]) for b in await db.fetch("SELECT id, request_key FROM bets "
                                                                             "WHERE state IN ('won', 'lost')")}
            self.assertLessEqual(answered.items(), stored.items(), "every bet that was answered counted")
            self.assertLessEqual(set(stored), asked)
            await db.close()
            self.assertEqual([], await server.problems())
            self.assertNotIn("open", {b["state"] for b in server.nahubet.bets.values()})
            for c in clients:
                c.close()

    async def test_a_normal_stop(self):
        """Watchers don't keep a server from stopping, and the next one carries on where it left off."""
        async with Server() as server:
            c, watcher = server.client(), Client(server.port)
            await watcher.send("GET", "/v1/stream")
            self.assertEqual(200, (await watcher.head())[0])
            r = await open_round(c)
            self.assertEqual(201, (await c.bet(r["id"], "colour", "red"))[0])
            server.stop()
            await asyncio.to_thread(server.process.wait, 10)  # after 10 seconds Docker would kill it
            c.close(), watcher.close()
            await server.start()
            await settled(c)
            self.assertEqual([], await server.problems())
            c.close()

    async def test_another_server_takes_over(self):
        async with Server() as first, Server(first) as second:
            for job in ("clock", "cashier"):
                self.assertIn(f"runs the {job} now", first.text())
                self.assertNotIn(f"runs the {job} now", second.text())
            c = second.client()
            r = await open_round(c)
            self.assertEqual(201, (await c.bet(r["id"], "colour", "red"))[0])
            first.kill()
            self.assertIn((await settled(c))["state"], ("won", "lost"))
            for job in ("clock", "cashier"):
                self.assertIn(f"runs the {job} now", second.text())
            self.assertEqual("open", (await open_round(c))["phase"], "new rounds keep coming")
            self.assertEqual([], await first.problems())
            c.close()

    async def test_a_frozen_clock_is_replaced(self):
        """A process that holds the clock but does nothing, like one whose computer lost its network."""
        async with World(GAME) as w:
            frozen, spare = Clock(w.url, KEY, w.games), Clock(w.url, KEY, w.games)
            started, taken = asyncio.Event(), asyncio.Event()

            async def freeze(db):
                started.set()
                await asyncio.sleep(3600)

            async def work(db):
                taken.set()
                return False
            frozen.tick, spare.tick = freeze, work
            tasks = [asyncio.create_task(frozen.run())]
            await asyncio.wait_for(started.wait(), 5)
            tasks.append(asyncio.create_task(spare.run()))
            await asyncio.sleep(2)
            self.assertFalse(taken.is_set(), "only one process runs the clock")
            await asyncio.wait_for(taken.wait(), 8)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    unittest.main()
