"""API spend: money math, daily spend from history, outlooks, totals, and the money history table."""
import datetime as dt
import time
import unittest

from subusage import history, spend
from subusage.core import Snapshot, UsageWindow

from .helpers import HomeTestCase

D = 86400


def spend_row(amount, limit=None, now=None, currency="USD"):
    now = now or time.time()
    start, end = spend.month_bounds(dt.datetime.fromtimestamp(now, dt.timezone.utc))
    return UsageWindow("Spend (mo)", (amount / limit * 100) if limit else None, end.timestamp(),
                       (end - start).total_seconds(), "", amount=amount, currency=currency, kind="spend", limit=limit)


def balance_row(amount, limit=None):
    return UsageWindow("Credit", ((limit - amount) / limit * 100) if limit else None, None, None, "",
                       amount=amount, currency="USD", kind="balance", limit=limit)


class MoneyMathTests(unittest.TestCase):
    def test_money_formats(self):
        self.assertEqual(spend.money(1234.5), "$1,234.50")
        self.assertEqual(spend.money(3, "CNY"), "¥3.00")
        self.assertEqual(spend.money(3, "CHF"), "3.00 CHF")
        self.assertEqual(spend.money_short(12.4), "$12.40")
        self.assertEqual(spend.money_short(1230.4), "$1,230")

    def test_deltas_spend_resets_on_the_first(self):
        samples = [(1, 10.0), (2, 12.5), (3, 12.5), (4, 0.4), (5, 1.0)]   # month rolled over between 3 and 4
        self.assertEqual(spend.deltas(samples, "spend"), [(2, 2.5), (3, 0.0), (4, 0.4), (5, 0.6)])

    def test_deltas_balance_ignores_topups(self):
        samples = [(1, 20.0), (2, 18.0), (3, 48.0), (4, 47.0)]            # +30 top-up at 3
        self.assertEqual(spend.deltas(samples, "balance"), [(2, 2.0), (3, 0.0), (4, 1.0)])

    def test_daily_buckets_local_days(self):
        now = time.time()
        today = spend.day_start(now)
        samples = [(today - 2 * D + 3600, 1.0), (today - 2 * D + 7200, 2.0),   # +1 two days ago
                   (today - D + 3600, 5.0),                                   # +3 yesterday
                   (today + 60, 5.5)]                                         # +0.5 today
        days = spend.daily(samples, "spend", 3, now)
        self.assertEqual([d for d, _a in days], [today - 2 * D, today - D, today])
        self.assertEqual([round(a, 2) for _d, a in days], [1.0, 3.0, 0.5])
        self.assertAlmostEqual(spend.spent_since(samples, "spend", today - D), 3.5)

    def test_outlook_spend_recent_rate_and_budget(self):
        now = time.time()
        samples = [(now - 2 * D, 10.0), (now - D, 12.0), (now, 14.0)]       # $2/day
        w = spend_row(14.0, now=now)
        ol = spend.outlook(w, samples, now)
        self.assertIsNotNone(ol)
        self.assertAlmostEqual(ol.per_day, 2.0, places=3)
        self.assertEqual(ol.source, "recent")
        left_days = (w.resets_at - now) / D
        self.assertAlmostEqual(ol.month_end, 14 + 2 * left_days, places=2)
        self.assertIsNone(ol.over_by)
        self.assertFalse(ol.at_risk)
        self.assertIn("by month end", ol.summary("USD", now))
        tight = spend_row(14.0, limit=15.0, now=now)
        ol2 = spend.outlook(tight, samples, now)
        self.assertGreater(ol2.over_by, 0)
        self.assertTrue(ol2.at_risk)
        self.assertIn("over budget", ol2.summary("USD", now))

    def test_outlook_spend_falls_back_to_month_average(self):
        # Pick a moment 10 days into a month, with no history: average = amount / elapsed.
        now = spend.month_bounds()[0].timestamp() + 10 * D
        w = spend_row(20.0, now=now)
        ol = spend.outlook(w, [], now)
        self.assertEqual(ol.source, "average")
        self.assertAlmostEqual(ol.per_day, 2.0, places=3)
        # ...but not in the first hours of a month: nothing to say yet.
        self.assertIsNone(spend.outlook(spend_row(0.1, now=now - 10 * D + 60), [], now - 10 * D + 60))

    def test_outlook_balance_runs_out(self):
        now = time.time()
        samples = [(now - 2 * D, 10.0), (now - D, 8.0), (now, 6.0)]        # $2/day down
        ol = spend.outlook(balance_row(6.0), samples, now)
        self.assertAlmostEqual(ol.per_day, 2.0, places=3)
        self.assertAlmostEqual((ol.runs_out_at - now) / D, 3.0, places=2)
        self.assertTrue(ol.at_risk)                                        # under a week left
        self.assertIn("lasts ~", ol.summary("USD", now))
        self.assertIsNone(spend.outlook(balance_row(6.0), samples[-1:], now))  # one sample: no rate
        flat = spend.outlook(balance_row(6.0), [(now - D, 6.0), (now, 6.0)], now)
        self.assertEqual((flat.per_day, flat.runs_out_at), (0.0, None))

    def test_month_total_mixes_spend_and_balance(self):
        now = time.time()
        start = spend.month_bounds()[0].timestamp()
        # Balance provider: history shows $3 spent since the 1st (and a $1 top-up that doesn't count).
        bal_samples = [(start - D, 30.0), (start + 1, 30.0), (start + 2, 28.0), (start + 3, 29.0), (start + 4, 28.0)]
        rows = [("OpenAI API", spend_row(12.0, now=now), [], None),
                ("Anthropic API", spend_row(8.0, now=now), [], spend.Outlook(1.0, month_end=20.0)),
                ("OpenRouter", balance_row(28.0), bal_samples, None),
                ("Moonshot", spend_row(5.0, now=now, currency="CNY"), [], None)]
        totals = spend.month_total(rows, budget=50.0, now=now)
        self.assertEqual([t.currency for t in totals], ["USD", "CNY"])
        usd = totals[0]
        self.assertAlmostEqual(usd.amount, 23.0)
        self.assertIsNone(usd.projected)                                   # not every part has an outlook
        self.assertEqual(usd.limit, 50.0)
        self.assertAlmostEqual(usd.used_pct, 46.0)
        self.assertEqual([n for n, _a in usd.parts], ["OpenAI API", "Anthropic API", "OpenRouter"])
        self.assertIsNone(totals[1].limit)                                 # the overall budget is USD only
        full = spend.month_total([("A", spend_row(10.0, now=now), [], spend.Outlook(1.0, month_end=30.0)),
                                  ("B", spend_row(5.0, now=now), [], spend.Outlook(1.0, month_end=25.0))],
                                 budget=50.0, now=now)[0]
        self.assertEqual((full.projected, full.over_by), (55.0, 5.0))


