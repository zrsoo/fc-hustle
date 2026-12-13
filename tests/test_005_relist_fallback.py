"""Relist all first; when EA refuses it, its cards are listed one by one once a read
proves the refused relist had no effect (user 2026-12-13). Offline synthetic EA."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]; sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
from controller_work_fixture import harness
from native_price_fixture import auction
from test_005_semantic import event
from fc_access.controller_v1 import work as work_module
from fc_access.controller_v1.semantic import SemanticHealth
from fc_access.controller_v1.work import throttled
from fc_access.production_v1.contracts import ROUTES

LIMIT = work_module.RELIST_CARDS_PER_PASS


class Fallback(unittest.TestCase):
    def make(self, expired=3, live=0, **values):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        h = harness(tmp.name, live); self.addCleanup(h.ea.world.close); self.addCleanup(h.close)
        h.ea.inventory = [self.card(n+100) for n in range(expired)]; h.ea.save()
        h.controller.config = replace(h.controller.config, relist_interval=300, **values)
        self.sent = []; self.answers = {}
        original = h.ea.shared
        def shared(c, at):
            op = c['operation']
            if op in {'relist_all', 'list', 'clear_sold', 'move'}:
                self.sent.append(op)
                queue = self.answers.get(op) or []
                status = queue.pop(0) if queue else None
                if status == 'lost': original(c, at); return self.refusal(h, c, at, 521)  # done, answered 521
                if status: return self.refusal(h, c, at, status)
            return original(c, at)
        h.ea.shared = shared
        self.slot(h)
        return h

    def card(self, n, **kw):
        r = auction(123, 15000, n)
        r.update(trade_state='expired', current_bid=0, expires=-1, bid_state='none', native_is_won=False, **kw)
        r['item']['last_sale_price'] = 9000
        return r

    def refusal(self, h, c, at, status):
        method, path = ROUTES[c['operation']]
        return dict(command_id=c['id'], context=c['context'], fences=c['fences'], operation=c['operation'], schema=2,
            coverage=dict(complete=False, has_more=None),
            freshness=dict(network_at=None, observed_at=at, read_id=c['id'], request_count=1, source=h.adapter.native.source),
            result=dict(auctions=None, cache_invalidated=False, caps=None, credits=None, error='service_failed', items=None,
                        status=status, success=False,
                        network=[dict(body_empty=True, host='utas.test.ea.com', method=method, path=path, query={},
                                      session_header_present=True, status=status)]),
            timing=dict(ea_rtt_ms=90, native_helper_ms=0, native_service_ms=100))

    def slot(self, h):
        with h.store.db: h.store.db.execute('UPDATE c4_maintenance SET next_due=?', ('2000-01-01T00:00:00+00:00',))

    def run_pass(self, h, seconds=70):
        h.clock.value += seconds; h.ea.save(); h.controller.work.maintenance(scan=True)

    def states(self, h): return [r['trade_state'] for r in h.ea.inventory]

    def test_an_accepted_relist_all_never_falls_back(self):
        h = self.make(); self.run_pass(h)
        self.assertEqual(self.sent, ['relist_all']); self.assertEqual(self.states(h), ['active']*3)
        self.run_pass(h); self.assertEqual(self.sent, ['relist_all'])
        self.assertEqual(h.metrics('RELIST_FALLBACK'), [])

    def test_each_refusal_status_falls_back_to_single_listings_at_the_same_price(self):
        for status in (429, 426, 512, 521):
            with self.subTest(status=status):
                h = self.make(); self.answers['relist_all'] = [status]
                prices = {r['item']['item_id']: r['buy_now_price'] for r in h.ea.inventory}
                self.run_pass(h)
                self.assertEqual(self.sent, ['relist_all']); self.assertEqual(self.states(h), ['expired']*3)
                self.assertEqual(h.metrics('RELIST_FALLBACK')[-1]['status'], status)
                self.run_pass(h)
                self.assertEqual(self.sent, ['relist_all']+['list']*3)
                self.assertEqual(self.states(h), ['active']*3)
                self.assertEqual({r['item']['item_id']: r['buy_now_price'] for r in h.ea.inventory}, prices)

    def test_no_card_is_listed_before_the_refused_relist_is_proven_without_effect(self):
        h = self.make(); self.answers['relist_all'] = [429]
        self.run_pass(h)
        for _ in range(2): self.run_pass(h, 20)
        self.assertEqual(self.sent, ['relist_all'], 'too soon: neither singles nor a second relist all')
        self.run_pass(h, 30); self.assertEqual(self.sent, ['relist_all']+['list']*3)

    def test_a_relist_that_worked_despite_its_answer_is_not_repeated(self):
        h = self.make(); self.answers['relist_all'] = ['lost']
        self.run_pass(h); self.assertEqual(self.states(h), ['active']*3)
        for _ in range(3): self.run_pass(h)
        self.assertEqual(self.sent, ['relist_all'])

    def test_other_failures_do_not_fall_back(self):
        for status in (401, 403, 409):
            with self.subTest(status=status):
                h = self.make(); self.answers['relist_all'] = [status]
                self.run_pass(h); self.run_pass(h)
                self.assertNotIn('list', self.sent); self.assertEqual(h.metrics('RELIST_FALLBACK'), [])

    def test_more_cards_than_one_pass_continue_without_another_relist_all(self):
        h = self.make(expired=LIMIT+2); self.answers['relist_all'] = [429]
        self.run_pass(h); self.run_pass(h)
        self.assertEqual(self.sent, ['relist_all']+['list']*LIMIT)
        self.run_pass(h, 30)
        self.assertEqual(self.sent, ['relist_all']+['list']*(LIMIT+2))
        self.assertEqual(set(self.states(h)), {'active'})

    def test_the_next_relist_starts_with_relist_all_again(self):
        h = self.make(); self.answers['relist_all'] = [429]
        self.run_pass(h); self.run_pass(h); n = len(self.sent)
        h.ea.inventory.append(self.card(300)); h.ea.save()
        self.run_pass(h, 310)
        self.assertEqual(self.sent[n:], ['relist_all']); self.assertEqual(set(self.states(h)), {'active'})

    def test_refused_single_listings_end_the_pass_and_the_next_try_is_relist_all(self):
        h = self.make(); self.answers.update(relist_all=[429], list=[521])
        self.run_pass(h); self.run_pass(h)
        self.assertEqual(self.sent, ['relist_all', 'list'], 'no burst of refused listings')
        self.run_pass(h, 30); self.assertEqual(self.sent, ['relist_all', 'list'], 'waits for the next slot')
        self.run_pass(h, 300); self.assertEqual(self.sent, ['relist_all', 'list', 'relist_all'])
        self.assertEqual(self.states(h), ['active']*3)

    def test_a_card_that_cannot_be_listed_singly_goes_back_to_relist_all(self):
        h = self.make(); h.ea.inventory[0]['item']['last_sale_price'] = 0; h.ea.save()
        self.answers['relist_all'] = [429]
        self.run_pass(h); self.run_pass(h)
        self.assertEqual(self.sent, ['relist_all', 'list', 'list'])
        self.run_pass(h, 310)
        self.assertEqual(self.sent[3:], ['relist_all']); self.assertEqual(self.states(h), ['active']*3)

    def test_no_card_is_started_just_before_a_live_auction_ends(self):
        h = self.make(); self.answers['relist_all'] = [429]; self.run_pass(h)
        h.controller._soonest_end = lambda: 20.
        self.run_pass(h); self.assertEqual(self.sent, ['relist_all'])
        h.controller._soonest_end = lambda: None
        self.run_pass(h, 30); self.assertEqual(self.sent, ['relist_all']+['list']*3)

    def test_after_clearing_sold_cards_the_same_rule_applies(self):
        h = self.make(); h.ea.inventory[0].update(trade_state='closed', current_bid=15000); h.ea.save()
        self.answers['relist_all'] = [512]
        self.run_pass(h); self.run_pass(h)
        self.assertEqual(self.sent, ['clear_sold', 'relist_all', 'list', 'list'])

    def test_a_hold_starts_the_single_listings_within_two_minutes(self):
        h = self.make(); self.answers['relist_all'] = [429]
        c = h.controller; c.journal.checkpoint(phase='ACQUIRING'); c.denial_hold_until = h.clock.clock()+1200
        def until(done):
            start = h.clock.clock()
            while not done() and h.clock.clock() < start+1100: c.step()
            return h.clock.clock()-start
        until(lambda: 'relist_all' in self.sent)
        self.assertLessEqual(until(lambda: self.sent.count('list') == 3), 120)
        self.assertEqual(self.sent.count('relist_all'), 1)

    def test_single_listings_go_out_while_a_bid_is_live(self):
        h = self.make(live=1, interleave=True); self.answers['relist_all'] = [429]
        for r in h.ea.rows: r['expires'] = 290
        h.ea.save(); c = h.controller; c._acquire()
        self.assertEqual([m['state'] for m in c.journal.members()], ['ACTIVE'])
        self.slot(h); c.search_hold_until = h.clock.clock()+10**6; end = h.clock.clock()+290
        while self.sent.count('list') < 3 and h.clock.clock() < end: c.step()
        self.assertEqual(self.sent, ['relist_all']+['list']*3, 'all listed before the auction ended')
        self.assertEqual(self.states(h), ['active']*3)
        self.assertLess(h.clock.clock(), end-60)
        self.assertEqual([m['state'] for m in c.journal.members()], ['ACTIVE'], 'the bid is still tracked')


class Health(unittest.TestCase):
    def refused(self, s, op, times, wire=(429,)):
        for _ in range(times):
            s.observe(event(op, success=False, status=wire[0], wire=list(wire), error='service_failed')); s.observe(event('transfer_list'))

    def test_refused_relist_alls_do_not_stop_the_bot(self):
        s = SemanticHealth(clock=lambda: 0)
        self.refused(s, 'relist_all', 12)
        self.assertIsNone(s.check()); self.assertEqual((s.relist_throttles, s.write_failures), (12, 0))

    def test_refused_single_listings_and_other_relist_failures_still_stop_it(self):
        for op, wire in (('list', (429,)), ('move', (521,)), ('clear_sold', (512,)), ('relist_all', (403,))):
            with self.subTest(op=op):
                s = SemanticHealth(clock=lambda: 0); self.refused(s, op, 3, wire)
                self.assertEqual(s.check(), 'PERSISTENT_WRITE_FAILURE')

    def test_an_unanswered_relist_all_is_still_a_write_failure(self):
        s = SemanticHealth(clock=lambda: 0)
        for _ in range(3): s.observe(event('relist_all', success=False, status=None, wire=[], error='service_timeout'))
        self.assertEqual(s.check(), 'PERSISTENT_WRITE_FAILURE')

    def test_throttled_needs_only_throttle_answers(self):
        def v(statuses, success=False): return dict(result=dict(success=success, network=[dict(status=x) for x in statuses]))
        for x in ([429], [426], [512], [521], [429, 521]): self.assertTrue(throttled(v(x)), x)
        for x in (v([]), v([429, 200]), v([403]), v([401]), v([429], True), None, {}): self.assertFalse(throttled(x), x)


if __name__ == '__main__': unittest.main(verbosity=2)
