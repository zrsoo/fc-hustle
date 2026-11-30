"""Full market data collection (--collect) in the relist-only mode: price ladders,
listing outcomes, discovery without bids and the card universe. Offline synthetic EA."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]; sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
from controller_policy_fixture import Harness
from native_price_fixture import auction
from fc_access.controller_v1.config import ControllerConfig
from fc_access.controller_v1.controller import Controller
from fc_access.controller_v1.market_data import MarketData
from fc_access.controller_v1 import collector as col


class Ticks(unittest.TestCase):
    def test_steps_and_neighbours(self):
        self.assertEqual([col.step(p) for p in (900, 1000, 9900, 10000, 49750, 50000, 99500, 100000)],
                         [50, 100, 100, 250, 250, 500, 500, 1000])
        self.assertEqual([col.below(p) for p in (1000, 1100, 10000, 10250, 50000, 150)], [950, 1000, 9900, 10000, 49750, 150])
        self.assertEqual([col.floor_tick(p) for p in (1049, 10249, 52600)], [1000, 10000, 52500])


class Collect(unittest.TestCase):
    def make(self, **values):
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        h = Harness(path, 3); self.addCleanup(h.close)
        market = MarketData(path/'market.sqlite3'); self.addCleanup(market.close)
        h.config = replace(h.config, relist_only=True, collect=True, **values)
        h.controller = Controller(h.store, h.adapter, h.cache, config=h.config, ids=h.ids, clock=h.clock.clock,
                                  sleep=h.clock.sleep, market=market)
        h.controller.ids = h.controller.prices.command_ids = h.controller.pricing.command_ids = h.ids
        h.controller.resume()
        h.ea.offers = [auction(123, p, 2000+k) for k, p in enumerate((14000, 12500, 11750, 13000))]
        return h, market

    def rows(self, m, sql, *a):
        return list(m.db.execute(sql, a))

    def collect(self, h):
        self.assertTrue(h.controller._acquisition_hold())

    def test_discovery_ladder_and_follow_without_bids(self):
        h, m = self.make()
        self.collect(h); self.collect(h)  # relist-only maintains first, then collects
        self.assertEqual(h.calls('bid'), [])
        purposes = [c['command']['params']['purpose'] for c in h.calls('search')]
        self.assertIn('discovery', purposes)
        # Discovery: every auction it shows is followed, and its cards join the universe.
        disc = self.rows(m, "SELECT trade_id,status FROM followed_v1 WHERE source='discovery'")
        self.assertEqual(len(disc), 3); self.assertTrue(all(s == 'open' for _, s in disc))
        self.assertEqual(self.rows(m, 'SELECT definition_id FROM universe_v1'), [(123,)])
        # Ladder: the true cheapest buy-now below the first page's, and the depth above it.
        lad = self.rows(m, 'SELECT page_low,true_low,n5,n10 FROM ladder_v1 WHERE definition_id=123')
        self.assertEqual(len(lad), 1)
        self.assertEqual(lad[0][1], 11750)
        # +5%: max buy-now 12337 -> 12250, only 11750; +10%: 12925 -> 12750, 11750 and 12500.
        self.assertEqual(lad[0][2:], (1, 2))
        # Under a page within +10%: that one search gives the true low and both depths.
        self.assertEqual(self.rows(m, 'SELECT steps,searches,more5,more10 FROM ladder_v1'), [(0, 2, 0, 0)])
        self.assertTrue(h.metrics('COLLECT'))

    def test_a_crowded_card_walks_down_and_counts_its_depth(self):
        h, m = self.make()
        h.ea.offers = [auction(123, 11500+250*(k % 2), 3000+k) for k in range(20)] + [auction(123, 11000, 2999)]
        self.collect(h); self.collect(h)
        # A full page (21) within +10% of the first page's low: walk down (none cheaper),
        # count +5% (11550 -> 11500: 11 listings) and reuse the +10% search.
        lad = self.rows(m, 'SELECT page_low,true_low,steps,n5,more5,n10,more10,searches FROM ladder_v1')
        self.assertEqual(lad, [(11000, 11000, 1, 11, 0, 21, 1, 4)])

    def paged(self, h):
        """EA shows at most a page (21): here the most expensive, so the unfiltered
        first page misses the cheap listings."""
        shared = h.ea.shared
        def page(c, at):
            v = shared(c, at); p = c['params']
            if c['operation'] == 'search' and p.get('purpose') == 'pricing':
                rows = v['result']['auctions']; rows.sort(key=lambda r: -r['buy_now_price']); del rows[21:]
            return v
        h.ea.shared = page

    def depth_searches(self, h):
        return sorted(c['command']['params'].get('max_buy') for c in h.calls('search')
                      if c['command']['params']['purpose'] == 'pricing' and c['command']['params'].get('max_buy'))

    def test_a_walked_down_low_takes_both_depths_from_one_search_when_it_is_not_full(self):
        h, m = self.make(); self.paged(h)
        crowd = [auction(123, 12000, 4000+k) for k in range(21)]
        cheap = [auction(123, p, 3000+k) for k, p in enumerate((10000, 10250, 10500, 10750))]
        h.ea.offers = crowd + cheap
        self.collect(h); self.collect(h)
        # Page low 12000; +10% (13200 -> 13000) is full: walk down to 10000. +10% of
        # 10000 (11000) holds the four cheap ones only, all within one page: +5% (10500)
        # is counted from it (10000, 10250, 10500), with no search of its own.
        lad = self.rows(m, 'SELECT page_low,true_low,n5,more5,n10,more10 FROM ladder_v1')
        self.assertEqual(lad, [(12000, 10000, 3, 0, 4, 0)])
        self.assertNotIn(10500, self.depth_searches(h), 'no separate +5% search')
        self.assertIn(11000, self.depth_searches(h))

    def test_a_full_depth_page_still_counts_five_percent_with_its_own_search(self):
        h, m = self.make(); self.paged(h)
        crowd = [auction(123, 12000, 4000+k) for k in range(21)]
        cheap = [auction(123, 10000+250*(k % 3), 3000+k) for k in range(22)]
        h.ea.offers = crowd + cheap
        self.collect(h); self.collect(h)
        lad = self.rows(m, 'SELECT true_low,more10 FROM ladder_v1')
        self.assertEqual(lad, [(10000, 1)])
        self.assertIn(10500, self.depth_searches(h), '+10% full: +5% needs its own search')

    def bargain(self, h, *listings):
        """Listings (price, number, pages): each is bought once that many pricing pages showed it."""
        left = {f'trade:{n:024x}': k for _, n, k in listings}
        h.ea.offers = h.ea.offers + [auction(123, p, n) for p, n, _ in listings]
        shared = h.ea.shared
        def page(c, at):
            v = shared(c, at)
            if c['operation'] == 'search' and c['params'].get('purpose') == 'pricing':
                for r in v['result']['auctions']:
                    if r['trade_id'] in left: left[r['trade_id']] -= 1
                h.ea.offers = [o for o in h.ea.offers if left.get(o['trade_id'], 1) > 0]
            return v
        h.ea.shared = page

    LADDER = 'SELECT page_low,true_low,settled_low,n5,more5,n10,more10 FROM ladder_v1'

    def crowded(self, h):
        self.paged(h)
        h.ea.offers = [auction(123, 12000, 4000+k) for k in range(21)] +                       [auction(123, p, 3000+k) for k, p in enumerate((10000, 10250, 10500, 10750))]

    def test_a_bargain_gone_before_counting_leaves_depth_from_the_next_listing(self):
        h, m = self.make(); self.crowded(h); self.bargain(h, (6000, 2500, 1))
        self.collect(h); self.collect(h)
        # The walk finds 6000, then it is bought: +10% of it (6600) is empty. Counted
        # from 10000: 10000, 10250, 10500 within +5%, 10750 too within +10%.
        self.assertEqual(self.rows(m, self.LADDER), [(12000, 6000, 10000, 3, 0, 4, 0)])

    def test_a_bargain_still_on_offer_settles_at_itself(self):
        h, m = self.make(); self.crowded(h); self.bargain(h, (6000, 2500, 99))
        self.collect(h); self.collect(h)
        self.assertEqual(self.rows(m, self.LADDER), [(12000, 6000, 6000, 1, 0, 1, 0)])

    def test_two_bargains_gone_in_turn_take_two_recounts(self):
        h, m = self.make(); self.crowded(h)
        # Both are bought after the walk step that shows them: each recount finds its base gone.
        self.bargain(h, (6000, 2500, 1), (8000, 2501, 1))
        self.collect(h); self.collect(h)
        (row,) = self.rows(m, self.LADDER)
        self.assertEqual(row[1:3], (6000, 10000)); self.assertEqual(row[3:], (3, 0, 4, 0))

    def test_depth_is_left_empty_when_no_base_can_be_settled(self):
        h, m = self.make(); self.crowded(h)
        # Every listing the recounts try is gone by the time they count it.
        self.bargain(h, *[(6000+500*k, 2500+k, 1) for k in range(6)])
        shared = h.ea.shared
        def emptied(c, at):
            v = shared(c, at)
            if c['operation'] == 'search' and c['params'].get('purpose') == 'pricing' and                     any(o['buy_now_price'] < 10000 for o in h.ea.offers) is False:
                h.ea.offers = []
            return v
        h.ea.shared = emptied
        self.collect(h); self.collect(h)
        (row,) = self.rows(m, self.LADDER)
        self.assertIsNotNone(row[1], 'the cheapest listing seen is still recorded')
        self.assertEqual(row[2:], (None,)*5, 'no settled low and no depth, rather than a wrong count')

    def cached(self, h):
        """EA answers a pricing search it was just asked from its copy."""
        shared, copies = h.ea.shared, {}
        def page(c, at):
            v = shared(c, at)
            if c['operation'] == 'search' and c['params'].get('purpose') == 'pricing':
                key = c['params'].get('max_buy')
                v['result']['auctions'] = list(copies.setdefault(key, list(v['result']['auctions'])))
            return v
        h.ea.shared = page

    def crowded_with_cache(self, h):
        # 12000s, then 11250s, then four cheap listings and the bargain, all in pages full enough
        # to walk down; the walk asks max 11000 for the cheap ones, where a recount asks again.
        self.paged(h)
        h.ea.offers = [auction(123, 12000, 4000+k) for k in range(21)] + [auction(123, 11250, 4100+k) for k in range(21)] +                       [auction(123, p, 3000+k) for k, p in enumerate((10000, 10250, 10500, 10750))]
        self.bargain(h, (6000, 2500, 1)); self.cached(h)

    def test_a_listing_shown_gone_is_not_back_from_a_cached_page(self):
        h, m = self.make(); self.crowded_with_cache(h)
        self.collect(h); self.collect(h)
        (row,) = self.rows(m, self.LADDER)
        self.assertEqual(row[1:4], (6000, 10000, 3), 'the bargain is gone for good, 10000/10250/10500 within +5%')

    def test_a_listing_shown_gone_is_not_back_from_someone_elses_cached_page(self):
        # EA can answer a search this ladder never made from a copy another user's search left.
        h, m = self.make(); self.crowded(h)
        bargain = auction(123, 6000, 2500); shared = h.ea.shared
        h.ea.offers = h.ea.offers + [bargain]; state = {'bought': False, 'proven': False}
        def page(c, at):
            v = shared(c, at); p = c['params']
            if c['operation'] != 'search' or p.get('purpose') != 'pricing': return v
            mb = p.get('max_buy'); rows = v['result']['auctions']
            if mb == 6600: state['proven'] = True  # the recount of the bargain finds it gone
            if state['proven'] and mb and mb > 6600 and not any(r['trade_id'] == bargain['trade_id'] for r in rows): rows.insert(0, bargain)
            if not state['bought'] and any(r['trade_id'] == bargain['trade_id'] for r in rows) and mb and mb < 12000:
                state['bought'] = True; h.ea.offers = [o for o in h.ea.offers if o is not bargain]
            return v
        h.ea.shared = page
        self.collect(h); self.collect(h)
        self.assertTrue(state['proven'], 'the scenario reached the recount')
        self.assertEqual(self.rows(m, self.LADDER), [(12000, 6000, 10000, 3, 0, 4, 0)])

    def test_no_depth_search_repeats_a_search_of_the_same_ladder(self):
        h, m = self.make(); self.crowded_with_cache(h)
        self.collect(h); self.collect(h)
        asked = self.depth_searches(h)
        self.assertEqual(len(asked), len(set(asked)), asked)

    def test_depth_is_left_empty_when_nothing_is_left_on_offer(self):
        h, m = self.make(); h.ea.offers = []
        self.bargain(h, (9000, 2500, 1))
        self.collect(h); self.collect(h)
        self.assertEqual(self.rows(m, self.LADDER), [(9000, 9000, None, None, None, None, None)])

    def test_a_first_page_low_gone_before_the_wide_search_is_not_the_base(self):
        h, m = self.make(); self.bargain(h, (11500, 2500, 1))
        # Discovery shows no pricing page, so the ladder's first page is the one that shows it.
        self.collect(h); self.collect(h)
        (row,) = self.rows(m, self.LADDER)
        self.assertEqual(row[:3], (11500, 11500, 11750))
        # 11750: alone within +5% (12250); with 12500 within +10% (12750).
        self.assertEqual(row[3:], (1, 0, 2, 0))

    def test_a_full_page_lacking_a_listing_does_not_show_it_gone(self):
        h, m = self.make(); self.paged(h)
        # Both depth pages show the 21 dearest in range: the cheapest is on offer but on neither.
        h.ea.offers = [auction(123, 11500, 4000+k) for k in range(21)] + [auction(123, 11000, 2999)]
        self.collect(h); self.collect(h)
        (row,) = self.rows(m, self.LADDER)
        self.assertEqual(row[1:3], (11000, 11000), 'still the base')
        self.assertEqual((row[4], row[6]), (1, 1), 'both pages were full')
        self.assertEqual((row[3], row[5]), (22, 22), 'the 21 shown and the base, which neither page showed')

    def test_an_older_database_gains_the_settled_low_and_keeps_its_rows(self):
        h, m = self.make()
        m.db.execute('DROP TABLE IF EXISTS ladder_v1')
        m.db.execute('CREATE TABLE ladder_v1(definition_id INTEGER NOT NULL, at REAL NOT NULL, page_low INTEGER, true_low INTEGER, '
                     'steps INTEGER NOT NULL, n5 INTEGER, more5 INTEGER, n10 INTEGER, more10 INTEGER, searches INTEGER NOT NULL)')
        m.db.execute('INSERT INTO ladder_v1 VALUES(9,1.0,100,100,0,1,0,1,0,2)'); m.db.commit()
        col.Collector(h.controller); col.Collector(h.controller)
        self.assertEqual(self.rows(m, 'SELECT definition_id,true_low,n5,settled_low FROM ladder_v1'), [(9, 100, 1, None)])

    def test_ladder_pages_feed_up_to_ten_follows_each_and_depth_pages_too(self):
        h, m = self.make()
        h.ea.offers = [auction(123, 11500+250*(k % 2), 3000+k) for k in range(20)] + [auction(123, 11000, 2999)]
        self.collect(h); self.collect(h)
        by = dict(self.rows(m, "SELECT source,count(*) FROM followed_v1 WHERE source!='discovery' GROUP BY source"))
        self.assertEqual(by['index'], col.FOLLOW_PER_PAGE, 'ten from the first page')
        self.assertGreater(by.get('depth', 0), 0, 'more from the depth pages, at no extra search')
        self.assertLessEqual(by['index']+by['depth'], 21, 'each listing followed once')
        cheapest = self.rows(m, "SELECT 1 FROM followed_v1 WHERE trade_id=?", f'trade:{2999:024x}')
        self.assertEqual(cheapest, [(1,)], 'the cheapest listing is always among those followed')

    def test_every_card_gets_one_ladder_an_hour_and_no_scans_between(self):
        h, m = self.make()
        self.collect(h); self.collect(h)
        c = h.controller.collector
        self.assertEqual(c.targets(), [])
        h.clock.value += 3700
        self.assertEqual(c.targets(), [(123, 'ladder', 'index')])
        self.assertEqual({s for (s,) in self.rows(m, 'SELECT source FROM samples_v1')}, {'index'})
        self.assertEqual(len(self.rows(m, 'SELECT 1 FROM samples_v1')), 1, 'one page sample, from the ladder')

    def test_followed_listings_end_sold_expired_or_missing(self):
        h, m = self.make()
        self.collect(h); self.collect(h)
        # The auctions end: one sold, one expired; the ladder's offers are gone (missing).
        h.ea.rows[0].update(trade_state='closed', current_bid=14000, bid_state='outbid', expires=-1)
        h.ea.rows[1].update(trade_state='expired', expires=-1)
        h.ea.rows[2].update(expires=200)  # still running
        h.clock.value += 4000; h.ea.offers = []
        for _ in range(4): self.collect(h)
        out = dict(self.rows(m, "SELECT trade_id,status FROM followed_v1 WHERE source='discovery'"))
        self.assertEqual(out[h.ea.rows[0]['trade_id']], 'sold')
        self.assertEqual(out[h.ea.rows[1]['trade_id']], 'expired')
        self.assertIn(out[h.ea.rows[2]['trade_id']], ('open', 'sold', 'expired'))
        sold = self.rows(m, "SELECT final_bid FROM followed_v1 WHERE trade_id=?", h.ea.rows[0]['trade_id'])
        self.assertEqual(sold, [(14000,)])
        others = {s for (s,) in self.rows(m, "SELECT status FROM followed_v1 WHERE source!='discovery'")}
        self.assertTrue(others <= {'missing', 'open'})
        self.assertEqual(h.calls('bid'), [])

    def test_a_bidding_war_is_followed_until_it_ends(self):
        # Live 2026-11-23: bids near the end kept pushing auctions' end back; after
        # 6 checks they were marked stale and their final price was never seen.
        h, m = self.make()
        self.collect(h); self.collect(h)
        war = h.ea.rows[0]; tid = war['trade_id']
        h.clock.value += 400; self.collect(h); self.collect(h)
        for k in range(16):
            war.update(expires=20, current_bid=1000+100*k, bid_state='outbid')
            h.clock.value += 60; self.collect(h)
        row = self.rows(m, 'SELECT status,checks FROM followed_v1 WHERE trade_id=?', tid)[0]
        self.assertEqual(row[0], 'open'); self.assertGreater(row[1], 6)
        war.update(trade_state='closed', expires=-1, current_bid=2500)
        for _ in range(3): h.clock.value += 60; self.collect(h)
        self.assertEqual(self.rows(m, 'SELECT status,final_bid FROM followed_v1 WHERE trade_id=?', tid), [('sold', 2500)])

    def test_a_running_war_is_read_again_no_sooner_than_a_minute(self):
        # Live 2026-11-28: reading wars at every pushed-back end (15-30 s) took ~60%
        # of status reads in hot hours and starved the ladders.
        h, m = self.make()
        self.collect(h); self.collect(h)
        c = h.controller.collector
        war = h.ea.rows[0]; tid = war['trade_id']
        h.clock.value += 400
        war.update(expires=10, current_bid=1500, bid_state='outbid')
        while c.follow_due(first=True): pass
        exp, at, checks = self.rows(m, 'SELECT expires_at,checked_at,checks FROM followed_v1 WHERE trade_id=?', tid)[0]
        self.assertEqual(checks, 1)
        self.assertGreaterEqual(exp-at, col.WAR_RECHECK)
        self.assertFalse(c.follow_due(first=False), 'not read again within the minute')
        h.clock.value += col.WAR_RECHECK+col.FOLLOW_GRACE+col.READ_HOLD
        self.assertTrue(c.follow_due(first=False))

    def order(self, *, live, just_ended):
        """What one collector run does first: card 123's ladder is due, a bidding war
        is due a read, and optionally a discovery follow of 123 is still running
        (``live``) and another has just ended (``just_ended``). Without ``live`` the
        war is of card 456, whose ladder is fresh (a war is itself a live follow)."""
        h, m = self.make()
        self.collect(h); self.collect(h)
        c = h.controller.collector
        h.clock.value += 3700
        now = c.now()
        disc = [t for (t,) in self.rows(m, "SELECT trade_id FROM followed_v1 WHERE source='discovery' ORDER BY rowid")]
        with m.db:
            m.db.execute("UPDATE followed_v1 SET status='expired' WHERE source!='discovery'")
            m.db.execute('UPDATE followed_v1 SET checks=1,expires_at=? WHERE trade_id=?', (now-45, disc[0]))
            m.db.execute("UPDATE followed_v1 SET expires_at=?,status=? WHERE trade_id=?",
                         (now+600, 'open' if live else 'expired', disc[1]))
            m.db.execute("UPDATE followed_v1 SET expires_at=?,status=? WHERE trade_id=?",
                         (now-45, 'open' if just_ended else 'expired', disc[2]))
            if not live:
                m.db.execute('UPDATE followed_v1 SET definition_id=456 WHERE trade_id=?', (disc[0],))
                m.db.execute('INSERT INTO ladder_v1(definition_id,at,steps,searches) VALUES(456,?,0,2)', (now,))
        done = []
        c.next_discovery = c.c.clock()+1e6
        c.ladder = lambda d, src: done.append(('ladder', d))
        read = c.c.adapter.status_batch
        def status_batch(ids, targets):
            done.append(('read', tuple(t['trade_id'] for t in targets))); return read(ids, targets)
        c.c.adapter.status_batch = status_batch
        c.run(None, h.clock.clock()+20)
        return done, disc

    def test_a_card_with_live_discovery_follows_gets_its_ladder_before_war_rechecks(self):
        done, disc = self.order(live=True, just_ended=False)
        self.assertEqual(done[:2], [('ladder', 123), ('read', (disc[0],))])

    def test_a_just_ended_listing_is_read_before_even_an_urgent_ladder(self):
        done, disc = self.order(live=True, just_ended=True)
        # Before the urgent ladder, and the due war fills the rest of that one read.
        self.assertEqual(done[:2], [('read', (disc[2], disc[0])), ('ladder', 123)])

    def test_without_live_discovery_follows_the_war_is_read_before_the_ladder(self):
        done, disc = self.order(live=False, just_ended=False)
        self.assertEqual(done[:2], [('read', (disc[0],)), ('ladder', 123)])

    def held(self, *, ended=(), wars=(), single=()):
        """A collector with followed listings due: ``ended`` (just ended) and ``wars``
        (read before), each given as seconds they have been due, and ``single`` ones
        the page must read one by one. Returns it and the reads it makes."""
        h, m = self.make(); self.collect(h); self.collect(h)
        c = h.controller.collector; now = c.now()
        with m.db:
            m.db.execute("UPDATE followed_v1 SET status='expired'")
            for k, (age, checks, one) in enumerate([(a, 0, 0) for a in ended]+[(a, 1, 0) for a in wars]+[(a, 0, 1) for a in single]):
                m.db.execute("""INSERT INTO followed_v1(trade_id,item_id,definition_id,source,seen_at,expires_at,buy_now,
                    status,checks,single) VALUES(?,?,456,'index',?,?,1000,'open',?,?)""",
                    (f't{k}', f'i{k}', now-900, now-col.FOLLOW_GRACE-age, checks, one))
        reads = []
        c.c.adapter.status_batch = lambda ids, targets: (reads.append([t['trade_id'] for t in targets]),
                                                         dict(success=True, auctions=[]))[1]
        return h, m, c, reads

    def test_a_read_waits_while_it_is_not_full_and_its_oldest_is_fresh(self):
        # Live 2026-11-28: 144 of 471 status reads an hour carried 1-2 listings.
        h, m, c, reads = self.held(ended=[1, 2, 3])
        self.assertFalse(c.follow_due()); self.assertEqual(reads, [])
        self.assertEqual(self.rows(m, "SELECT count(*) FROM followed_v1 WHERE status='open'"), [(3,)])
        h.clock.value += col.READ_HOLD
        self.assertTrue(c.follow_due())
        self.assertEqual(sorted(reads[0]), ['t0', 't1', 't2'])

    def test_a_full_read_does_not_wait(self):
        h, m, c, reads = self.held(ended=[1]*10)
        self.assertTrue(c.follow_due()); self.assertEqual(len(reads[0]), 10)

    def test_just_ended_listings_and_due_wars_together_can_fill_a_read(self):
        h, m, c, reads = self.held(ended=[1]*6, wars=[1]*4)
        self.assertTrue(c.follow_due()); self.assertEqual(len(reads[0]), 10)
        self.assertFalse(c.follow_due(first=False), 'the wars were read with them')

    def test_a_read_never_carries_more_than_ten(self):
        h, m, c, reads = self.held(ended=[40]*13, wars=[40]*13)
        while c.follow_due() or c.follow_due(first=False): pass
        self.assertTrue(all(len(r) <= 10 for r in reads))
        self.assertEqual(len({t for r in reads for t in r}), 26, 'each listing read once')

    def test_a_listing_to_read_singly_is_read_at_once_and_alone(self):
        h, m, c, reads = self.held(ended=[1, 1], single=[1])
        self.assertTrue(c.follow_due()); self.assertEqual(reads, [['t2']])

    def test_held_wars_are_not_forgotten(self):
        h, m, c, reads = self.held(wars=[1])
        self.assertFalse(c.follow_due(first=False))
        h.clock.value += col.READ_HOLD
        self.assertTrue(c.follow_due(first=False)); self.assertEqual(reads, [['t0']])

    def test_relist_only_reads_coins_every_five_minutes_while_the_collector_gets_answers(self):
        # Live 2026-11-28: a balance read every ~30 s hold was ~80 of ~700 requests/h.
        h, m = self.make()
        self.collect(h); self.collect(h)
        balances = lambda: len(h.calls('balance'))
        first = balances(); self.assertGreaterEqual(first, 1)
        c = h.controller.collector
        c.next_discovery = 0; self.collect(h)
        self.assertEqual(balances(), first, 'the collector got answers: no balance read')
        h.clock.value += 301
        c.next_discovery = 0; self.collect(h); c.next_discovery = 0; self.collect(h)
        self.assertEqual(balances(), first+1, 'five minutes on: read again')

    def test_a_hold_without_collector_answers_still_reads_coins(self):
        # The watchdog needs a fresh EA answer every 90 s, e.g. while searches are blocked.
        h, m = self.make()
        self.collect(h); self.collect(h)
        with m.db: m.db.execute('UPDATE followed_v1 SET expires_at=expires_at+1e6')
        before = len(h.calls('balance'))
        h.controller.search_hold_until = h.clock.clock()+3600
        self.collect(h)
        self.assertEqual(len(h.calls('balance')), before+1)

    def test_a_failed_batch_is_split_and_unknown_trades_are_lost(self):
        h, m = self.make()
        self.collect(h); self.collect(h)
        h.ea.unmapped = {h.ea.rows[0]['trade_id']}
        h.clock.value += 4000
        for _ in range(6): self.collect(h)
        st = dict(self.rows(m, "SELECT trade_id,status FROM followed_v1 WHERE source='discovery'"))
        self.assertEqual(st[h.ea.rows[0]['trade_id']], 'lost')
        self.assertNotEqual(st[h.ea.rows[1]['trade_id']], 'lost')

    def test_a_new_collector_drops_listings_an_earlier_page_load_followed(self):
        # Live 2026-11-22: after a restart behind a page refresh, status reads of the
        # previous run's listings failed (unknown to the new page) and stopped the bot.
        h, m = self.make()
        self.collect(h); self.collect(h)
        self.assertTrue(self.rows(m, "SELECT 1 FROM followed_v1 WHERE status='open'"))
        col.Collector(h.controller)
        self.assertEqual(self.rows(m, "SELECT count(*) FROM followed_v1 WHERE status='open'"), [(0,)])
        self.assertTrue(self.rows(m, "SELECT 1 FROM followed_v1 WHERE status='lost' AND error='restart'"))

    def test_a_watchdog_stop_is_not_swallowed(self):
        h, m = self.make()
        from fc_access.controller_v1.watchdog import SupervisionLost
        def stop(): raise SupervisionLost('WATCHDOG_STOP')
        h.controller.collector.search = lambda q: stop()
        h.controller.collector.next_discovery = 0
        with self.assertRaises(SupervisionLost):
            h.controller.collector.run(None, h.clock.clock()+20)

    def test_a_search_throttle_pauses_searches_but_not_status_reads(self):
        h, m = self.make()
        h.ea.search_throttle = True
        self.collect(h); self.collect(h)
        self.assertGreater(h.controller.search_hold_until, h.clock.clock())
        self.assertEqual(h.metrics('SEARCH_THROTTLED')[-1]['source'], 'collect')

    def test_off_by_default_and_flag(self):
        self.assertFalse(ControllerConfig().collect)
        from fc_access.controller_v1 import local_monitor as lm
        from fc_access.controller_v1.__main__ import controller_config
        self.assertTrue(controller_config(lm.parser().parse_args(['launch', '--collect'])).collect)
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        h = Harness(path, 3); self.addCleanup(h.close)
        self.assertIsNone(h.controller.collector)

    # -- last-minute watch ----------------------------------------------------
    def watched(self, ends=(60,), bids=None, low=10000, **values):
        """A collector whose only follows are discovery auctions ending in ``ends`` seconds
        with ``bids`` (default 700), on card 456 (ladder low ``low``; None: no ladder).
        Returns it, the reads it makes and the auctions EA shows (mutable)."""
        h, m = self.make(watch_final=True, **values); self.collect(h); self.collect(h)
        c = h.controller.collector; now = c.now()
        bids = bids or [700]*len(ends); auctions = {}
        with m.db:
            m.db.execute("UPDATE followed_v1 SET status='expired'")
            if low: m.db.execute('INSERT INTO ladder_v1(definition_id,at,true_low,settled_low,steps,searches) VALUES(456,?,?,?,0,2)', (now, low, low))
            for k, (e, b) in enumerate(zip(ends, bids)):
                m.db.execute("""INSERT INTO followed_v1(trade_id,item_id,definition_id,source,seen_at,expires_at,starting_bid,buy_now,
                    current_bid,status) VALUES(?,?,456,'discovery',?,?,500,12000,?,'open')""", (f't{k}', f'i{k}', now-60, now+e, b))
                auctions[f't{k}'] = dict(trade_id=f't{k}', trade_state='active', current_bid=b, expires=e, bid_state='none')
        reads, others = [], []
        def status_batch(ids, targets):
            reads.append([t['trade_id'] for t in targets]); h.clock.value += 5  # a read takes about 5 s
            return dict(success=True, auctions=[dict(auctions[t['trade_id']]) for t in targets if t['trade_id'] in auctions])
        c.c.adapter.status_batch = status_batch
        c.next_discovery = c.c.clock()+1e6
        c.ladder = lambda d, src: others.append(('ladder', d))
        return h, m, c, reads, auctions, others

    def test_the_watch_is_off_by_default_and_only_runs_beside_scan_only_collection(self):
        self.assertFalse(ControllerConfig().watch_final)
        for bad in (dict(watch_final=True), dict(watch_final=True, relist_only=True), dict(watch_final=True, collect=True),
                    dict(watch_final=1, relist_only=True, collect=True)):
            with self.assertRaises(ValueError): ControllerConfig(**bad)
        ControllerConfig(watch_final=True, relist_only=True, collect=True)
        h, m = self.make(); self.collect(h); self.collect(h)
        self.assertEqual(self.rows(m, 'SELECT count(*) FROM watched_v1'), [(0,)])

    def test_an_ending_low_bid_auction_is_read_until_it_closes_without_any_bid(self):
        h, m, c, reads, au, _ = self.watched()
        for bid, left in ((700, 40), (750, 20), (800, 5)):
            au['t0'].update(current_bid=bid, expires=left); self.assertTrue(c.watch_step())
        au['t0'].update(trade_state='closed', expires=-1, current_bid=1100); self.assertTrue(c.watch_step())
        self.assertFalse(c.watch_step(), 'closed: no more reads')
        self.assertEqual(self.rows(m, 'SELECT current_bid,expires FROM watch_v1 ORDER BY at'), [(700, 40), (750, 20), (800, 5), (1100, -1)])
        self.assertEqual(self.rows(m, 'SELECT first_bid,low,outcome FROM watched_v1'), [(700, 10000, 'closed')])
        self.assertEqual(h.calls('bid'), [])

    def test_only_low_bids_ending_soon_on_cards_with_a_ladder_are_watched(self):
        h, m, c, reads, au, _ = self.watched(ends=(60, 60, 400, 60), bids=[700, 3500, 700, 3499])
        self.assertTrue(c.watch_step())
        self.assertEqual(sorted(reads[0]), ['t0', 't3'], 'a bid of 3500 is 35% of the low, and t2 ends too late')
        h, m, c, reads, au, _ = self.watched(low=None)
        self.assertFalse(c.watch_step(), 'no ladder low to compare the bid with'); self.assertEqual(reads, [])

    def test_at_most_ten_auctions_are_watched_at_once_and_an_ended_one_frees_its_place(self):
        h, m, c, reads, au, _ = self.watched(ends=tuple(range(20, 34)))
        self.assertTrue(c.watch_step()); self.assertEqual(len(reads[0]), 10)
        au['t0'].update(trade_state='expired', expires=-1); self.assertTrue(c.watch_step())
        self.assertTrue(c.watch_step()); self.assertEqual(len(reads[-1]), 10); self.assertNotIn('t0', reads[-1])
        self.assertNotIn('t0', c.watching); self.assertLessEqual(len(c.watching), 10)

    def test_a_failing_read_stops_watching_and_an_absent_auction_is_dropped(self):
        h, m, c, reads, au, _ = self.watched(ends=(60, 70))
        del au['t1']; self.assertTrue(c.watch_step())
        self.assertEqual(self.rows(m, "SELECT trade_id,outcome FROM watched_v1 WHERE outcome IS NOT NULL"), [('t1', 'missing')])
        def boom(ids, targets): raise ValueError('x')
        c.c.adapter.status_batch = boom
        self.assertTrue(c.watch_step()); self.assertEqual(c.watching, {})
        self.assertEqual(dict(self.rows(m, 'SELECT trade_id,outcome FROM watched_v1'))['t0'], 'unreadable')
        self.assertFalse(c.watch_step(), 'not tried again')

    def test_watching_gives_way_to_other_streams_every_third_request_and_limits_ladders(self):
        h, m, c, reads, au, others = self.watched(ends=(400,), bids=[700])
        # Keep it watchable: it was added while ending soon, and its end keeps being pushed back.
        with m.db: m.db.execute("UPDATE followed_v1 SET expires_at=? WHERE trade_id='t0'", (c.now()+60,))
        au['t0'].update(expires=60); c.targets = lambda: [(456, 'ladder', 'index')]; c.urgent = {456}; c.last_ladder = float('-inf'); c.watch_step()
        c.run(None, h.clock.clock()+20)
        self.assertEqual(others, [('ladder', 456)], 'the first ladder may run')
        others.clear(); c.run(None, h.clock.clock()+20)
        self.assertEqual(others, [], 'no ladder within WATCH_LADDER while auctions are watched')
        c.last_ladder -= col.WATCH_LADDER; c.run(None, h.clock.clock()+20)
        self.assertEqual(others, [('ladder', 456)])

    def test_watching_never_searches_or_bids(self):
        h, m, c, reads, au, _ = self.watched()
        c.search = lambda q: self.fail('the watch may not search')
        self.assertTrue(c.watch_step()); self.assertEqual(h.calls('bid'), [])


if __name__ == '__main__': unittest.main(verbosity=2)
