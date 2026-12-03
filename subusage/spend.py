"""API spend: money formatting, daily spend derived from history, outlooks, and the "All APIs" total.

API providers report either month-to-date spend (OpenAI, Anthropic, DeepInfra…) or the prepaid credit left
(OpenRouter, DeepSeek, fal…). Both are recorded as money samples; this module turns those samples into
per-day spend, a projected month end or "runs out in", and a total across providers. Budgets here are soft
targets for coloring and warnings only: SubUsage never sets or enforces a limit at any vendor.
"""
from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass
from typing import Optional

from .core import UsageWindow, fmt_delta

SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "CNY": "¥", "JPY": "¥"}
RECENT_DAYS = 7           # the burn rate looks at the last week of samples...
MIN_RECENT_S = 6 * 3600   # ...but needs at least six hours of them

MoneySample = tuple[float, float]  # (ts, amount)


def money(v: float, currency: str = "USD") -> str:
    sym = SYMBOLS.get((currency or "USD").upper(), "")
    return f"{sym}{v:,.2f}" if sym else f"{v:,.2f} {currency.upper()}"


def money_short(v: float, currency: str = "USD") -> str:
    """Compact form for tight rows: $12.40, $1,230, ¥49."""
    sym = SYMBOLS.get((currency or "USD").upper(), "")
    text = f"{v:,.0f}" if abs(v) >= 100 else f"{v:,.2f}"
    return f"{sym}{text}" if sym else f"{text} {currency.upper()}"


