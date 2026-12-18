"""A card whose low reads far above its own recorded search lows is not bid on
(live 2026-12-16 07:50: bronze keeper 50412366 read 2,200 on a thin page against a
200 median over 39 searches; won at 1,800, worth ~200). Offline synthetic EA."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]; sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
from controller_policy_fixture import Harness
from test_005_market_data import rebuild
from fc_access.controller_v1 import controller as C
from fc_access.controller_v1.market_data import MarketData


class LowHistory(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def harness(self, lows=(), ago=3600.):
        """A policy harness whose card 123 has ``lows`` recorded ``ago`` seconds back."""
        path = self.dir/f'p{len(list(self.dir.iterdir()))}'; path.mkdir()
        h = Harness(path, 3); self.addCleanup(h.close)
        m = MarketData(path/'market.sqlite3'); self.addCleanup(m.close)
        rebuild(h, m)
        now = h.controller.now().timestamp()
        for p in lows: m.record(123, now-ago, 'quote', [p])
        return h

    def quoted_low(self):
        h = self.harness()
        h.controller._acquire()
        lows = {m['resale_price'] for m in h.controller.journal.members()}
        self.assertEqual(len(lows), 1)
        return lows.pop()

    def test_a_low_far_above_the_cards_recorded_lows_is_not_bid_on(self):
        low = self.quoted_low()
        h = self.harness([low//10]*39)
        h.controller._acquire()
        self.assertEqual(h.calls('bid'), [])
        metric, = h.metrics('LOW_ABOVE_HISTORY')
        self.assertEqual((metric['definition_id'], metric['low'], metric['median']), (123, low, low//10))

    def test_a_low_in_line_with_the_cards_history_is_bid_on(self):
        low = self.quoted_low()
        for median in (low, low*2, int(low/1.49)+1):
            h = self.harness([median]*10)
            h.controller._acquire()
            self.assertEqual(len(h.calls('bid')), 3, median)
            self.assertEqual(h.metrics('LOW_ABOVE_HISTORY'), [])

    def test_exactly_the_ratio_is_blocked(self):
        low = self.quoted_low()
        h = self.harness([int(low/C.LOW_HISTORY_RATIO)]*10)  # prices are whole coins
        h.controller._acquire()
        self.assertEqual(h.calls('bid'), [])

    def test_a_few_outliers_do_not_move_the_median(self):
        low = self.quoted_low()
        h = self.harness([low//10]*37+[low]*2)
        h.controller._acquire()
        self.assertEqual(h.calls('bid'), [])

    def test_too_little_history_means_no_check(self):
        low = self.quoted_low()
        h = self.harness([low//10]*(C.LOW_HISTORY_MIN-1))
        h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 3)

    def test_recent_and_old_lows_are_left_out(self):
        low = self.quoted_low()
        recent = self.harness([low//10]*10, ago=C.LOW_HISTORY_GAP-60)
        recent.controller._acquire()
        self.assertEqual(len(recent.calls('bid')), 3, 'the last 30 minutes may hold the same bad page')
        old = self.harness([low//10]*10, ago=C.LOW_HISTORY_SPAN+60)
        old.controller._acquire()
        self.assertEqual(len(old.calls('bid')), 3, 'older than two days')

    def test_without_market_data_or_when_it_fails_trading_is_unchanged(self):
        path = self.dir/'bare'; path.mkdir()
        h = Harness(path, 3); self.addCleanup(h.close)
        h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 3)
        h2 = self.harness([1]*39)
        def broken(*a, **k): raise RuntimeError('disk')
        h2.controller.market_data.lows = broken
        h2.controller._acquire()
        self.assertEqual(len(h2.calls('bid')), 3)

    def test_lows_reads_only_the_window_and_sources(self):
        path = self.dir/'m'; path.mkdir()
        m = MarketData(path/'market.sqlite3'); self.addCleanup(m.close)
        m.record(5, 10., 'quote', [300, 900]); m.record(5, 20., 'quote', [400])
        m.record(5, 30., 'quote', [500]); m.record(5, 15., 'held', [100]); m.record(6, 15., 'quote', [50])
        self.assertEqual(sorted(m.lows(5, 10., 30.)), [300, 400])
        self.assertEqual(sorted(m.lows(5, 0., 40., ('quote', 'held'))), [100, 300, 400, 500])


if __name__ == '__main__': unittest.main(verbosity=2)