class MoneyHistoryTests(HomeTestCase):
    def test_record_series_rows_prune_clear(self):
        key = history.provider_key("openai_api", "OpenAI API")
        snap = Snapshot(windows=[spend_row(4.5), UsageWindow("Other", 10.0)], fetched_at=self.now)
        history.record(key, snap)
        history.record(key, Snapshot(windows=[spend_row(5.0)]), ts=self.now + 60)
        history.record(key, Snapshot(windows=[spend_row(1.0)]), ts=self.now - 500 * 86400)   # ancient
        self.assertEqual(history.money_series(key, "Spend (mo)", 0),
                         [(self.now - 500 * 86400, 1.0), (self.now, 4.5), (self.now + 60, 5.0)])
        self.assertEqual([r[1] for r in history.series(key, "Other", 0)], [10.0])   # % samples still recorded
        self.assertEqual(history.series(key, "Spend (mo)", 0), [])                 # no % without a budget
        rows = history.money_rows(0)
        self.assertEqual([(k, lb, c, kd, len(s)) for k, lb, c, kd, s in rows],
                         [(key, "Spend (mo)", "USD", "spend", 3)])
        history.rename_key(key, "openai_api:Work")
        self.assertEqual(len(history.money_series("openai_api:Work", "Spend (mo)", 0)), 3)
        history.prune()
        self.assertEqual(len(history.money_series("openai_api:Work", "Spend (mo)", 0)), 2)
        history.clear()
        self.assertEqual(history.money_rows(0), [])

    def test_budgeted_row_records_both(self):
        key = history.provider_key("deepinfra", "DeepInfra")
        history.record(key, Snapshot(windows=[spend_row(5.0, limit=20.0)], fetched_at=self.now))
        self.assertEqual([r[1] for r in history.series(key, "Spend (mo)", 0)], [25.0])
        self.assertEqual(history.money_series(key, "Spend (mo)", 0), [(self.now, 5.0)])