def month_bounds(now: Optional[dt.datetime] = None) -> tuple[dt.datetime, dt.datetime]:
    """This month in UTC (what the vendors' month-to-date figures use)."""
    now = now or dt.datetime.now(dt.timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    nxt = (start + dt.timedelta(days=32)).replace(day=1)
    return start, nxt


def day_start(ts: float) -> float:
    """Local midnight of the day containing ts (days in charts follow the user's clock)."""
    d = dt.datetime.fromtimestamp(ts)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def deltas(samples: list[MoneySample], kind: str) -> list[tuple[float, float]]:
    """(ts, amount spent since the previous sample) for a cumulative spend or a declining balance series.

    Spend series reset to ~0 on the 1st: a drop means a new month, and the new value is spend since the reset.
    Balance series go down as you spend and jump up on a top-up; top-ups don't count as spend."""
    out: list[tuple[float, float]] = []
    prev: Optional[float] = None
    for t, a in samples:
        if prev is not None:
            if kind == "balance":
                d = prev - a
                out.append((t, d if d > 0 else 0.0))
            else:
                d = a - prev
                out.append((t, a if d < -0.005 else max(0.0, d)))
        prev = a
    return out


def daily(samples: list[MoneySample], kind: str, days: int, now: Optional[float] = None) -> list[tuple[float, float]]:
    """Spend per local day for the last `days` days, oldest first: [(day_start, amount)]."""
    now = now or time.time()
    today = day_start(now)
    buckets = {today - i * 86400: 0.0 for i in range(days)}
    for t, d in deltas(samples, kind):
        k = day_start(t)
        if k in buckets:
            buckets[k] += d
    return sorted(buckets.items())


def daily_for(w: UsageWindow, samples: list[MoneySample], days: int, now: Optional[float] = None) -> list[tuple[float, float]]:
    """Per-day spend for a row: the vendor's own daily figures when the provider supplies them (exact, and
    available from the first poll), otherwise derived from SubUsage's readings."""
    now = now or time.time()
    if w.daily:
        today = day_start(now)
        buckets = {today - i * 86400: 0.0 for i in range(days)}
        for d, a in w.daily:
            if d in buckets:
                buckets[d] += a
        if any(buckets.values()) or len(samples) < 2:
            return sorted(buckets.items())
    return daily(samples, w.kind, days, now)


def spent_since(samples: list[MoneySample], kind: str, since: float) -> float:
    return sum(d for t, d in deltas(samples, kind) if t >= since)


def spend_rate(samples: list[MoneySample], kind: str, now: Optional[float] = None) -> Optional[float]:
    """Recent spend in currency units per second, from the last RECENT_DAYS of samples; None if too few."""
    now = now or time.time()
    recent = [s for s in samples if s[0] >= now - RECENT_DAYS * 86400]
    if len(recent) < 2 or recent[-1][0] - recent[0][0] < MIN_RECENT_S:
        return None
    span = recent[-1][0] - recent[0][0]
    return spent_since(recent, kind, recent[0][0]) / span if span > 0 else None


@dataclass
class Outlook:
    """Where a money row is heading."""
    per_day: float                      # recent spend per day
    month_end: Optional[float] = None   # spend rows: projected total on the 1st
    runs_out_at: Optional[float] = None  # balance rows: epoch when the credit reaches 0
    over_by: Optional[float] = None     # spend rows with a budget: projected amount over it
    source: str = ""                    # "recent" | "average"

    @property
    def at_risk(self) -> bool:
        return (self.over_by is not None and self.over_by > 0) or (
            self.runs_out_at is not None and self.runs_out_at - time.time() < 7 * 86400)

    def summary(self, currency: str = "USD", now: Optional[float] = None) -> str:
        now = now or time.time()
        if self.runs_out_at is not None:
            return f"~{money(self.per_day, currency)}/day · lasts ~{fmt_delta(self.runs_out_at - now)}"
        if self.month_end is not None:
            s = f"~{money(self.month_end, currency)} by month end"
            if self.over_by is not None and self.over_by > 0:
                s += f" · {money(self.over_by, currency)} over budget"
            return s
        return f"~{money(self.per_day, currency)}/day"


def outlook(w: UsageWindow, samples: list[MoneySample], now: Optional[float] = None) -> Optional[Outlook]:
    """Projection for a money row from its history; None when there's nothing to say yet."""
    if not w.is_money:
        return None
    now = now or time.time()
    rate, source = spend_rate(samples, w.kind, now), "recent"
    if w.daily and len(w.daily) >= 2:
        # Vendor-supplied days: the average over the last week of completed days (today is usually partial).
        last = [a for d, a in w.daily if d < day_start(now)][-RECENT_DAYS:]
        if last:
            rate, source = sum(last) / (len(last) * 86400), "recent"
    if w.kind == "spend":
        if rate is None and w.resets_at and w.length_s:
            elapsed = w.length_s - (w.resets_at - now)
            if elapsed < MIN_RECENT_S:
                return None
            rate, source = (w.amount or 0.0) / elapsed, "average"
        if rate is None:
            return None
        left = max(0.0, (w.resets_at or now) - now)
        end = (w.amount or 0.0) + rate * left
        over = end - w.limit if w.limit else None
        return Outlook(rate * 86400, month_end=end, over_by=over, source=source)
    if rate is None:
        return None
    if rate <= 0:
        return Outlook(0.0, source=source)
    return Outlook(rate * 86400, runs_out_at=now + (w.amount or 0.0) / rate, source=source)


@dataclass
class Total:
    """Spend this month across API providers, one per currency."""
    currency: str
    amount: float                       # spent so far this month
    projected: Optional[float]          # month end, when every contributor has an outlook
    parts: list[tuple[str, float]]      # (provider name, amount this month)
    limit: Optional[float] = None       # the overall soft budget, if set

    @property
    def used_pct(self) -> Optional[float]:
        return min(100.0, self.amount / self.limit * 100) if self.limit else None

    @property
    def over_by(self) -> Optional[float]:
        return (self.projected - self.limit) if self.limit and self.projected is not None else None


def month_total(rows: list[tuple[str, UsageWindow, list[MoneySample], Optional[Outlook]]],
                budget: Optional[float] = None, now: Optional[float] = None) -> list[Total]:
    """Combine money rows into per-currency totals. Spend rows count month-to-date directly; balance rows
    count what history says was spent since the 1st (their balance isn't a month figure)."""
    now = now or time.time()
    start, end = (b.timestamp() for b in month_bounds())
    by_cur: dict[str, Total] = {}
    for name, w, samples, ol in rows:
        if not w.is_money:
            continue
        cur = (w.currency or "USD").upper()
        if w.kind == "spend":
            amt = w.amount or 0.0
            proj = ol.month_end if ol else None
        else:
            amt = spent_since(samples, "balance", start)
            proj = amt + ol.per_day * max(0.0, end - now) / 86400 if ol else None
        t = by_cur.setdefault(cur, Total(cur, 0.0, 0.0, [], budget if cur == "USD" else None))
        t.amount += amt
        t.parts.append((name, amt))
        t.projected = (t.projected + proj) if (t.projected is not None and proj is not None) else None
    out = sorted(by_cur.values(), key=lambda t: (t.currency != "USD", t.currency))
    for t in out:
        t.parts.sort(key=lambda x: -x[1])
    return out
