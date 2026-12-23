"""Money, odds and times, as the service keeps them and as the API shows them.

Money is a whole number of santim (1 birr = 100 santim) and odds are in hundredths (420 means 4.20),
so nothing is ever a rounded float.
"""
import re
from datetime import timezone

AMOUNT = re.compile(r"[0-9]{1,12}(\.[0-9]{1,2})?")


def iso(when):
    return when.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_amount(text):
    """'12.5' -> 1250. ValueError for anything but digits with up to two decimals."""
    if not AMOUNT.fullmatch(text):
        raise ValueError(f"not an amount: {text!r}")
    whole, _, cents = text.partition(".")
    return int(whole) * 100 + int(cents.ljust(2, "0"))


def amount(n):
    """1250 -> '12.50', for money and odds alike."""
    return f"{'-' if n < 0 else ''}{abs(n) // 100}.{abs(n) % 100:02d}"


def payout(stake, odds):
    """What a winning stake returns, stake included, rounded down to a whole santim."""
    return stake * odds // 100
