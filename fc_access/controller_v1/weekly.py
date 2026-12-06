"""Weekly book (user 2026-12-06): buy on the weekend low, hold, sell into the midweek high.

Market lows bottom on Saturday, climb from Sunday evening, peak Wednesday to Friday afternoon
and crash on Friday evening (docs/research/tools/weekly.py, three weeks of data). The bot
keeps flipping and adds a weekly book (Romania time):

  Sun 12:00 - Thu 00:00  FLIP          flipping as before
  Thu 00:00 - Fri 18:00  SAVING        no new bids: sales collect coins for Saturday
  Fri 18:00 - Sat 00:00  FRIDAY_CRASH  no new bids while prices fall
  Sat 00:00 - Sun 12:00  WEEKLY_BUY    wins go to the weekly book while it holds at most
                                       ``share`` of all assets (coins + cost of held cards)

A weekly card is listed at the smallest legal tick >= paid * (1 + markup) / 0.95 (+markup
after EA's 5% tax), one tick start, and is never repriced: unsold cards are held at that
price (user: no selling at a loss).
"""
from datetime import datetime, timedelta, timezone

FLIP, SAVING, FRIDAY_CRASH, WEEKLY_BUY = 'FLIP', 'SAVING', 'FRIDAY_CRASH', 'WEEKLY_BUY'
TAX = 0.05


def _last_sunday(year, month):
    d = datetime(year, month + 1, 1, tzinfo=timezone.utc) - timedelta(days=1) if month < 12 else datetime(year, 12, 31, tzinfo=timezone.utc)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def romania(now):
    """UTC -> Romania local time (EET, EEST from the last Sunday of March to the last Sunday
    of October, both switching at 01:00 UTC). No tz database is installed on this host."""
    now = now.astimezone(timezone.utc)
    start = _last_sunday(now.year, 3).replace(hour=1)
    end = _last_sunday(now.year, 10).replace(hour=1)
    return (now + timedelta(hours=3 if start <= now < end else 2)).replace(tzinfo=None)


def phase(now):
    """The weekly phase at a UTC time."""
    t = romania(now)
    day, minutes = t.weekday(), t.hour * 60 + t.minute  # Monday 0 .. Sunday 6
    if day == 5 or day == 6 and minutes < 12 * 60: return WEEKLY_BUY
    if day == 3 or day == 4 and minutes < 18 * 60: return SAVING
    if day == 4: return FRIDAY_CRASH
    return FLIP


def phase_end(now):
    """Seconds until the current phase ends (at least 1)."""
    t = romania(now)
    p = phase(now)
    for step in range(1, 8 * 24 * 60 + 1):
        if phase(now + timedelta(minutes=step)) != p:
            nxt = romania(now + timedelta(minutes=step)).replace(second=0, microsecond=0)
            return max(1.0, (nxt - t).total_seconds())
    return 60.0


def target_price(paid, markup):
    """The buy-now that returns ``markup`` on ``paid`` after EA's tax (not yet a legal tick)."""
    return paid * (1 + markup) / (1 - TAX)


def listing_price(rules, paid, markup):
    """Smallest legal native tick >= target_price, within the card's limits; None if none."""
    target = target_price(paid, markup)
    value = int(-(-target // 1))
    tick = rules.floor(min(value, rules.maximum))
    if tick is None: return None
    if tick < target:
        if tick >= rules.maximum: return None
        upper = rules.above(tick)
        if upper <= tick or upper > rules.maximum: return None
        tick = upper
    return tick


def price_allowed(buy_now, paid, markup):
    """Dispatch-time bound for a weekly listing: at or above the target, at most one large
    native tick (1,000 at 100,000+; 10% below 10,000) above it."""
    target = target_price(paid, markup)
    return target <= buy_now <= max(target * 1.10, target + 1000)


def is_weekly(weekly_cost, paid, coins, held_cost, share):
    """A Saturday win joins the weekly book while that book then holds at most ``share`` of
    all assets: free coins plus the cost of every card held (this one included)."""
    total = coins + held_cost + paid
    return weekly_cost + paid <= share * total
