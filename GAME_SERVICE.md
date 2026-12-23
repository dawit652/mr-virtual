# Game service

The virtual games for Nahubet, on a server of their own. It owns the clock, the odds, the results and a ledger of every bet. Players' devices only show what it says: they can't send a time, a price, a result or a balance.

Everyone plays the same live rounds, day and night:

| Game | Bet for | Result shown for | What you can bet on |
|---|---|---|---|
| Camel Race (`race`) | 40 s | 20 s | Winner, top three, first and second in order |
| Football Match (`football`) | 45 s | 30 s | Result, over/under 2.5 goals, both teams score, exact score |
| Keno (`keno`) | 45 s | 15 s | 1 to 10 numbers out of 80 |
| Number Wheel (`wheel`) | 30 s | 15 s | Number, colour, odd/even, half, dozen |

**Nahubet keeps the players and their money.** Players sign in there, and every stake comes out of their Nahubet balance. Wins and refunds go back into it. This server never holds a player's money: for each bet it asks Nahubet to take the stake, and later tells it how the bet ended. Nahubet's half is in its own repository, described in `docs/virtual-games.md` there.

The games are this service's own. It has nothing to do with the third-party games in the rest of this project: those run on their studios' servers.

> **Before real money:** ask the regulator. Make sure your licence covers virtual games, and each game you offer. [`GAMES`](#settings) can leave games out. See also [what it doesn't do](#what-it-doesnt-do).

## Set it up next to Nahubet

Both run on the same server, with the same address. The games open no port of their own: Nahubet's web server passes everything under `/virtuals/play/` on to them, and the two servers talk to each other inside the machine.

1. Get Nahubet's half running first: "Switching on" in its `docs/virtual-games.md`.
2. Copy this project to the server and go to its `game_service` folder.
3. Copy `example.env` to `.env` and fill it in. The file explains each setting.
4. Start it:

   ```bash
   docker compose up --build --detach
   ```

5. Open `https://<Nahubet's API address>/virtuals/play/healthz`. It should say `"ok":true`.

| To | Run, in the `game_service` folder |
|---|---|
| See whether everything is healthy | `docker compose ps` |
| Read the messages | `docker compose logs --follow games` |
| Recheck all rounds, bets and money | `docker compose exec games python -m game_service audit` |
| Back up the database | `docker compose exec -T database pg_dump --username=game --format=custom game > backup.dump` |
| Update it, or use changed settings | Copy the new version over it, then `docker compose up --build --detach` |

A restart can fall in the middle of a round. Bets that were taken stay taken, and they are paid as soon as the server is back.

### Backups

Back up the database every day, and `.env` once. Keep `.env` private: whoever has `GAME_KEY` and the database can work out upcoming results.

If this database is ever lost, the players' balances are not: those are at Nahubet. Only the bets that had no result yet are left hanging. This brings back a backup, in the `game_service` folder:

```bash
docker compose stop games
docker compose exec -T database dropdb --username=game --if-exists --force game
docker compose exec -T database createdb --username=game game
docker compose exec -T database pg_restore --username=game --dbname=game --exit-on-error < backup.dump
```

Then wait five minutes, so that no round is played a second time, and start the games with `docker compose up --detach`. Nahubet's `docs/virtual-games.md` says how to give back the stakes of bets that the backup doesn't know.

### Settings

They are in `.env`, and [`example.env`](game_service/example.env) explains all of them. Two need thought:

- **`BANKROLL`** is how much the games may lose in all. Each round sets aside 5% of what is left of it (while other rounds hold their share, at least 2.7%). It takes bets only as long as that could pay all of them, even if every one of them won. So the games can always pay, but they need a lot behind them:
  - A bet of 10 birr at odds of 5 takes up 40 birr. With 1 million birr, a round has room for about 700 to 1,200 such bets.
  - In our test 10,500 players staked about 28,000 birr on a round, some of it at very high odds. To refuse almost none of them, the games would need about 40 to 70 million birr.

  When a round is full, players are asked to stake less or to wait for the next one. Raise the amount at any time and restart.
- **`GAMES`** is the list of games on offer. A game that is taken off plays the rounds that are already announced, and gets no new ones.

## Try it on your own computer

You need Python 3.12 or newer and PostgreSQL 14 or newer. This uses a small stand-in for Nahubet, in which every player is rich. In PowerShell, in the project folder, with your own PostgreSQL password in the third line:

```powershell
py -m pip install -r game_service/requirements.txt
```

```powershell
& "C:\Program Files\PostgreSQL\18\bin\createdb.exe" -U postgres game
```

```powershell
$env:DATABASE_URL = "postgresql://postgres:PASSWORD@localhost/game"
```

```powershell
$env:GAME_KEY = py -c "import secrets; print(secrets.token_hex(32))"
```

```powershell
$env:BANKROLL = "1000000"; $env:NAHUBET_URL = "http://127.0.0.1:4010"; $env:NAHUBET_SECRET = "a-secret-that-only-the-tests-know"
```

```powershell
Start-Process py "-m tests.fake_nahubet 4010"
```

```powershell
py -m game_service
```

Then open <http://localhost:8770/docs>, which lists every request and lets you try them. To bet there, press "Authorize" and paste a pass. This makes one that is good for ten minutes:

```powershell
py -c "import uuid; from tests.fake_nahubet import make_pass; print(make_pass(uuid.uuid4()))"
```

`GAME_KEY` changes each time you run that line, and rounds published with the old one are then refunded. That is fine for trying it out.

## Use it from a page

There is no page for players yet. This is what one has to do.

**Sign in.** For a player who is signed in at Nahubet, `POST /virtuals/session` on Nahubet's API returns a `pass`, when it runs out (`expiresAt`, 15 minutes) and the `path` of the games. Show the pass with every request for the player: `Authorization: Bearer <pass>`. Get a new one before it runs out, or when an answer is 401.

| Request, below `path` | What it does |
|---|---|
| `GET /v1/games` | The games on offer, what can be bet on, and the stake limits |
| `GET /v1/games/{game}/current` | The round being played, with its odds, and the ones after it |
| `GET /v1/games/{game}/results` | The latest results |
| `GET /v1/rounds/{id}` | One round, with its proof once betting is over |
| `GET /v1/stream` | Every round as it opens, closes and settles, and what the player's bets paid, sent as it happens |
| `GET /v1/me/bets` | The player's bets (needs the pass) |
| `POST /v1/bets` | Place a bet (needs the pass) |

A bet looks like this. Amounts are text in birr, so nothing gets rounded on the way:

```http
POST /virtuals/play/v1/bets
Authorization: Bearer <pass>
Idempotency-Key: <a new random text for each bet, 8 to 100 characters>

{"round": "wheel-1798020000", "market": "colour", "selection": "red", "stake": "10.00"}
```

- **No answer, or `unconfirmed`?** Send the same request again with the same `Idempotency-Key`. The bet is only placed once, and you get its details either way.
- **Refused?** The answer has an `error` code for the program and a `message` for the player, for example `closed`, "Betting on this round is over." Nahubet's refusals look the same: a balance that is too low, the player's own limits, a break from gambling.
- **The balance** comes with the answer to a bet and with the results, as `balance` and `moves`. Of two answers, the one with the higher `moves` is newer. Both are null when nothing new is known.
- **Countdowns:** every answer has `server_time`. Count down from that, not from the device's clock. A bet counts if it reaches the server before `closes_at`.
- **Keno's prize money:** each round has a fixed amount (`prize_money`), plus everything that is staked on it. If the wins come to more than that, they are all cut by the same share, and the round says so (`wins_cut`). It hardly ever happens, but players have to be able to read this rule before they bet.

**Live updates.** Read `/v1/stream` with `fetch`, because a browser's `EventSource` can't show a pass:

```js
const stream = await fetch(`${games}/v1/stream`, { headers: { Authorization: `Bearer ${pass}` } });
const reader = stream.body.pipeThrough(new TextDecoderStream()).getReader();
for (let rest = ""; ;) {
  const { value, done } = await reader.read();
  if (done) break; // cut off: connect again after a random 1 to 8 seconds
  const events = (rest + value).split("\n\n");
  rest = events.pop();
  for (const event of events) {
    const [, name, data] = event.match(/^event: (\w+)\ndata: (.*)$/) ?? [];
    if (name) show(name, JSON.parse(data));
  }
}
```

- A `round` event has the `server_time` and a `round`. The rounds being played come in full when you connect, and each new one when it opens. After that comes only what changed: its `phase` (`open`, `closed`, `settled`), the `outcome` soon after it closed, `wins_cut`. The phase `void` means the round couldn't be drawn and its bets are refunded.
- A `bets` event comes when a round with bets of this player is over: the `round`, the `bets` with what they `paid`, and the `balance`. Nobody has to ask for results.

## How it works

**The clock.** Rounds follow a fixed timetable, and the time comes from the database alone. However many server processes run, only one holds the clock at a time. If it stops, another takes over within seconds. A bet counts by when it reached the server, even if the server was too busy to look at it right away. The draw comes one second after the close, so that such bets are in before the result exists.

**The odds.** They are computed from the exact chance of every possible result, and fixed when the round is published. On average, the race and football bets pay back 94 to 95% of the stakes, keno 92.6 to 94% depending on how many numbers are picked, and the wheel 97.3%.

**The results.** Each one is fixed before betting starts, and can be [checked afterwards](#check-a-result-yourself). It never depends on the bets.

**The money.** Every movement is one row in the ledger, from one account to another. Rows are only ever added, and the database refuses to change them or to charge or pay the same bet twice. A bet is only taken if the money for its highest payout can be set aside, so every win can be paid. Keno is the exception: so many people can hit the same numbers that its wins share the round's prize money.

**Nahubet.** A bet is written down here first, then Nahubet is asked for the stake, and the bet counts once the answer is written down too. Each bet has its own number that both servers know, so asking twice never takes or pays twice. If Nahubet doesn't answer, the games keep asking until the draw. A stake that is still not confirmed then doesn't count, and Nahubet is told to give it back if it was taken after all. Wins wait for as long as it takes. What exactly the two say to each other is in Nahubet's `docs/virtual-games.md` and, as a small working example, in [`tests/fake_nahubet.py`](tests/fake_nahubet.py).

**The limits.** Stakes go from 10 to 10,000 birr, and one player's bets on one round can pay at most 500,000 birr, unless the settings say otherwise. A player can place 50 bets on a round. The games' timing is at the end of [`games.py`](game_service/games.py).

## Check a result yourself

A round shows its `commitment` from the moment it is published. Once betting is over, it also shows its `document`: the text with the times, the odds and the secret `seed`.

1. The SHA-256 of `document` must be the `commitment` you saw before betting. That proves nothing in it was changed afterwards.
2. Make random numbers from the seed: HMAC-SHA256 with the seed's 32 bytes as the key and the text `<round id>|0` as the message. Cut the result into four 8-byte numbers, highest byte first. If you need more, go on with `<round id>|1` and so on.
3. To get a number from 0 to *n* − 1, take the next one and keep its remainder after dividing by *n*. Skip it first if it is 2⁶⁴ − (2⁶⁴ mod *n*) or higher, so that every result stays equally likely.
4. Redo the draw with those numbers:
   - **Wheel:** one number, with *n* = 37.
   - **Keno:** start with the list 1 to 80. Twenty times, take a number with *n* = the length of the list, and move the entry at that position (counting from 0) from the list to the result.
   - **Race:** add up the `weight` of the runners still in the race and take a number with *n* = that total. Go down the runners in order, taking away each one's weight, until the number is less than the next runner's weight. That runner takes the next place. Repeat until all are placed.
   - **Football:** pick the home team's goals in the same way, from its list of weights for 0, 1, 2… goals, and then the away team's.

`test_anyone_can_check_a_round` in [`tests/test_games.py`](tests/test_games.py) does this in a few lines of Python, without using the service's own code.

This proves that a result was fixed before betting started and didn't depend on the bets. It can't prove that nobody at the server knew it: whoever has `GAME_KEY` can.

## Recheck everything

The audit goes through all rounds, bets and money movements while the service keeps running. It redoes every draw, prices and settles every bet again, adds up every account, and compares every finished round with what Nahubet took and paid. It ends with "Everything adds up", or with a list of what is wrong. It checks about 9,000 bets a second.

A bet that "was never confirmed by Nahubet" ended here, but Nahubet didn't accept its result. The server logged the reason at that time. The usual one is that one of the two databases is an older backup than the other.

Someone with full control of both the database and `GAME_KEY` could still rewrite history in a way that adds up. Backups kept somewhere else are what protects against that.

## Many players

We put 10,500 players on it at the same moment, each with their own live stream, betting for 80 seconds:

| | |
|---|---|
| Bets | 9,715 taken, up to 465 in one second |
| Answer to a bet | half within 41 ms, 95% within 0.11 s, 99% within 0.5 s, the slowest 1.0 s |
| Result on the screen | usually 1.4 s after betting closed, 2.0 s at most. One second of that is the pause before the draw |
| Bets paid, and the player told | usually 1.3 s after the end of the round, 1.6 s at most. Every player was told |
| Processors used | the games 0.6 on average and 1.3 in the busiest second, their database 0.4 and 0.9 |
| Memory | two server processes with 235 MB each, the database 130 MB |
| Sent to each player | about 0.2 KB a second |

**This was one laptop with 4 cores** that also played all the players and a stand-in for Nahubet. A server only has the games to run. Nahubet's side was measured on its own: one of its API processes took about 2,000 stakes a second, and these players place about 120.

20,000 players were too many for that laptop: half of the bets took over 3.5 seconds, and most came too late for their round. Nothing was lost or paid wrongly. We expect a server with free processors to manage them, but have not tried it.

The test had two server processes, and was done just before a small change that lets a process send only one group of bets to the database at a time, so that they wait less for each other. The setup above starts four processes (`WORKERS`), to have room for more players. We only tried four with up to 5,000 players, on the same laptop while it was busy with other programs: every bet was right, but the times from those runs say nothing about a server. So before you open the games, run the load test below on the server itself, with a database you can throw away.

A bet takes about 1.1 KB of disk here and 0.6 KB at Nahubet, for good. 10,500 players who bet like this all day would place about ten million bets, so 11 GB and 6 GB a day.

Each server process uses `DB_POOL` + 3 database connections, and `DB_POOL` is 40 divided by the number of processes unless you set it. PostgreSQL allows 100 in total by default. The games need a direct connection to PostgreSQL, not one through a pooler like PgBouncer.

To use more than one machine, start the service on several with the same `DATABASE_URL` and `GAME_KEY`, behind a load balancer. They share the rounds and the clock by themselves.

## Tests

```bash
python -m unittest
```

They start a private PostgreSQL in a temporary folder and never touch your databases. They cover the odds and draws, betting right up to the last moment, many bets at once, a Nahubet that is slow, unreachable or answers nonsense, killing the server in the middle of a rush, a second server taking over, and attempts to tamper with the records.

`python -m tests.load_test --players 10000` puts many players on a server that is already running. It places real bets there, so use one you can throw away, with the stand-in in Nahubet's place.

## What it doesn't do

- **Settle the licence.** Virtual games need the regulator's permission, and it may ask for random numbers that a laboratory has certified. These are not.
- **A page to play on.** This is the server only.
- **Play without Nahubet.** If Nahubet is down, no new bets are taken. Bets that count are paid when it is back.
- **Crash games,** where players cash out in the middle of a round, and bets that combine several rounds.
