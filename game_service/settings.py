"""Everything that is set from outside, through environment variables. example.env explains each one."""
import os
import re
from dataclasses import dataclass, field

from .games import all_games
from .units import amount, parse_amount

GAMES = tuple(g.id for g in all_games())


class BadSetting(Exception):
    """Something in the environment is missing or wrong. The message says what to do about it."""


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)     # with its password, so this is never printed
    game_key: bytes = field(repr=False)       # what every result follows from
    nahubet_url: str                          # where Nahubet's server answers about the players' money
    nahubet_secret: bytes = field(repr=False)  # known to the games and to Nahubet's server only
    bankroll: int                             # what the games may lose in all
    min_stake: int = 10_00
    max_stake: int = 10_000_00
    max_payout: int = 500_000_00  # the most that one player's bets on one round can return
    allowed_origins: tuple = ()   # the websites whose pages may use the games
    games: tuple = GAMES          # the ones on offer. The others get no new rounds

    @classmethod
    def from_env(cls, env=os.environ):
        def get(name, what, pattern=r"\S+"):
            if not re.fullmatch(pattern, env.get(name, "")):
                raise BadSetting(f"Set {name} to {what}.")
            return env[name]

        def money(name, default=None):
            text = env.get(name) or (default is not None and amount(default)) or ""
            try:
                return parse_amount(text)
            except ValueError:
                raise BadSetting(f"Set {name} to an amount in birr, like 100000 or 10.50.") from None

        def names(name, known):
            asked = {n.strip() for n in env.get(name, "").split(",")} - {""}
            if not asked <= set(known):
                raise BadSetting(f"Set {name} to one or more of {', '.join(known)}, or leave it empty for all of them.")
            return tuple(n for n in known if n in asked) or known

        settings = cls(
            get("DATABASE_URL", "a PostgreSQL database, like postgresql://user:password@localhost/database"),
            bytes.fromhex(get("GAME_KEY", "64 random hex digits. This makes some: "
                              'python -c "import secrets; print(secrets.token_hex(32))"', "[0-9a-fA-F]{64}")),
            get("NAHUBET_URL", "the address of Nahubet's server for the games, like http://api:4000/internal/virtuals",
                r"https?://\S+").rstrip("/"),
            get("NAHUBET_SECRET", "the same random text as VIRTUALS_SECRET on Nahubet's server, 32 characters or more",
                r"\S{32,200}").encode(),
            money("BANKROLL"), money("MIN_STAKE", cls.min_stake), money("MAX_STAKE", cls.max_stake),
            money("MAX_PAYOUT", cls.max_payout),
            tuple(o.strip().rstrip("/") for o in env.get("ALLOWED_ORIGINS", "").split(",") if o.strip()),
            names("GAMES", GAMES))
        if not 0 < settings.min_stake <= settings.max_stake <= settings.max_payout:
            raise BadSetting("MIN_STAKE, MAX_STAKE and MAX_PAYOUT must be above 0, each at least the one before it.")
        return settings
