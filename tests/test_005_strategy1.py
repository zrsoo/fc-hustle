"""Strategy 1 acquisition: discovery bands, auction-length limit, search budget,
EA search throttle (429) and 461 handling (bounded retries, burst pause).
Offline synthetic EA; real store admission, tombstones and parsers."""
from dataclasses import replace
from pathlib import Path
import json
import sys
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]; sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
from controller_policy_fixture import Harness
from native_price_fixture import auction
from fc_access.controller_v1.__main__ import parse_bands
from fc_access.controller_v1.config import ControllerConfig
from fc_access.controller_v1.controller import Controller
from fc_access.controller_v1.semantic import SemanticHealth, native_summary


def configured(h, **values):
    h.config = replace(h.config, **values)
    h.controller = Controller(h.store, h.adapter, h.cache, config=h.config, ids=h.ids, clock=h.clock.clock, sleep=h.clock.sleep)
    h.controller.resume()
    return h


def discoveries(h):
    return [c['command']['params'] for c in h.calls('search') if c['command']['params']['purpose'] == 'discovery']


def rebids(h):
    return [dict(state=r[0], result=json.loads(r[1]) if r[1] else None) for r in
            h.store.db.execute("SELECT state,result FROM c4_attempts WHERE kind='rebid' ORDER BY rowid")]


def initial(h):
    return [a for a in h.attempts() if a['body']['params'].get('batch_id') and a['body']['candidate'].get('target')]


class Base(unittest.TestCase):
    def make(self, count=3, **values):
        h = Harness(self.enterContext(tempfile.TemporaryDirectory()), count); self.addCleanup(h.close)
        return configured(h, **values) if values else h

    def reset_phase(self, h):
        h.controller.journal.checkpoint(phase='ACQUIRING')


class BandsAndLength(Base):
    def test_bands_rotate_one_per_batch(self):
        h = self.make(bands=((1000, 11000), (3000, 20000)))
        for _ in range(3):
            h.controller._acquire(); self.reset_phase(h)
        got = [(p['max_bid'], p['min_buy']) for p in discoveries(h)]
        self.assertEqual(got, [(1000, 11000), (3000, 20000), (1000, 11000)])
        batches = [b['band'] for b in h.controller.store.db.execute("SELECT json_extract(body,'$.band') AS band FROM c4_policy_batches").fetchall() for b in [dict(band=b[0])]]
        self.assertTrue(all(b for b in batches))

    def test_default_keeps_the_legacy_band(self):
        h = self.make()
        h.controller._acquire()
        self.assertEqual([(p['max_bid'], p['min_buy']) for p in discoveries(h)], [(1000, 11000)])

    def test_long_auctions_are_skipped(self):
        h = self.make(max_auction_seconds=200)  # fixture auctions have 300 s left
        h.controller._acquire()
        self.assertEqual(h.calls('bid'), [])
        self.assertEqual(h.metrics('ACQUISITION')[-1]['long_skips'], 3)
        h2 = self.make(max_auction_seconds=400)
        h2.controller._acquire()
        self.assertEqual(len(h2.calls('bid')), 3)

    def test_config_and_cli_parsing(self):
        self.assertEqual(parse_bands('1000:11000, 3000:20000'), ((1000, 11000), (3000, 20000)))
        for bad in (dict(bands=()), dict(bands=((1000,),)), dict(bands=((-1, 5),)), dict(max_auction_seconds=-1),
                    dict(search_budget=1.5), dict(denial_retries=6), dict(denial_pause=-1), dict(throttle_pause=10000)):
            with self.assertRaises(ValueError, msg=bad): ControllerConfig(**bad)


class Denials(Base):
    def deny_all(self, h):
        for r in h.ea.rows: h.ea.bid_modes[r['trade_id']] = 'denied'

    def test_denied_auction_is_retried_and_can_still_be_won(self):
        h = self.make(denial_pause=0)
        self.deny_all(h)
        h.controller._acquire(); self.reset_phase(h)
        self.assertEqual([a['state'] for a in h.attempts()], ['DENIED']*3)
        self.assertEqual(h.controller.journal.members(), [])
        h.ea.bid_modes.clear()
        h.controller._acquire()
        states = [a['state'] for a in h.attempts()]
        self.assertEqual(states.count('ACKNOWLEDGED'), 3)
        self.assertEqual(len(h.controller.journal.members()), 3)
        retried = h.store.db.execute("SELECT body FROM c4_decisions").fetchall()
        self.assertEqual(sum('retry_of' in r[0] for r in retried), 3)
        self.assertEqual(h.metrics('ACQUISITION')[-1]['retries'], 3)

    def test_retries_are_bounded(self):
        h = self.make(denial_pause=0, denial_retries=2)
        self.deny_all(h)
        for _ in range(5):
            h.controller._acquire(); self.reset_phase(h)
        per_trade = {}
        for a in h.attempts():
            t = a['body']['params']['target']['trade_id']; per_trade[t] = per_trade.get(t, 0)+1
        self.assertEqual(set(per_trade.values()), {3})  # first try + 2 retries

    def test_no_retry_after_any_non_denied_outcome(self):
        h = self.make(denial_pause=0)
        h.ea.bid_modes[h.ea.rows[0]['trade_id']] = 'reject'
        h.controller._acquire(); self.reset_phase(h)
        h.ea.bid_modes.clear()
        before = len(h.attempts())
        h.controller._acquire()
        tried = [a['body']['params']['target']['trade_id'] for a in h.attempts()[before:]]
        self.assertNotIn(h.ea.rows[0]['trade_id'], tried)

    def test_store_refuses_a_retry_of_an_attempt_that_was_not_denied(self):
        h = self.make(denial_pause=0)
        h.controller._acquire()
        acked = h.attempts()[0]
        target = acked['body']['params']['target']
        self.assertFalse(h.store.denied_attempt(acked['id'], target))
        with self.assertRaises(ValueError):
            h.store.decide('f'*32, batch_id=acked['body']['params']['batch_id'], status_read_id=acked['body']['params']['status_read_id'],
                           identity=target, amount=acked['body']['params']['amount'], minimum=acked['body']['params']['amount'],
                           cap=acked['body']['params']['cap'], deadline=acked['body']['params']['deadline'], retry_of=acked['id'])

    def test_burst_skips_the_rest_and_pauses_acquisition(self):
        h = self.make(denial_pause=120)
        self.deny_all(h)
        h.controller._acquire(); self.reset_phase(h)
        self.assertEqual(len(h.calls('bid')), 2)  # third candidate kept for later
        self.assertEqual(h.metrics('DENIAL_BURST')[-1]['skipped'], 1)
        searches = len(h.calls('search'))
        h.controller.step()                         # held: no search, no bid
        self.assertEqual(len(h.calls('search')), searches)
        self.assertEqual(h.metrics('ACQUISITION_HOLD')[-1]['reason'], 'DENIAL_BURST')
        h.clock.value += 130; h.ea.bid_modes.clear(); self.reset_phase(h)
        h.controller.step()
        self.assertEqual(len(h.controller.journal.members()), 3)  # two retries + the untried one


class Throttle(Base):
    def test_every_ea_search_refusal_status_is_a_throttle_not_a_read_failure(self):
        # Live 2026-11-23: after 429s EA answered searches with 512 and 426; three of
        # those counted as read failures and stopped the bot.
        def search(status):
            return dict(kind='native_result', operation='search', command_id='a'*32, local=False, read=True,
                        market_race=False, success=False, error='service_failed', service_status=status,
                        wire_statuses=[status], receipt_verdict=None, requested=0, returned=0)
        s = SemanticHealth()
        for status in (429, 512, 426, 521, 426, 512, 503):
            s.observe(search(status))
        self.assertEqual((s.search_throttles, s.read_failures), (7, 0)); self.assertIsNone(s.check())
        s = SemanticHealth()
        for status in (404, 404, 404):
            s.observe(search(status))
        self.assertEqual(s.check(), 'PERSISTENT_READ_FAILURE', 'other failures still stop')


    def test_429_pauses_acquisition_without_stopping(self):
        h = self.make(throttle_pause=900)
        s = SemanticHealth(clock=lambda: h.clock.value)
        h.executor.result = lambda c, v: s.observe(dict(kind='native_result', **native_summary(c, v)))
        h.ea.search_throttle = True
        h.controller.step()
        self.assertEqual(h.metrics('SEARCH_THROTTLED')[-1]['pause'], 900)
        state = h.store.db.execute("SELECT state FROM c4_policy_batches").fetchone()[0]
        self.assertEqual(state, 'THROTTLED')
        searches = len(h.calls('search'))
        for _ in range(3): h.controller.step()
        self.assertEqual(len(h.calls('search')), searches)
        self.assertEqual(s.search_throttles, 1); self.assertEqual(s.read_failures, 0); self.assertIsNone(s.check())
        h.clock.value += 901; h.ea.search_throttle = False; self.reset_phase(h)
        h.controller.step()
        self.assertEqual(len(h.controller.journal.members()), 3)

    def test_search_budget_holds_acquisition(self):
        # No live members (all denied): the hold waits in place and says why.
        h = self.make(search_budget=2, denial_pause=0)
        for r in h.ea.rows: h.ea.bid_modes[r['trade_id']] = 'denied'
        h.controller._acquire(); self.reset_phase(h)
        self.assertGreaterEqual(h.controller.searches_last_hour(), 2)
        searches = len(h.calls('search'))
        h.controller.step()
        self.assertEqual(len(h.calls('search')), searches)
        self.assertEqual(h.metrics('ACQUISITION_HOLD')[-1]['reason'], 'SEARCH_BUDGET')
        h.clock.value += 3700; h.ea.bid_modes.clear(); self.reset_phase(h)
        h.controller.step()                         # an hour later the budget is free
        self.assertGreater(len(h.calls('search')), searches)

    def test_hold_with_live_members_keeps_managing(self):
        h = self.make(search_budget=2)
        h.controller._acquire(); self.reset_phase(h)
        searches = len(h.calls('search'))
        h.controller.step()
        self.assertEqual(len(h.calls('search')), searches)
        self.assertEqual(h.controller.journal.state()['phase'], 'MANAGING')


class Credit(Base):
    """Live 03:14 incident: rebids above spendable coins got wire 470 / service 403
    NOT_ENOUGH_CREDIT, were filed UNKNOWN and stopped the runtime as write failures."""
    def outbid(self, h):
        h.controller.step()
        for r in h.ea.rows: r.update(bid_state='outbid', current_bid=200, expires=120)

    def test_470_is_a_no_effect_rejection_and_arms_the_credit_gate(self):
        h = self.make()
        self.outbid(h)
        h.ea.bid_modes[h.ea.rows[0]['trade_id']] = 'no_credit'
        h.ea.credits = 100                          # below every rebid amount
        balances = len(h.calls('balance'))
        h.controller.step()
        got = rebids(h)
        self.assertEqual(got[0]['state'], 'REJECTED')
        self.assertEqual(got[0]['result']['reason'], 'not_enough_credit')
        self.assertTrue(h.controller.credit_gate)
        # Later rebids in the same cycle are held locally after one balance read.
        self.assertEqual(len(got), 1)
        self.assertEqual(len(h.calls('balance')), balances+1)
        holds = [m for m in h.metrics('HOLD') if m.get('reason') == 'NOT_ENOUGH_CREDIT']
        self.assertEqual(len(holds), 2); self.assertEqual(holds[0]['credits'], 100)
        self.assertEqual(len(h.controller.journal.members()), 3)   # still managed

    def test_gate_reads_balance_at_most_every_30s_and_releases_when_coins_return(self):
        h = self.make()
        self.outbid(h)
        h.ea.bid_modes[h.ea.rows[0]['trade_id']] = 'no_credit'; h.ea.credits = 100
        h.controller.step()
        bids = len(h.calls('bid')); balances = len(h.calls('balance'))
        h.controller.step()                         # cached 100 coins: nothing sent
        self.assertEqual(len(h.calls('bid')), bids); self.assertEqual(len(h.calls('balance')), balances)
        h.ea.bid_modes.clear(); h.ea.credits = 50000; h.clock.value += 31
        h.controller.step()                         # fresh read shows coins again
        self.assertEqual(len(h.calls('balance')), balances+1)
        self.assertEqual(len(h.calls('bid')), bids+3)

    def test_no_gate_and_no_extra_balance_reads_without_a_470(self):
        h = self.make()
        self.outbid(h)
        balances = len(h.calls('balance'))
        h.controller.step()
        self.assertFalse(h.controller.credit_gate)
        self.assertEqual(len(h.calls('balance')), balances)
        self.assertEqual(len(rebids(h)), 3)

    def test_semantic_counts_470_as_account_outcome_not_write_failure(self):
        h = self.make()
        s = SemanticHealth(clock=lambda: h.clock.value)
        h.executor.result = lambda c, v: s.observe(dict(kind='native_result', **native_summary(c, v)))
        self.outbid(h)
        for r in h.ea.rows: h.ea.bid_modes[r['trade_id']] = 'no_credit'
        h.ea.credits = 10**9                        # gate never holds: every rebid reaches EA
        for _ in range(4):
            h.controller.step(); h.clock.value += 31
            for r in h.ea.rows: r.update(bid_state='outbid', expires=120)
        self.assertGreaterEqual(s.credit_rejections, 4)
        self.assertEqual(s.write_failures, 0); self.assertIsNone(s.check())

    def test_unmatched_470_shape_stays_unknown(self):
        from fc_access.controller_v1.adapter import no_credit
        good = dict(success=False, status=403, network=[dict(status=470)], receipt=dict(
            verdict='UNCONFIRMED', native_error_code=470, native_error_name='NOT_ENOUGH_CREDIT',
            native_item_count=0, matching_item_count=0, wire_identity_matches=True, wire_amount_matches=True))
        self.assertTrue(no_credit(good))
        for change in (dict(status=200), dict(network=[dict(status=461)]), dict(network=[])):
            self.assertFalse(no_credit({**good, **change}), change)
        for change in (dict(wire_amount_matches=False), dict(native_item_count=1), dict(native_error_name=None)):
            self.assertFalse(no_credit({**good, 'receipt': {**good['receipt'], **change}}), change)


class LowCredits(Base):
    """Live 04:30 incident: coins tied up in listings and highest bids fell under the
    entry threshold and the runtime halted, leaving held auctions unmanaged."""
    def test_legacy_default_still_halts(self):
        h = self.make(); h.ea.credits = 30000
        h.controller._acquire()
        self.assertEqual(h.controller.journal.state()['lifecycle'], 'HALTED')

    def test_hold_waits_without_searching_and_resumes_when_coins_return(self):
        h = self.make(low_credit_hold=True); h.ea.credits = 30000
        h.controller.step()
        self.assertEqual(h.controller.journal.state()['lifecycle'], 'RUNNING')
        self.assertEqual(h.calls('search'), [])
        self.assertEqual(h.metrics('LOW_CREDITS')[-1]['credits'], 30000)
        state = h.store.db.execute("SELECT state FROM c4_policy_batches").fetchone()[0]
        self.assertEqual(state, 'LOW_CREDITS')
        h.controller.step()                               # maintenance still runs
        h.clock.value += 31; h.controller.step()          # still low: hold, no search
        self.assertEqual(h.calls('search'), [])
        self.assertEqual(h.metrics('ACQUISITION_HOLD')[-1]['reason'], 'LOW_CREDITS')
        h.ea.credits = 50000; h.clock.value += 31; self.reset_phase(h)
        h.controller.step()
        self.assertGreater(len(h.calls('search')), 0)
        self.assertEqual(len(h.controller.journal.members()), 3)

    def test_hold_runs_maintenance_every_5_minutes(self):
        # Listings last an hour; without relisting, coins would never come back.
        h = self.make(low_credit_hold=True); h.ea.credits = 30000
        h.controller.step(); h.controller.step()          # LOW_CREDITS, then maintenance
        phases = []
        for _ in range(12):
            h.clock.value += 31; h.controller.step(); phases.append(h.controller.journal.state()['phase'])
        self.assertIn('MAINTENANCE', phases)                # one pass in ~6 minutes of holding
        self.assertLessEqual(phases.count('MAINTENANCE'), 2)
        self.assertEqual(h.calls('search'), [])
        self.assertEqual(h.controller.journal.state()['lifecycle'], 'RUNNING')

    def test_every_hold_reason_runs_maintenance_every_5_minutes(self):
        # A 461 wave, the search throttle or budget can hold acquisition for long
        # stretches; listings expire hourly and must still be relisted.
        for hold in ('denial_hold_until', 'search_hold_until'):
            with self.subTest(hold=hold):
                h = self.make()
                setattr(h.controller, hold, h.clock.clock()+3600)
                phases = []
                for _ in range(24):
                    h.clock.value += 31; h.controller.step(); phases.append(h.controller.journal.state()['phase'])
                    if phases[-1] == 'MAINTENANCE': h.controller.step()  # the pass itself
                self.assertGreaterEqual(phases.count('MAINTENANCE'), 2, phases)  # ~12+ minutes of holding
                self.assertLessEqual(phases.count('MAINTENANCE'), 4)
                self.assertEqual([c for c in h.calls('search') if c['command']['params']['purpose'] == 'discovery'], [])

    def test_hold_with_live_members_keeps_managing(self):
        h = self.make(low_credit_hold=True)
        h.controller.step()                               # three members bid
        for r in h.ea.rows: r.update(bid_state='highest', expires=120)
        h.ea.credits = 30000; h.controller.credit_view = (30000, h.clock.value)
        self.reset_phase(h)
        h.controller.step()
        self.assertEqual(h.controller.journal.state()['phase'], 'MANAGING')
        self.assertEqual(h.controller.journal.state()['lifecycle'], 'RUNNING')

    def test_low_credit_batches_are_neutral_for_semantic_health(self):
        s = SemanticHealth(clock=lambda: 0)
        for _ in range(10):
            s.observe(dict(kind='batch_result', state='LOW_CREDITS', confirmed=0, uncertain=0))
        self.assertEqual(s.batch_failures, 0); self.assertIsNone(s.check())

    def test_flag_validation_and_cli(self):
        with self.assertRaises(ValueError): ControllerConfig(low_credit_hold=1)
        from fc_access.controller_v1.local_monitor import main  # noqa: F401  (argparse wiring imports)


def add_rows(h, start, count):
    rows = [auction(123, 15000, start+n) for n in range(count)]
    h.ea.rows.extend(rows); return rows


def members(h):
    return {t: s for t, s in h.store.db.execute('SELECT trade_id,state FROM c4_members')}


class CoinReservation(Base):
    """Admit an auction only if spendable coins (free balance minus every live
    tracked auction's remaining claim) cover its cap. Fixture caps are 10750."""
    CAP = 10750

    def make_coins(self, count=3, **values):
        return self.make(count, coin_reservation=True, entry_threshold=0, **values)

    def test_admits_only_what_spendable_covers_and_keeps_going(self):
        h = self.make_coins(); h.ea.credits = 25000
        h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 2)
        self.assertEqual(h.metrics('ACQUISITION')[-1]['coin_skips'], 1)
        b = h.controller.journal.batch(h.controller.journal.state()['batch_id'])
        self.assertEqual((b['reserved'], b['spendable']), (0, 25000))

    def test_live_auctions_reserve_cap_minus_standing_top_bid(self):
        h = self.make_coins()
        h.controller._acquire()
        self.assertEqual(h.controller._reserved(), 3*(self.CAP-150))
        add_rows(h, 50, 3); self.reset_phase(h)
        h.ea.credits = 50000            # 50000 - 31800 = 18200: one more fits
        h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 4)

    def test_outbid_reserves_full_cap_and_terminal_states_release(self):
        h = self.make_coins()
        h.controller._acquire()
        r0, r1, r2 = h.ea.rows
        r0.update(bid_state='outbid', current_bid=200)
        h.ea.bid_modes[r0['trade_id']] = 'outbid'   # our rebid lands but is overtaken again
        h.controller.step()
        self.assertEqual(h.controller._reserved(), self.CAP + 2*(self.CAP-150))
        r1.update(trade_state='closed', bid_state='outbid', expires=0)                       # lost
        r2.update(trade_state='closed', bid_state='highest', expires=0, native_is_won=True)  # won, paid
        h.controller.step()
        st = members(h)
        self.assertEqual((st[r1['trade_id']], st[r2['trade_id']]), ('LOST', 'PENDING_WIN'))
        self.assertEqual(h.controller._reserved(), self.CAP)

    def test_denied_unknown_and_unmapped_reserve_nothing(self):
        h = self.make_coins()
        h.ea.bid_modes[h.ea.rows[0]['trade_id']] = 'denied'
        h.ea.bid_modes[h.ea.rows[1]['trade_id']] = 'timeout'   # UNKNOWN; readback shows no participation
        h.controller._acquire()
        states = sorted(a['state'] for a in h.attempts())
        self.assertEqual(states, ['ACKNOWLEDGED', 'DENIED', 'UNKNOWN'])
        self.assertEqual(h.controller._reserved(), self.CAP-150)
        h.controller.unmapped.add(h.ea.rows[2]['trade_id'])   # cannot be read: never rebid
        self.assertEqual(h.controller._reserved(), 0)

    def test_band_floor_skips_unaffordable_bands_and_holds_without_searching(self):
        h = self.make_coins(1, bands=((1000, 11000), (3000, 20000)))
        h.controller._acquire(); self.reset_phase(h)          # band A floor = 10750
        h.ea.rows.clear(); add_rows(h, 60, 1)
        h.ea.credits = 5000 + (self.CAP-150)                   # spendable 5000 < every cap
        h.controller._acquire(); self.reset_phase(h)          # band B: floor unknown, searched
        self.assertEqual([p['min_buy'] for p in discoveries(h)], [11000, 20000])
        h.controller._acquire(); self.reset_phase(h)          # both floors known: no search
        self.assertEqual(len(discoveries(h)), 2)
        self.assertEqual(h.metrics('COINS_RESERVED')[-1]['spendable'], 5000)
        self.assertTrue(h.controller.coins_short)
        h.controller.step()                                    # a live auction: the hold manages it
        self.assertEqual(h.controller.journal.state()['phase'], 'MANAGING')
        for m in h.controller.journal.members(): h.controller.unmapped.add(m['target']['trade_id'])
        h.ea.credits = 5000; h.clock.value += 31; self.reset_phase(h)
        h.controller.step()                                    # nothing live: held, balance read logged
        self.assertEqual(len(discoveries(h)), 2)
        self.assertEqual(h.metrics('ACQUISITION_HOLD')[-1]['reason'], 'COINS_RESERVED')
        self.assertTrue(h.metrics('BALANCE_READ'))
        h.ea.credits = 60000; h.clock.value += 31; self.reset_phase(h)
        h.controller.step()
        self.assertEqual(len(discoveries(h)), 3)

    def test_untracked_watch_list_participation_is_logged(self):
        h = self.make_coins()
        orphan = auction(123, 15000, 900); orphan.update(bid_state='highest', current_bid=400)
        h.ea.manual.append(orphan)
        h.controller._acquire()
        self.assertEqual(h.metrics('ORPHAN_PARTICIPATION')[-1]['trades'], [orphan['trade_id']])

    def test_flag_off_keeps_the_threshold_and_validation(self):
        h = self.make(); h.ea.credits = 30000
        h.controller._acquire()
        self.assertEqual(h.controller.journal.state()['lifecycle'], 'HALTED')
        for bad in (dict(coin_reservation=1), dict(interleave='yes'), dict(interleave_window=0), dict(maintenance_interval=-5)):
            with self.assertRaises(ValueError, msg=bad): ControllerConfig(**bad)


class Interleave(Base):
    """Acquisition and maintenance in quiet windows while auctions are live."""
    def make_live(self, expires=300, **values):
        h = self.make(3, interleave=True, **values)
        for r in h.ea.rows: r['expires'] = expires
        h.controller._acquire()                     # three live auctions, we are highest
        self.assertEqual(h.controller.journal.state()['phase'], 'MANAGING')
        return h

    def test_quiet_window_runs_maintenance_first_then_acquires(self):
        h = self.make_live()
        add_rows(h, 70, 2)
        searches = len(discoveries(h))
        h.controller.step()                          # status read, no war -> maintenance
        self.assertEqual(h.controller.journal.state()['phase'], 'MAINTENANCE')
        h.controller.step()                          # maintenance pass -> ACQUIRING
        h.controller.step()                          # still > 3 min to the soonest end: acquire
        self.assertEqual(len(discoveries(h)), searches+1)
        self.assertEqual(len(h.controller.journal.members()), 5)
        self.assertEqual(h.metrics('INTERLEAVE')[0]['step'], 'MAINTENANCE')

    def test_no_acquisition_when_an_auction_ends_within_the_window(self):
        h = self.make_live(expires=150)              # > 60 s: maintenance; < 180 s: no acquisition
        searches = len(discoveries(h))
        for _ in range(4): h.controller.step()
        self.assertEqual(len(discoveries(h)), searches)
        self.assertEqual(h.controller.journal.state()['phase'], 'MANAGING')

    def test_a_rebid_cycle_never_hands_off(self):
        h = self.make_live()
        for r in h.ea.rows: r.update(bid_state='outbid', current_bid=200)
        h.controller.step()
        self.assertEqual(h.controller.journal.state()['phase'], 'MANAGING')
        self.assertEqual(h.metrics('INTERLEAVE'), [])

    def test_an_auction_outbid_beyond_cap_does_not_block_hand_off(self):
        # Live 10:50 finding: outbid at 2300 against a 2200 cap, no rebid possible,
        # yet every cycle counted as a rebid cycle and interleaving stalled.
        h = self.make_live()
        h.ea.rows[0].update(bid_state='outbid', current_bid=20000)   # far above the 10750 cap
        bids = len(h.calls('bid'))
        h.controller.step()
        self.assertEqual(len(h.calls('bid')), bids)
        self.assertEqual(h.metrics('INTERLEAVE')[-1]['step'], 'MAINTENANCE')
        self.assertEqual(h.metrics('INTERLEAVE_WAIT'), [])

    def test_a_priced_out_auction_neither_closes_the_window_nor_reserves_coins(self):
        # Live 14:23-14:27: outbid beyond our 5500 cap, the auction kept being
        # extended by others for 3 min; it held the window shut and kept its cap reserved.
        h = self.make(3, interleave=True, coin_reservation=True, entry_threshold=0)
        for r in h.ea.rows: r['expires'] = 600
        h.controller._acquire()
        r0 = h.ea.rows[0]
        r0.update(bid_state='outbid', current_bid=20000, expires=30)   # ending soon, beyond cap
        h.controller.step()
        self.assertEqual(h.metrics('PRICED_OUT')[-1]['target']['trade_id'], r0['trade_id'])
        self.assertGreater(h.controller._soonest_end(), 180)
        self.assertEqual(h.controller._reserved(), 2*(10750-150))
        self.assertEqual(h.metrics('INTERLEAVE')[-1]['step'], 'MAINTENANCE')
        add_rows(h, 400, 2); searches = len(discoveries(h))
        h.controller.step(); h.controller.step()                        # maintenance, then acquire
        self.assertEqual(len(discoveries(h)), searches+1)

    def test_all_live_auctions_priced_out_still_hands_off(self):
        # Nothing actionable live must open the window, not keep managing forever.
        h = self.make_live()
        for r in h.ea.rows: r.update(bid_state='outbid', current_bid=20000)
        h.controller.step()
        self.assertIsNone(h.controller._soonest_end())
        self.assertEqual(h.metrics('INTERLEAVE')[-1]['step'], 'MAINTENANCE')
        add_rows(h, 600, 2); searches = len(discoveries(h))
        h.controller.step(); h.controller.step()
        self.assertEqual(len(discoveries(h)), searches+1)

    def test_priced_out_is_recognised_after_a_restart_from_the_last_status(self):
        h = self.make_live()
        h.ea.rows[0].update(bid_state='outbid', current_bid=10750)      # at our cap: no further bid
        h.controller.step()
        fresh = Controller(h.store, h.adapter, h.cache, config=h.config, ids=h.ids, clock=h.clock.clock, sleep=h.clock.sleep)
        m = next(m for m in fresh.journal.members() if m['target']['trade_id'] == h.ea.rows[0]['trade_id'])
        self.assertTrue(fresh._is_priced_out(m))
        other = next(m for m in fresh.journal.members() if m['target']['trade_id'] == h.ea.rows[1]['trade_id'])
        self.assertFalse(fresh._is_priced_out(other))

    def test_maintenance_waits_for_its_interval(self):
        h = self.make_live()
        h.controller.step(); h.controller.step()     # maintenance ran
        h.controller.search_hold_until = h.clock.value + 10**6   # acquisition held
        for _ in range(3): h.controller.step()
        self.assertEqual([m['step'] for m in h.metrics('INTERLEAVE')], ['MAINTENANCE'])
        h.clock.value += 301
        for r in h.ea.rows: r['expires'] = 300
        h.controller.step()
        self.assertEqual([m['step'] for m in h.metrics('INTERLEAVE')], ['MAINTENANCE', 'MAINTENANCE'])

    def test_an_owed_relist_comes_back_after_30_seconds_while_auctions_are_live(self):
        h = self.make_live(); c = h.controller
        c.step(); c.step()                           # maintenance ran
        c.search_hold_until = h.clock.value + 10**6  # acquisition held
        passes = lambda: [m['step'] for m in h.metrics('INTERLEAVE')].count('MAINTENANCE')
        c.work.relist_retry = True
        c.step(); self.assertEqual(passes(), 1, 'not at once')
        h.clock.value += 31
        for r in h.ea.rows: r['expires'] = 300
        c.step(); self.assertEqual(passes(), 2)

    def test_an_owed_relist_still_waits_while_an_auction_is_about_to_end(self):
        h = self.make_live(); c = h.controller
        c.step(); c.step(); c.search_hold_until = h.clock.value + 10**6
        c.work.relist_retry = True; h.clock.value += 31
        for r in h.ea.rows: r['expires'] = 50        # inside the 60 s maintenance window
        c.step()
        self.assertEqual([m['step'] for m in h.metrics('INTERLEAVE')].count('MAINTENANCE'), 1)

    def test_flag_off_never_acquires_while_auctions_are_live(self):
        h = self.make(3)
        h.controller._acquire(); add_rows(h, 80, 2)
        searches = len(discoveries(h))
        for _ in range(4): h.controller.step()
        self.assertEqual(len(discoveries(h)), searches)
        self.assertEqual(h.metrics('INTERLEAVE'), [])


class Diagnostics(Base):
    """Logging overhaul: every decision point leaves an accurate, finite record."""
    def test_every_metric_carries_its_time(self):
        h = self.make()
        h.controller._acquire()
        rows = [json.loads(b) for (b,) in h.store.db.execute('SELECT body FROM c4_metrics')]
        self.assertTrue(rows and all(r.get('at', '').startswith('2030-01-01T') for r in rows))

    def test_bid_records_kind_reason_and_native_error(self):
        h = self.make(denial_pause=0)
        h.ea.bid_modes[h.ea.rows[0]['trade_id']] = 'denied'
        h.controller._acquire()
        bids = {b['target']['trade_id']: b for b in h.metrics('BID')}
        denied = bids[h.ea.rows[0]['trade_id']]
        self.assertEqual((denied['bid_kind'], denied['outcome'], denied['native_error']), ('initial', 'DENIED', 461))
        self.assertEqual(bids[h.ea.rows[1]['trade_id']]['outcome'], 'ACKNOWLEDGED')
        h.ea.bid_modes.clear(); self.reset_phase(h)
        h.controller._acquire()
        retry = [b for b in h.metrics('BID') if b.get('retry_of')]
        self.assertEqual(len(retry), 1)

    def test_auction_closed_once_per_outcome_with_price_against_cap(self):
        h = self.make()
        h.controller._acquire()
        r0, r1, _ = h.ea.rows
        r0.update(trade_state='closed', bid_state='outbid', current_bid=12000, expires=0)
        r1.update(trade_state='closed', bid_state='highest', expires=0, native_is_won=True)
        h.controller.step(); h.controller.step()
        closed = {c['target']['trade_id']: c for c in h.metrics('AUCTION_CLOSED')}
        self.assertEqual(len(h.metrics('AUCTION_CLOSED')), 2, 'a pending win is recorded once')
        lost = closed[r0['trade_id']]
        self.assertEqual((lost['outcome'], lost['cap'], lost['final_price'], lost['above_cap'], lost['bids']),
                         ('LOST', 10750, 12000, True, 1))
        self.assertEqual(closed[r1['trade_id']]['outcome'], 'WON')

    def test_holds_are_logged_only_when_they_change(self):
        h = self.make()
        h.controller._acquire()
        for _ in range(4): h.controller.step()       # we stay highest: same hold every cycle
        self.assertEqual(len(h.metrics('HOLD')), 3)
        h.ea.rows[0].update(bid_state='outbid', current_bid=200)
        h.ea.bid_modes[h.ea.rows[0]['trade_id']] = 'outbid'
        h.controller.step()                          # rebid clears the hold; next hold is new
        h.ea.rows[0].update(bid_state='highest')
        h.controller.step()
        self.assertEqual(len(h.metrics('HOLD')), 4)

    def test_coin_context_claims_balance_and_band_skips(self):
        h = self.make(1, coin_reservation=True, entry_threshold=0, bands=((1000, 11000), (3000, 20000)))
        h.controller._acquire(); self.reset_phase(h)
        h.ea.rows.clear(); h.ea.rows.append(auction(123, 15000, 61))
        h.ea.credits = 5000 + 10600
        h.controller._acquire(); self.reset_phase(h)
        b = h.controller.journal.batch(h.controller.journal.state()['batch_id'])
        self.assertEqual(len(b['claims']), 1)
        self.assertEqual(b['claims'][0][1:], [10750, 150, 10600])
        h.controller._acquire()
        self.assertEqual(h.metrics('BAND_SKIPPED')[0]['cheapest_cap'], 10750)
        h.clock.value += 31; h.controller._credits()
        read = h.metrics('BALANCE_READ')[-1]
        self.assertEqual((read['credits'], read['reserved'], read['spendable'], read['source']), (15600, 10600, 5000, 'CREDIT_CHECK'))
        acq = h.metrics('ACQUISITION')[1]
        self.assertEqual((acq['found'], acq['eligible'], acq['selected'], acq['min_skipped_cap'], acq['spendable_start']),
                         (1, 1, 0, 10750, 5000))

    def test_interleave_waits_steps_and_overrun_are_recorded(self):
        h = self.make(3, interleave=True)
        h.controller._acquire()
        h.controller.search_hold_until = h.clock.value + 10**6
        h.controller.step(); h.controller.step()     # maintenance pass (interleaved)
        for _ in range(3): h.controller.step()       # acquisition held: one wait record
        waits = h.metrics('INTERLEAVE_WAIT')
        self.assertEqual([w['reason'] for w in waits], ['ACQUISITION_HELD:SEARCH_THROTTLED'])
        steps = h.metrics('INTERLEAVE_STEP')
        self.assertEqual(steps[0]['step'], 'MAINTENANCE'); self.assertGreater(steps[0]['soonest_end_after'], 0)
        p = h.metrics('MAINTENANCE_PASS')[-1]
        self.assertTrue(p['interleaved']); self.assertIsNone(p['error'])
        # A slow acquisition that outlives the soonest auction is flagged.
        h.controller.search_hold_until = 0; add_rows(h, 90, 1)
        for r in h.ea.rows[:3]: r['expires'] = 200
        h.controller.step()                          # fresh proofs: 200 s left -> hand off
        h.controller.step()                          # interleaved acquisition
        acq = [x for x in h.metrics('INTERLEAVE_STEP') if x['step'] == 'ACQUIRING']
        self.assertEqual(len(acq), 1); self.assertGreater(acq[0]['soonest_end_after'], 0)
        self.assertEqual(h.metrics('INTERLEAVE_OVERRUN'), [])
        h.clock.value += 400                         # a step that outlived the soonest end
        h.controller._overrun_check('b'*32, 'ACQUIRING', 400.)
        self.assertLess(h.metrics('INTERLEAVE_OVERRUN')[-1]['soonest_end_after'], 0)

    def test_errors_carry_safe_codes(self):
        from fc_access.controller_v1.controller import error_code
        self.assertEqual(error_code(ValueError('membership_limit')), 'ValueError:membership_limit')
        self.assertEqual(error_code(ValueError('price 12000 for item 5')), 'ValueError')
        class Custom(Exception): pass
        self.assertEqual(error_code(Custom('x')), 'Exception:x')
        h = self.make()
        def boom(*a, **k): raise ValueError('synthetic_maintenance_fault')
        h.controller.work.maintenance = boom
        h.controller.journal.checkpoint(phase='MAINTENANCE'); h.controller.step()
        self.assertEqual(h.metrics('MAINTENANCE_UNKNOWN')[-1]['error'], 'ValueError:synthetic_maintenance_fault')
        self.assertEqual(h.metrics('MAINTENANCE_PASS')[-1]['error'], 'ValueError:synthetic_maintenance_fault')
        def deny(*a, **k): raise ValueError('synthetic_authority_fault')
        h.store.decide = deny; self.reset_phase(h)
        h.controller._acquire()
        self.assertEqual(h.metrics('DECISION_SKIPPED')[-1]['error'], 'ValueError:synthetic_authority_fault')

    def test_status_controller_view(self):
        from fc_access.controller_v1 import local_monitor as lm
        h = self.make(3, coin_reservation=True, entry_threshold=0)
        h.controller._acquire(); h.controller.step()
        view = lm.controller_view(h.path, '2000-01-01')
        self.assertEqual((view['phase'], view['live_auctions'], view['pending_wins']), ('MANAGING', 3, 0))
        self.assertEqual(view['last_round']['reserved'], 0)
        self.assertEqual(view['counts_since_launch']['BID'], 3)
        self.assertIn('ACQUISITION', view['latest'])
        self.assertGreater(view['soonest_end_seconds'] or 0, -10**9)
        self.assertEqual(lm.controller_view(h.path, '2999-01-01')['counts_since_launch'], {})
        h.ea.rows[0].update(bid_state='outbid', current_bid=20000)   # priced out
        h.controller.step()
        view = lm.controller_view(h.path, '2000-01-01')
        self.assertEqual((view['live_auctions'], view['priced_out']), (3, 1))


class DenialWave(Base):
    """461 waves are waited out in-process: escalating acquisition pause, no stop."""
    def fresh_denied_round(self, h, n):
        rows = add_rows(h, 200+10*n, 2)
        for r in rows: h.ea.bid_modes[r['trade_id']] = 'denied'
        for r in h.ea.rows:
            if r not in rows: r.update(trade_state='closed', expires=0)   # old ones leave discovery
        h.ea.discovery = rows

    def test_pause_doubles_per_denied_round_up_to_the_cap(self):
        h = self.make(0, denial_pause=120, denial_pause_max=900)
        pauses = []
        for n in range(5):
            self.fresh_denied_round(h, n); self.reset_phase(h)
            h.controller._acquire()
            pauses.append(h.metrics('DENIAL_WAVE')[-1]['pause'])
            h.clock.value = h.controller.denial_hold_until + 1
        self.assertEqual(pauses, [120, 240, 480, 900, 900])
        w = h.metrics('DENIAL_WAVE')[-1]
        self.assertEqual((w['state'], w['rounds'], w['denials']), ('ONGOING', 5, 10))

    def test_first_accepted_opening_bid_ends_the_wave(self):
        h = self.make(0, denial_pause=120)
        self.fresh_denied_round(h, 0); h.controller._acquire()
        h.clock.value = h.controller.denial_hold_until + 1
        rows = add_rows(h, 300, 1); h.ea.discovery = rows; self.reset_phase(h)
        h.controller._acquire()
        end = h.metrics('DENIAL_WAVE')[-1]
        self.assertEqual((end['state'], end['rounds'], end['denials']), ('ENDED', 1, 2))
        self.assertIsNone(h.controller.denial_wave)
        self.fresh_denied_round(h, 1); self.reset_phase(h)
        h.clock.value = h.controller.denial_hold_until + 1
        h.controller._acquire()
        self.assertEqual(h.metrics('DENIAL_WAVE')[-1]['pause'], 120, 'a new wave starts from the base pause')

    def test_live_auctions_keep_being_managed_during_a_wave(self):
        h = self.make(3, denial_pause=120)
        h.controller._acquire()                                  # three live auctions
        self.fresh_denied_round(h, 0)
        for r in h.ea.rows[:3]: r.update(trade_state='active', expires=600)
        h.controller.journal.checkpoint(phase='ACQUIRING'); h.controller._acquire()
        self.assertTrue(h.controller.denial_wave)
        reads = len(h.calls('status_batch'))
        h.ea.rows[0].update(bid_state='outbid', current_bid=200)
        h.controller.step(); h.controller.step()               # hold hands to managing; rebid goes out
        self.assertGreater(len(h.calls('status_batch')), reads)
        self.assertTrue(any(c['command']['params']['target']['trade_id'] == h.ea.rows[0]['trade_id']
                            for c in h.calls('bid')[-2:]))

    def test_semantic_stop_only_after_two_hours_of_denials(self):
        from fc_access.controller_v1.semantic import SemanticLimits
        self.assertEqual(SemanticLimits().denial_window, 7200)
        with self.assertRaises(ValueError): ControllerConfig(denial_pause_max=7201)


class BidAtCap(Base):
    """One bid at our cap per auction; once outbid it is priced out (no wars)."""
    def test_opening_bid_is_the_cap_on_a_legal_tick_with_the_native_minimum(self):
        h = self.make(3, bid_at_cap=True)
        h.controller._acquire()
        sent = [c['command']['params'] for c in h.calls('bid')]
        self.assertEqual(len(sent), 3)
        for p in sent:
            self.assertEqual(p['amount'], p['cap'])                    # fixture cap 10750 is a legal tick
            self.assertLess(p['minimum'], p['amount'])                 # minimum stays EA's own minimum
        self.assertEqual(h.controller._reserved(), 0, 'highest at our cap: nothing left to claim')

    def test_outbid_means_priced_out_and_no_rebid(self):
        h = self.make(3, bid_at_cap=True, interleave=True)
        for r in h.ea.rows: r['expires'] = 600
        h.controller._acquire()
        bids = len(h.calls('bid'))
        h.ea.rows[0].update(bid_state='outbid', current_bid=11000)   # a legal tick above our cap
        h.controller.step()
        self.assertEqual(len(h.calls('bid')), bids)
        self.assertEqual(h.metrics('PRICED_OUT')[-1]['target']['trade_id'], h.ea.rows[0]['trade_id'])

    def test_acquisition_is_continuous_with_auctions_about_to_end(self):
        # Holding our cap, an auction ending in 30 s needs no protection: no rebid
        # is ever possible, so the window stays open.
        h = self.make(3, bid_at_cap=True, interleave=True)
        for r in h.ea.rows: r['expires'] = 30
        h.controller._acquire()
        self.assertIsNone(h.controller._soonest_end())
        add_rows(h, 500, 2); searches = len(discoveries(h))
        h.controller.step(); h.controller.step(); h.controller.step()   # manage -> maintenance -> acquire
        self.assertEqual(len(discoveries(h)), searches+1)
        self.assertEqual(h.metrics('INTERLEAVE_WAIT'), [])

    def test_flag_off_bids_the_minimum(self):
        h = self.make(3)
        h.controller._acquire()
        self.assertTrue(all(c['command']['params']['amount'] == c['command']['params']['minimum'] for c in h.calls('bid')))

    def test_every_layer_still_refuses_above_cap_or_below_minimum(self):
        from fc_access.controller_v1.protocol import command
        h = self.make(3)
        h.controller._acquire()
        a = h.attempts()[0]['body']['params']
        base = dict(batch_id=a['batch_id'], status_read_id=a['status_read_id'], identity=a['target'], deadline=a['deadline'])
        for amount, minimum in ((a['cap']+50, a['minimum']), (a['minimum']-50, a['minimum'])):
            with self.assertRaises(ValueError):
                h.store.decide('e'*32, amount=amount, minimum=minimum, cap=a['cap'], **base)
        c = h.calls('bid')[0]['command']
        for amount in (c['params']['cap']+50, c['params']['minimum']-50):
            bad = json.loads(json.dumps(c)); bad['params']['amount'] = amount
            with self.assertRaises(ValueError): command(bad)


class BandChoice(Base):
    """Remembered band caps (no blind re-search) and profit-per-coin band ranking."""
    BANDS = ((1000, 11000), (3000, 20000), (5000, 30000))

    def history(self, h, band, wins, losses, cap):
        """Settled auctions in a band, as the ranking reads them."""
        import secrets
        bid = secrets.token_hex(16)
        h.store.db.execute('INSERT INTO c4_policy_batches VALUES (?,?,?)', (bid, 'SETTLED', json.dumps(dict(band=list(band)))))
        for i in range(wins+losses):
            h.store.db.execute('INSERT INTO c4_members VALUES (?,?,?,?)', (f'trade:{secrets.token_hex(12)}', bid,
                'WON_ACCOUNTED' if i < wins else 'LOST', json.dumps(dict(cap=cap, target={}))))
        h.store.db.commit()

    def test_unaffordable_band_is_not_searched_again_within_the_hour(self):
        h = self.make(1, coin_reservation=True, entry_threshold=0, bands=self.BANDS[1:])
        h.controller._acquire(); self.reset_phase(h)               # 3k:20k cheapest cap 10750 remembered
        h.controller.band_floor[(5000, 30000)] = (17000, h.clock.value)
        h.ea.credits = 10750 - 1 + (10750-150)                       # spendable just below every cap
        searches = len(discoveries(h))
        h.clock.value += 1200                                        # 20 min: the old memory expired at 15
        h.controller._acquire(); self.reset_phase(h)
        self.assertEqual(len(discoveries(h)), searches)
        self.assertEqual(h.metrics('COINS_RESERVED')[-1]['spendable'], 10749)
        h.clock.value += 3600                                        # an hour later: one re-check
        h.controller._acquire()
        self.assertEqual(len(discoveries(h)), searches+1)

    def test_band_memory_survives_a_restart(self):
        h = self.make(1, coin_reservation=True, entry_threshold=0)
        h.controller._acquire()
        self.assertEqual(h.metrics('ACQUISITION')[-1]['cheapest_cap'], 10750)
        fresh = Controller(h.store, h.adapter, h.cache, config=h.config, ids=h.ids, clock=h.clock.clock, sleep=h.clock.sleep)
        self.assertEqual(fresh.band_floor[(1000, 11000)][0], 10750)

    def test_ranking_orders_by_profit_per_coin_and_explores(self):
        h = self.make(1, coin_reservation=True, entry_threshold=0, rank_bands=True, bands=self.BANDS)
        self.history(h, self.BANDS[0], 2, 90, 5100)                  # live today: 2.2% at 5.1k
        self.history(h, self.BANDS[1], 4, 21, 7300)                  # 16% at 7.3k
        self.history(h, self.BANDS[2], 4, 30, 17750)                 # 11.8% at 17.75k
        order = h.controller._band_order()
        self.assertEqual(order, [self.BANDS[1], self.BANDS[0], self.BANDS[2]])
        self.assertEqual(h.metrics('BAND_RANK')[-1]['order'], [list(b) for b in order])
        picks = []
        for _ in range(5):
            picks.append(h.controller._fitting_band(10**6))
        self.assertEqual(picks[0], self.BANDS[0], 'round 0 explores (rotation)')
        self.assertEqual(picks[1:], [self.BANDS[1]]*4, 'then the best band')

    def test_ranking_falls_back_to_the_next_affordable_band(self):
        h = self.make(1, coin_reservation=True, entry_threshold=0, rank_bands=True, bands=self.BANDS)
        self.history(h, self.BANDS[1], 4, 21, 7300); self.history(h, self.BANDS[0], 2, 90, 5100)
        h.controller.rounds = 1                                      # not an exploration round
        h.controller.band_floor[self.BANDS[1]] = (7300, h.clock.value)
        h.controller.band_floor[self.BANDS[0]] = (3900, h.clock.value)
        self.assertEqual(h.controller._fitting_band(5000), self.BANDS[0])

    def test_flag_off_keeps_the_rotation(self):
        h = self.make(1, coin_reservation=True, entry_threshold=0, bands=self.BANDS)
        self.history(h, self.BANDS[1], 4, 21, 7300)
        self.assertEqual([h.controller._fitting_band(10**6) for _ in range(4)], list(self.BANDS)+[self.BANDS[0]])
        for bad in (dict(rank_bands=1), dict(explore_every=0), dict(band_recheck=10)):
            with self.assertRaises(ValueError, msg=bad): ControllerConfig(**bad)


class ManyLiveAuctions(Base):
    def test_status_reads_are_chunked_to_ten_targets(self):
        # Live 16:29: continuous acquisition held 13 live auctions; one status
        # read for all 13 failed locally every cycle (native limit is 10).
        h = self.make(13, interleave=True)
        for r in h.ea.rows: r['expires'] = 600
        h.controller._acquire(); self.reset_phase(h)
        h.controller._acquire()                                    # 10 + 3 members
        self.assertEqual(len(h.controller.journal.members()), 13)
        reads = len(h.calls('status_batch'))
        h.controller.journal.checkpoint(phase='MANAGING'); h.controller.step()
        new = h.calls('status_batch')[reads:]
        self.assertEqual(sorted(len(c['command']['params']['targets']) for c in new)[-2:], [3, 10])
        self.assertTrue(all(len(c['command']['params']['targets']) <= 10 for c in new))
        self.assertEqual(h.metrics('STATUS_UNKNOWN'), [])

    def test_no_search_below_the_smallest_possible_bid(self):
        h = self.make(1, coin_reservation=True, entry_threshold=0, bands=((1000, 11000), (3000, 20000)))
        h.controller.band_floor[(1000, 11000)] = (3900, h.clock.value)
        self.assertIsNone(h.controller._fitting_band(13))        # live 16:24: a search with 13 coins
        self.assertEqual(h.controller._fitting_band(1000), (3000, 20000), 'an unknown band is learned once')


class LaunchFlags(unittest.TestCase):
    def test_flags_reach_the_controller_config(self):
        from fc_access.controller_v1 import local_monitor as lm
        from fc_access.controller_v1.__main__ import controller_config
        a = lm.parser().parse_args(['launch', '--coin-reservation', '--interleave', '--low-credit-hold'])
        self.assertTrue(a.coin_reservation and a.interleave and a.low_credit_hold)
        c = controller_config(a)
        self.assertEqual((c.coin_reservation, c.interleave, c.entry_threshold), (True, True, 0))
        plain = controller_config(lm.parser().parse_args(['launch']))
        self.assertEqual((plain.coin_reservation, plain.interleave, plain.entry_threshold), (False, False, 40000))
        self.assertEqual(plain.watch_reserve, 1)
        self.assertEqual(controller_config(lm.parser().parse_args(['launch', '--watch-reserve', '10'])).watch_reserve, 10)


class StepUp(Base):
    """Step-up test: minimum bid, rebid whenever outbid, up to a share of the resale
    price (12000 in the fixture) fixed by the auction's trade id."""
    def live(self, count=3, shares=(0.5,), expires=100, **values):
        h = self.make(count, step_up=shares, interleave=True, max_auction_seconds=180, min_seconds_left=15, **values)
        for r in h.ea.rows: r['expires'] = expires
        return h

    def test_cap_is_the_share_of_the_resale_price_and_bids_start_at_the_minimum(self):
        from fc_access.controller_v1.controller import step_up_arm
        h = self.live(6, (0.5, 0.65, 0.8)); h.controller._acquire()
        members = h.controller.journal.members()
        self.assertEqual(len(members), 6)
        for m in members:
            self.assertEqual(m['arm'], step_up_arm(m['target']['trade_id'], (0.5, 0.65, 0.8)))
            self.assertEqual(m['cap'], {0.5: 6000, 0.65: 7800, 0.8: 9600}[m['arm']])
            self.assertEqual(m['resale_price'], 12000)                   # the listing price is unchanged
        for c in h.calls('bid'):
            self.assertEqual(c['command']['params']['amount'], c['command']['params']['minimum'])

    def test_rebids_one_step_until_the_cap_then_stops(self):
        h = self.live(1); h.controller._acquire(); row = h.ea.rows[0]
        row.update(bid_state='outbid', current_bid=5800, expires=40); h.controller.step()
        self.assertEqual(h.calls('bid')[-1]['command']['params']['amount'], 5900)
        n = len(h.calls('bid')); row['bid_state'] = 'outbid'; row['current_bid'] = 6000; h.controller.step()
        self.assertEqual(len(h.calls('bid')), n, 'the next bid would exceed the cap')
        self.assertEqual(h.metrics('PRICED_OUT')[-1]['cap'], 6000)
        self.assertIsNone(h.controller._soonest_end(), 'a priced-out auction does not hold acquisition')

    def test_never_raises_its_own_top_bid(self):
        h = self.live(1); h.controller._acquire(); n = len(h.calls('bid'))
        for _ in range(3): h.controller.step()
        self.assertEqual(len(h.calls('bid')), n)

    def test_entry_needs_a_low_price_at_discovery_and_right_before_the_bid(self):
        h = self.live(1); h.ea.rows[0]['current_bid'] = 4200                  # next bid above 35% of 12000
        h.controller._acquire(); self.assertEqual(h.calls('bid'), [])
        h = self.live(1, (0.8,))
        def rise(c):
            if c['operation'] == 'status_batch': h.ea.rows[0]['current_bid'] = 4200
        h.ea.on_request = rise; h.controller._acquire()
        self.assertEqual(h.calls('bid'), [])
        self.assertEqual(h.metrics('INITIAL_SKIPPED')[-1]['reason'], 'STEP_UP_ENTRY')

    def test_the_profit_cap_still_bounds_the_share(self):
        h = self.live(1, (1.0,)); h.controller._acquire()
        self.assertEqual(h.controller.journal.members()[0]['cap'], 10750)

    def test_six_auctions_a_round_and_only_those_ending_soon(self):
        h = self.live(10); h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 6)
        h = self.live(2, expires=600); h.controller._acquire()
        self.assertEqual(h.calls('bid'), [])
        h = self.live(2, expires=30); h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 2)

    def test_quoting_stops_after_its_time_and_unquoted_cards_are_skipped(self):
        h = self.live(2); h.ea.rows[1]['item']['definition_id'] = 124
        h.ea.offers.append(auction(124, 12000, 1002))
        def slow(c):
            if c['operation'] == 'search' and c['params']['purpose'] == 'pricing': h.clock.value += 15
        h.ea.on_request = slow; h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 1)

    def test_answers_a_rival_only_near_the_end(self):
        h = self.live(1, expires=170); h.controller._acquire(); row = h.ea.rows[0]; n = len(h.calls('bid'))
        row.update(bid_state='outbid', current_bid=1000, expires=100); h.controller.step()
        self.assertEqual(len(h.calls('bid')), n, 'too early: nothing to gain from raising now')
        self.assertEqual(h.metrics('HOLD')[-1]['reason'], 'STEP_UP_WAIT')
        row['expires'] = 40
        for _ in range(3): h.controller.step()                              # a quiet maintenance pass may come first
        self.assertEqual(h.calls('bid')[-1]['command']['params']['amount'], 1100)

    def test_the_bid_order_does_not_follow_the_time_left(self):
        h = self.live(21)
        for k, r in enumerate(h.ea.rows): r['expires'] = 20+7*k
        h.controller._acquire()
        sent = [c['command']['params']['target']['trade_id'] for c in h.calls('bid')]
        by_end = [r['trade_id'] for r in h.ea.rows]
        self.assertEqual(len(sent), 6); self.assertNotEqual(sorted(sent, key=by_end.index), by_end[:6])

    def test_coins_are_reserved_up_to_the_cap(self):
        h = self.live(3, coin_reservation=True, entry_threshold=0); h.ea.credits = 13000
        h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 2)                               # 2 caps of 6000 fit in 13000

    def test_outcome_records_the_arm(self):
        h = self.live(1); h.controller._acquire()
        h.ea.rows[0].update(trade_state='closed', bid_state='outbid', current_bid=7000, expires=-1, native_is_won=False)
        h.controller.step(); m = h.metrics('AUCTION_CLOSED')[-1]
        self.assertEqual((m['arm'], m['cap'], m['resale_price'], m['outcome'], m['final_price']), (0.5, 6000, 12000, 'LOST', 7000))

    def test_flags_and_validation(self):
        from fc_access.controller_v1 import local_monitor as lm
        from fc_access.controller_v1.__main__ import controller_config
        parse = lambda *a: controller_config(lm.parser().parse_args(['launch', *a]))
        self.assertEqual(parse().step_up, ())
        self.assertEqual(parse('--step-up', '0.5,0.65,0.8').step_up, (0.5, 0.65, 0.8))
        for bad in (dict(step_up=[0.5]), dict(step_up=(0,)), dict(step_up=(1.1,)), dict(step_up=(True,)), dict(step_up=(float('nan'),)),
                    dict(step_up=(0.5,), bid_at_cap=True), dict(step_up=(0.5,), relist_only=True)):
            with self.assertRaises(ValueError): ControllerConfig(**bad)

    def test_flag_off_keeps_the_profit_cap_and_ten_auctions(self):
        h = self.make(10); h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 10)
        self.assertTrue(all(m['cap'] == 10750 and 'arm' not in m for m in h.controller.journal.members()))


class HoldoutGroup(Base):
    """Read-only control group of the step-up test: what a round did not bid on."""
    def live(self, count=21, **values):
        from fc_access.controller_v1.market_data import MarketData
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        h = Harness(path, count); self.addCleanup(h.close)
        m = MarketData(path/'market.sqlite3'); self.addCleanup(m.close)
        h.config = replace(h.config, step_up=(0.5, 0.8), holdout=True, interleave=True, max_auction_seconds=1200, min_seconds_left=15, **values)
        h.controller = Controller(h.store, h.adapter, h.cache, config=h.config, ids=h.ids, clock=h.clock.clock, sleep=h.clock.sleep, market=m)
        h.controller.resume()
        for r in h.ea.rows: r['expires'] = 60
        return h, m

    def rows(self, m):
        return m.db.execute('SELECT trade_id,grp,status,final_bid,low,cap FROM holdout_v1').fetchall()

    def test_the_rest_of_a_round_is_kept_and_never_bid_on(self):
        h, m = self.live(); h.controller._acquire()
        bids = {c['command']['params']['target']['trade_id'] for c in h.calls('bid')}
        got = self.rows(m)
        self.assertEqual(len(bids), 6); self.assertEqual(len(got), 15)
        self.assertTrue(all(g == 'holdout' and s == 'open' for _, g, s, *_ in got))
        self.assertFalse(bids & {r[0] for r in got})
        self.assertTrue(all(low == 12000 for *_, low, cap in got))

    def test_reads_after_the_end_record_the_final_price(self):
        h, m = self.live(); h.controller._acquire()
        bids = {c['command']['params']['target']['trade_id'] for c in h.calls('bid')}
        left = [r for r in h.ea.rows if r['trade_id'] not in bids]
        left[0].update(trade_state='closed', current_bid=1400, expires=-1)
        left[1].update(trade_state='expired', current_bid=0, expires=-1)
        left[2].update(current_bid=3000, expires=25)
        h.clock.value += 70; n, searches = len(h.calls('bid')), len(h.calls('search'))
        while h.controller.holdout.step(): pass
        got = {r[0]: r for r in self.rows(m)}
        self.assertEqual((got[left[0]['trade_id']][2], got[left[0]['trade_id']][3]), ('sold', 1400))
        self.assertEqual(got[left[1]['trade_id']][2], 'expired')
        self.assertEqual(got[left[2]['trade_id']][2], 'open', 'a war: read again later')
        self.assertEqual(len(h.calls('bid')), n)
        self.assertEqual(len(h.calls('search')), searches, 'never a search')

    def test_denied_auctions_are_followed_too(self):
        h, m = self.live(2); h.ea.bid_modes = {r['trade_id']: 'denied' for r in h.ea.rows}
        h.controller._acquire()
        self.assertEqual({g for _, g, *_ in self.rows(m)}, {'denied'})

    def test_an_unreadable_trade_is_dropped_after_a_single_read(self):
        h, m = self.live(); h.controller._acquire()
        bids = {c['command']['params']['target']['trade_id'] for c in h.calls('bid')}
        h.ea.unmapped = {r['trade_id'] for r in h.ea.rows if r['trade_id'] not in bids}
        h.clock.value += 70
        while h.controller.holdout.step(): pass
        self.assertEqual({r[2] for r in self.rows(m)}, {'lost'})

    def test_flag_needs_the_step_up_test_and_is_off_by_default(self):
        self.assertFalse(ControllerConfig().holdout)
        for bad in (dict(holdout=True), dict(holdout=1, step_up=(0.5,))):
            with self.assertRaises(ValueError): ControllerConfig(**bad)
        ControllerConfig(holdout=True, step_up=(0.5,))
        from fc_access.controller_v1 import local_monitor as lm
        from fc_access.controller_v1.__main__ import controller_config
        c = controller_config(lm.parser().parse_args(['launch', '--step-up', '0.5', '--holdout']))
        self.assertTrue(c.holdout)


class Modes(Base):
    """Runtime switch between trading and monitoring (config.modes)."""
    def live(self, count=21, recipe='', **values):
        from fc_access.controller_v1.market_data import MarketData
        path = Path(self.enterContext(tempfile.TemporaryDirectory())); self.path = path
        h = Harness(path, count); self.addCleanup(h.close)
        m = MarketData(path/'market.sqlite3'); self.addCleanup(m.close)
        h.config = replace(h.config, step_up=(0.5,), holdout=True, modes=True, recipe=recipe, interleave=True,
                           entry_threshold=0, low_credit_hold=True, max_auction_seconds=1200, min_seconds_left=15, **values)
        h.controller = Controller(h.store, h.adapter, h.cache, config=h.config, ids=h.ids, clock=h.clock.clock, sleep=h.clock.sleep, market=m)
        h.controller.resume()
        for r in h.ea.rows: r['expires'] = 60
        return h, m

    def deny(self, h, on=True):
        h.ea.bid_modes = {r['trade_id']: 'denied' for r in h.ea.rows} if on else {}

    def modes(self, m):
        return [x[1:] for x in m.db.execute('SELECT at,mode,cause FROM mode_v1 ORDER BY at')]

    def test_two_denials_in_a_row_start_a_block_and_an_acceptance_ends_it(self):
        h, m = self.live(); self.deny(h); c = h.controller
        c._acquire()
        self.assertEqual(c.denial_wave['denials'], 2); self.assertEqual(self.modes(m)[-1], ('monitoring', 'OPENING_DENIED'))
        self.reset_phase(h); self.deny(h, False)
        c.denial_hold_until = 0; c._acquire()
        self.assertIsNone(c.denial_wave); self.assertEqual(self.modes(m)[-1], ('trading', 'OPENING_ACCEPTED'))

    def test_the_recipe_sets_how_often_the_fast_interval_is_drawn(self):
        from fc_access.controller_v1.monitor import probe_seconds, parse_recipe, DEFAULT
        self.assertEqual(DEFAULT['probe_fast_share'], 0.8)
        self.assertEqual({probe_seconds(1.0) for _ in range(30)}, {120.0}); self.assertEqual({probe_seconds(0.0) for _ in range(30)}, {480.0})
        share = sum(probe_seconds(0.8) == 120.0 for _ in range(1500))/1500
        self.assertTrue(0.75 < share < 0.85, share)
        for bad in ('{"probe_fast_share": 1.2}', '{"probe_fast_share": true}', '{"probe_fast_share": "x"}'):
            with self.assertRaises(ValueError): parse_recipe(bad)
        self.assertEqual(parse_recipe('{"probe_fast_share": 1}')['probe_fast_share'], 1)

    def test_one_denial_is_not_a_block(self):
        h, m = self.live(1); self.deny(h); h.controller._acquire()
        self.assertIsNone(h.controller.denial_wave); self.assertEqual(h.controller.denied_run, 1)
        self.assertEqual(h.controller.denial_hold_until, 0.)

    def test_in_a_block_each_try_is_one_real_bid_at_the_drawn_interval(self):
        h, m = self.live(); self.deny(h); c = h.controller
        c._acquire(); interval = c.denial_wave['interval']
        self.assertIn(interval, (120., 480.)); n = len(h.calls('bid'))
        self.assertAlmostEqual(c.denial_hold_until-h.clock.clock(), interval, delta=30)
        self.reset_phase(h); c.denial_hold_until = 0; c._acquire()
        self.assertEqual(len(h.calls('bid')), n+1, 'one probe')
        self.assertEqual(c.denial_wave['interval'], interval, 'drawn once per block')

    def test_a_hold_collects_by_recipe_and_never_bids(self):
        h, m = self.live(); self.deny(h); c = h.controller
        c._acquire(); self.reset_phase(h); n = len(h.calls('bid'))
        c.low_credit_maintenance = h.clock.clock()  # maintenance is due later, not now
        self.assertTrue(c._acquisition_hold()); self.assertEqual(len(h.calls('bid')), n)
        self.assertTrue(h.metrics('MONITOR'))
        self.assertTrue([x for x in h.calls('search') if x['command']['params']['purpose'] == 'discovery'])

    def test_no_search_when_searches_are_refused(self):
        h, m = self.live(); c = h.controller
        c.search_hold_until = h.clock.clock()+900
        c.low_credit_maintenance = h.clock.clock()
        before = len(h.calls('search')); self.assertTrue(c._acquisition_hold())
        self.assertEqual(len(h.calls('search')), before)

    def test_the_recipe_is_read_again_when_it_changes_and_a_bad_one_changes_nothing(self):
        import os
        h, m = self.live(); f = self.path/'recipe.json'; h.config = replace(h.config, recipe=str(f)); h.controller.config = h.config
        mon = h.controller.monitor
        mon.load_recipe(); self.assertTrue(mon.recipe['ladder'])               # no file yet: default
        f.write_text('{"ladder": false, "searches_per_hour": 7}'); mon.load_recipe()
        self.assertEqual((mon.recipe['ladder'], mon.recipe['searches_per_hour']), (False, 7))
        for k, bad in enumerate(('{"ladder": 1}', '{"unknown": true}', 'not json', '{"searches_per_hour": -1}')):
            f.write_text(bad); os.utime(f, ns=(10**18+k*10**9, 10**18+k*10**9)); mon.load_recipe()
            self.assertEqual(mon.recipe['ladder'], False, bad)
        self.assertEqual(len(h.metrics('RECIPE_INVALID')), 4)

    def test_monitoring_searches_stay_inside_their_own_cap(self):
        h, m = self.live(search_budget=250); mon = h.controller.monitor
        mon.recipe['searches_per_hour'] = 5
        self.assertTrue(mon.allow(5)); mon.searched = [h.clock.clock()]*3
        self.assertFalse(mon.allow(5)); self.assertTrue(mon.allow(2))
        mon.searched = []; mon.recipe['searches_per_hour'] = 1000
        self.assertTrue(mon.allow(170)); self.assertFalse(mon.allow(171), 'leaves 80 of the 250 to trading')

    def test_ladders_leave_room_for_discovery(self):
        h, m = self.live(search_budget=250); mon = h.controller.monitor
        mon.recipe['searches_per_hour'] = 60
        mon.searched = [h.clock.clock()]*21           # 39 of the 60 left: no ladder, discovery still runs
        self.assertTrue(mon.allow(3)); self.assertFalse(mon.allow(10+30))
        ran = []
        mon.collector.ladder = lambda *a: ran.append('ladder'); mon.collector.targets = lambda: [(123, 'ladder', 'index')]
        mon.collector.discovery = lambda: ran.append('discovery')
        mon.collector.next_discovery = 0.; mon.step(True)
        self.assertEqual(ran, ['discovery'])

    def test_a_live_auction_comes_first(self):
        h, m = self.live(1); c = h.controller; c._acquire()
        h.ea.rows[0].update(bid_state='outbid', current_bid=1000, expires=5)
        reads = len(h.calls('search'))
        c.monitor.quick = lambda bid: self.fail('monitoring must not run ahead of a live auction that needs an answer')
        c.step()
        self.assertEqual(h.calls('bid')[-1]['command']['params']['amount'], 1100)
        self.assertEqual(len(h.calls('search')), reads)

    def test_mode_flag_needs_the_step_up_test_and_is_off_by_default(self):
        self.assertFalse(ControllerConfig().modes)
        for bad in (dict(modes=True), dict(modes=True, step_up=(0.5,), collect=True), dict(modes=1, step_up=(0.5,)), dict(recipe=3)):
            with self.assertRaises(ValueError): ControllerConfig(**bad)
        from fc_access.controller_v1 import local_monitor as lm
        from fc_access.controller_v1.__main__ import controller_config
        c = controller_config(lm.parser().parse_args(['launch', '--step-up', '0.5', '--modes', '--recipe', 'x.json']))
        self.assertEqual((c.modes, c.recipe), (True, 'x.json'))
        h = self.make(3, step_up=(0.5,), interleave=True)
        self.assertIsNone(h.controller.monitor)

    def test_without_modes_the_old_escalating_pauses_stay(self):
        h = self.make(3, step_up=(0.5,)); h.ea.bid_modes = {r['trade_id']: 'denied' for r in h.ea.rows}
        h.controller._acquire()
        self.assertNotIn('interval', h.controller.denial_wave)

    def test_a_long_block_is_no_fault_in_modes(self):
        import io, types
        from fc_access.controller_v1 import watchdog as w
        for flag, window in ((True, 43200.), (False, 7200)):
            made = []
            real = w.SemanticHealth
            def spy(limits, **kw):
                made.append(limits); return real(limits, **kw)
            folder = self.enterContext(tempfile.TemporaryDirectory())
            with unittest.mock.patch.object(w, 'SemanticHealth', spy):
                try: w.supervise(types.SimpleNamespace(database=str(Path(folder)/'x.sqlite'), modes=flag), target=None, output=io.StringIO())
                except Exception: pass
            self.assertEqual(made[-1].denial_window, window)


class WalkLow(Base):
    """A quote whose second page is full hides cheaper listings (config.walk_low)."""
    def live(self, prices, **values):
        h = self.make(3, step_up=(0.5,), walk_low=True, **values)
        for r in h.ea.rows: r['expires'] = 100
        # EA shows 21 listings a page, in no price order: here the dearest first.
        book = sorted((auction(123, p, 2000+k) for k, p in enumerate(prices)), key=lambda r: -r['buy_now_price'])
        self.refuse = None
        def page(c):
            p = c['params']
            if c['operation'] == 'search' and p.get('purpose') == 'pricing':
                if self.refuse and p.get('max_buy') and p['max_buy'] < self.refuse: h.ea.search_throttle = True
                h.ea.offers = [r for r in book if 'max_buy' not in p or r['buy_now_price'] <= p['max_buy']][:21]
        h.ea.on_request = page
        return h

    def test_a_full_second_page_is_walked_to_the_true_low(self):
        h = self.live([12000]*21+[11500]*25+[10500])        # pages 1 and 2 are full of dearer listings
        h.controller._acquire()
        w = h.metrics('WALK_LOW')[-1]
        self.assertEqual((w['quoted'], w['walked'], w['second_page']), (12000, 10500, 21))
        m = h.controller.journal.members()[0]
        self.assertEqual((m['resale_price'], m['cap'], m['quoted_price']), (10500, 5200, 12000))

    def test_a_page_that_is_not_full_costs_no_search(self):
        h = self.live([12000]*5+[11500]); h.controller._acquire()
        w = h.metrics('WALK_LOW')[-1]
        self.assertEqual((w['searches'], w['walked']), (0, w['quoted']))

    def test_a_walk_stops_after_three_searches(self):
        h = self.live([12000]*21+[11900]*21+[11800]*21+[11700]*21+[11600]*21+[11500]*21); h.controller._acquire()
        self.assertEqual(h.metrics('WALK_LOW')[-1]['searches'], 3)

    def test_a_fresh_walk_is_not_repeated(self):
        h = self.live([12000]*21+[11500]*25+[10500]); c = h.controller; c._acquire(); n = len(h.calls('search'))
        quote = c.pricing.quote(h.ea.rows[0], c.prices.loaded[next(iter(c.prices.loaded))], X=500)
        before = len(h.calls('search')); c._walk_low('x', 123, quote)
        self.assertEqual(len(h.calls('search')), before); self.assertEqual(len(h.metrics('WALK_LOW')), 1)

    def test_a_refused_search_pauses_searches_and_keeps_no_walk(self):
        h = self.live([12000]*21+[11500]*25); self.refuse = 11900
        h.controller._acquire()
        self.assertEqual(h.metrics('WALK_LOW'), []); self.assertNotIn(123, h.controller.walked)
        self.assertGreater(h.controller.search_hold_until, h.clock.clock())

    def test_flag_off_changes_nothing_and_it_is_off_by_default(self):
        self.assertFalse(ControllerConfig().walk_low)
        h = self.make(3, step_up=(0.5,)); h.controller._acquire()
        self.assertEqual(h.metrics('WALK_LOW'), [])
        self.assertEqual(h.controller.journal.members()[0]['resale_price'], 12000)
        with self.assertRaises(ValueError): ControllerConfig(walk_low=1)


class Drain(Modes):
    """The recipe's 'trading': false stops new opening bids but answers live auctions (used before a restart)."""
    def test_a_drained_bot_opens_nothing_new(self):
        h, m = self.live(); c = h.controller; c.monitor.recipe['trading'] = False; c.low_credit_maintenance = h.clock.clock()
        self.assertTrue(c._acquisition_hold()); self.assertEqual(h.calls('bid'), [])
        self.assertEqual(h.metrics('ACQUISITION_HOLD')[-1]['reason'], 'DRAIN')

    def test_a_drained_bot_still_answers_its_live_auctions(self):
        h, m = self.live(1); c = h.controller; c._acquire(); c.monitor.recipe['trading'] = False
        h.ea.rows[0].update(bid_state='outbid', current_bid=1000, expires=20); c.step()
        self.assertEqual(h.calls('bid')[-1]['command']['params']['amount'], 1100)

    def test_a_recipe_file_drains_at_runtime(self):
        h, m = self.live(); f = self.path/'recipe.json'; h.config = replace(h.config, recipe=str(f)); h.controller.config = h.config
        h.controller.low_credit_maintenance = h.clock.clock()
        f.write_text('{"trading": false}')
        self.assertTrue(h.controller._acquisition_hold()); self.assertFalse(h.controller.monitor.recipe['trading'])
        f.write_text('{"trading": "no"}')
        h.controller.monitor.load_recipe(); self.assertFalse(h.controller.monitor.recipe['trading'], 'a bad recipe changes nothing')

    def test_without_modes_nothing_drains(self):
        self.assertIsNone(self.make(3, step_up=(0.5,)).controller.monitor)


class MonitorInABlock(Modes):
    """A live auction past our cap must not stop the collection of a blocked bot."""
    def test_collects_while_only_priced_out_auctions_are_live(self):
        h, m = self.live(); c = h.controller; c._acquire()
        self.deny(h); c.denial_wave = dict(rounds=1, denials=2, started=0., started_at='x', interval=120.)
        for r in h.ea.rows: r.update(expires=100)
        for t in h.controller.journal.members(): h.controller.priced_out.add(t['target']['trade_id'])
        before = len(h.metrics('MONITOR'))
        for r in h.ea.rows:
            if any(r['trade_id'] == t['target']['trade_id'] for t in c.journal.members()): r.update(bid_state='outbid', current_bid=9000)
        c.step()
        self.assertGreater(len(h.metrics('MONITOR')), before)

    def test_a_live_auction_that_can_be_answered_is_not_interrupted_by_a_slice(self):
        h, m = self.live(); c = h.controller; c._acquire()
        c.denial_wave = dict(rounds=1, denials=2, started=0., started_at='x', interval=120.)
        for r in h.ea.rows: r.update(bid_state='highest', expires=60)
        c.monitor.run = lambda *a, **k: self.fail('a slice must not run while an auction can be answered')
        c.step()

    def test_outside_a_block_no_slice_runs(self):
        h, m = self.live(); c = h.controller; c._acquire()
        for t in c.journal.members(): c.priced_out.add(t['target']['trade_id'])
        c.monitor.run = lambda *a, **k: self.fail('no hold: the bot should be acquiring')
        c._manage()


class Overlap(Base):
    """Short rounds during bidding wars (config.overlap)."""
    def live(self, on=True, overlap=True, **values):
        h = self.make(3, step_up=(0.5,), interleave=True, max_auction_seconds=1200, min_seconds_left=15, overlap=overlap, **values)
        h.controller._overlap_on = lambda: on
        for r in h.ea.rows: r['expires'] = 100
        h.controller._acquire()
        add_rows(h, 500, 4)
        for r in h.ea.rows[-4:]: r['expires'] = 100
        h.controller.market.latest                                   # card 123 was priced by the first round
        return h

    def war(self, h, left):
        for r in h.ea.rows[:3]: r.update(bid_state='highest', expires=left)

    def test_a_round_runs_during_a_war_when_the_clock_allows(self):
        h = self.live(); self.war(h, 28); n = len(h.calls('bid')); d = len(discoveries(h))
        h.controller.step(); h.controller.step()
        self.assertEqual(len(discoveries(h)), d+1)
        self.assertEqual(len(h.calls('bid')), n+2, 'at most two opening bids in a short round')
        self.assertTrue(h.metrics('INTERLEAVE')[-1]['step'] == 'QUICK' or any(x['step'] == 'QUICK' for x in h.metrics('INTERLEAVE')))
        self.assertTrue(h.metrics('ACQUISITION')[-1]['quick'])

    def test_an_auction_we_lead_does_not_hold_a_round_up_however_short_its_clock(self):
        h = self.live(); self.war(h, 4); d = len(discoveries(h))
        h.controller.step(); h.controller.step()
        self.assertEqual(len(discoveries(h)), d+1)

    def test_not_when_an_auction_we_must_answer_is_close_to_its_end(self):
        h = self.live(); self.war(h, 28); d = len(discoveries(h))
        h.controller._answer_end = lambda: 20.0
        for _ in range(3): h.controller.step()
        self.assertEqual(len(discoveries(h)), d)
        h.controller._answer_end = lambda: 40.0
        h.controller.step(); h.controller.step()
        self.assertEqual(len(discoveries(h)), d+1)

    def test_the_answer_clock_ignores_auctions_we_lead_or_cannot_win(self):
        h = self.live(); c = h.controller; now = h.clock.value
        rows = c.journal.members()
        def put(m, state, left, bid=1000, cap=None):
            m = dict(m); m['proof'] = dict(at=c.now().isoformat(), row=dict(bid_state=state, expires=left, current_bid=bid)); 
            if cap: m['cap'] = cap
            return m
        c.journal.members = lambda: [put(rows[0], 'highest', 5), put(rows[1], 'outbid', 60), put(rows[2], 'outbid', 8, bid=99999)]
        c._needs_status = lambda m: True
        self.assertEqual(round(c._answer_end()), 60)                          # leading ignored; priced out (bid over cap) ignored
        c.journal.members = lambda: [put(rows[0], 'highest', 5)]
        self.assertIsNone(c._answer_end())

    def test_not_in_the_half_hours_that_are_off(self):
        h = self.live(on=False); self.war(h, 28); d = len(discoveries(h))
        for _ in range(3): h.controller.step()
        self.assertEqual(len(discoveries(h)), d)

    def test_the_flag_off_keeps_the_window_closed(self):
        h = self.live(overlap=False); self.war(h, 28); d = len(discoveries(h))
        for _ in range(3): h.controller.step()
        self.assertEqual(len(discoveries(h)), d)

    def test_a_short_round_prices_nothing_new_and_skips_unready_cards(self):
        h = self.live(); self.war(h, 28); h.ea.rows[-1]['item']['definition_id'] = 999
        n = len([c for c in h.calls('search') if c['command']['params']['purpose'] == 'pricing'])
        h.controller.step(); h.controller.step()
        self.assertEqual(len([c for c in h.calls('search') if c['command']['params']['purpose'] == 'pricing']), n)
        sent = {c['command']['params']['target']['trade_id'] for c in h.calls('bid')}
        self.assertNotIn(h.ea.rows[-1]['trade_id'], sent)

    def test_a_slow_short_round_sends_no_late_opening_bid(self):
        h = self.live(); self.war(h, 28); n = len(h.calls('bid'))
        def slow(c):
            if c["operation"] == "transfer_list": h.clock.value += 15
        h.ea.on_request = slow; h.controller.step(); h.controller.step()
        self.assertEqual(len(h.calls('bid')), n)
        self.assertEqual(h.metrics('INITIAL_SKIPPED')[-1]['reason'], 'QUICK_LATE')

    def test_the_setting_alternates_by_half_hour_and_is_logged_once_each(self):
        h = self.live(); real = type(h.controller)._overlap_on.__get__(h.controller)
        seen = set()
        for k in range(40):
            h.clock.value += 1800; seen.add(real())
        self.assertEqual(seen, {True, False})
        n = len(h.metrics('OVERLAP')); real(); real()
        self.assertEqual(len(h.metrics('OVERLAP')), n)

    def test_the_flag_needs_the_step_up_test_and_interleave(self):
        self.assertFalse(ControllerConfig().overlap)
        for bad in (dict(overlap=True), dict(overlap=True, step_up=(0.5,)), dict(overlap=1, step_up=(0.5,), interleave=True)):
            with self.assertRaises(ValueError): ControllerConfig(**bad)
        ControllerConfig(overlap=True, step_up=(0.5,), interleave=True)


class OverlapYields(Overlap):
    """Short rounds yield to maintenance and skip what the status read refused."""
    def test_a_refused_auction_is_not_selected_again_for_a_while(self):
        h = self.live(); h.controller._refuse(dict(target={'trade_id': h.ea.rows[-1]['trade_id']}))
        t = h.ea.rows[-1]['trade_id']
        self.assertGreater(h.controller.refused[t], h.clock.clock())
        self.war(h, 28); h.controller.step(); h.controller.step()
        self.assertNotIn(t, {c['command']['params']['target']['trade_id'] for c in h.calls('bid')})
        h.clock.value += 121; h.controller._refuse(dict(target={'trade_id': 'other'}))
        self.assertNotIn(t, h.controller.refused)

    def test_a_round_that_attempts_nothing_waits_before_the_next(self):
        h = self.live(); self.war(h, 28); c = h.controller
        c.refused = {r['trade_id']: h.clock.clock()+999 for r in h.ea.rows}
        c.step(); c.step(); d = len(discoveries(h))
        self.assertGreater(c.quick_hold, h.clock.clock())
        self.war(h, 28); c.step()
        self.assertEqual(len(discoveries(h)), d)
        h.clock.value += 46; self.war(h, 28); c.refused = {}; c.step(); c.step()
        self.assertEqual(len(discoveries(h)), d+1)

    def test_a_waiting_win_stops_short_rounds_after_five_minutes(self):
        h = self.live(); c = h.controller; c._needs_status = lambda m: m['state'] == 'ACTIVE'
        c.last_maintenance = None
        real = h.controller.journal.members()
        h.controller.journal.members = lambda: real+[dict(state='PENDING_WIN', target=real[0]['target'])] if real else []
        self.assertFalse(c._quick_yields()); h.clock.value += 299; self.assertFalse(c._quick_yields())
        h.clock.value += 2; self.assertTrue(c._quick_yields())
        h.controller.journal.members = lambda: real
        self.assertFalse(c._quick_yields(), 'the win was listed')
        self.assertIsNone(c.win_since)

    def test_overdue_maintenance_stops_short_rounds(self):
        h = self.live(); c = h.controller; c.last_maintenance = h.clock.clock()
        h.clock.value += c.config.maintenance_interval+599; self.assertFalse(c._quick_yields())
        h.clock.value += 2; self.assertTrue(c._quick_yields())

    def test_an_owed_relist_stops_short_rounds_until_its_pass(self):
        h = self.live(); c = h.controller; c.last_maintenance = h.clock.clock(); c.quick_hold = 0.
        c.work.relist_retry = True
        h.clock.value += 29; self.assertFalse(c._quick_yields())
        h.clock.value += 2; self.assertTrue(c._quick_yields())
        c.work.relist_retry = False; self.assertFalse(c._quick_yields(), 'nothing owed: short rounds go on')


class BidThrottle(Base):
    """EA refuses bids for load (426, 429, 5xx): bidding pauses, the runtime keeps running."""
    def test_a_refused_bid_holds_all_bids_and_the_next_round_waits(self):
        h = self.make(3, step_up=(0.5,), interleave=True, denial_pause=0); c = h.controller
        h.ea.bid_modes = {r['trade_id']: 'throttled' for r in h.ea.rows}
        c._acquire()
        self.assertEqual(len(h.calls('bid')), 1, 'the first refusal ends the round')
        self.assertEqual(h.metrics('BID_THROTTLED')[-1]['pause'], 60.)
        self.assertEqual(c._acquisition_blocked(), 'BID_THROTTLED')
        h.clock.value = c.bid_hold_until-1-h.clock.clock()+h.clock.value; self.assertEqual(c._acquisition_blocked(), 'BID_THROTTLED')
        h.clock.value += 2; self.assertNotEqual(c._acquisition_blocked(), 'BID_THROTTLED')

    def test_the_pause_doubles_to_its_limit_and_restarts_after_an_accepted_bid(self):
        h = self.make(3, step_up=(0.5,)); c = h.controller; pauses = []
        for _ in range(7):
            c.bid_hold_until = 0.
            t = h.ea.rows[0]; c._refuse_next = None
            h.ea.bid_modes = {r['trade_id']: 'throttled' for r in h.ea.rows}
            before = len(h.metrics('BID_THROTTLED')); c._acquire(); self.reset_phase(h)
            if len(h.metrics('BID_THROTTLED')) > before: pauses.append(h.metrics('BID_THROTTLED')[-1]['pause'])
        self.assertEqual(pauses, [60., 120., 240.])
        c.bid_pause = 900.; c.bid_hold_until = 0.; h.ea.bid_modes = {}
        add_rows(h, 700, 1); self.reset_phase(h); c._acquire()
        self.assertEqual(c.bid_pause, 60.)

    def test_the_supervisor_does_not_stop_on_refused_bids(self):
        from fc_access.controller_v1.semantic import SemanticHealth
        clock = [0.]; s = SemanticHealth(clock=lambda: clock[0])
        base = dict(kind='native_result', operation='bid', local=False, read=False, success=False, market_race=False, no_credit=False,
                    error='service_failed', service_status=521, wire_statuses=[521], receipt_verdict='UNCONFIRMED', requested=0, returned=0,
                    diagnostic_records=1)
        ok = dict(base, operation='status_batch', read=True, success=True, service_status=200, wire_statuses=[200], receipt_verdict=None, requested=1, returned=1)
        for code in (521, 512, 426, 429, 521, 521):
            s.observe(ok); s.observe(dict(base, wire_statuses=[code], service_status=code))
        self.assertIsNone(s.reason); self.assertEqual(s.bid_throttles, 6)
        for _ in range(4):
            s.observe(dict(base)); s.observe(dict(kind='batch_result', state='MANAGING', confirmed=0, uncertain=1))
        self.assertIsNone(s.reason, 'a refused probe in a round is not an unconfirmed acquisition')
        for _ in range(3): s.observe(dict(kind='batch_result', state='MANAGING', confirmed=0, uncertain=1))
        self.assertEqual(s.reason, 'PERSISTENT_UNCONFIRMED_ACQUISITION', 'uncertain attempts without a refusal still stop the runtime')
        s2 = SemanticHealth(clock=lambda: clock[0])
        for _ in range(3): s2.observe(dict(base, wire_statuses=[461], service_status=403))
        self.assertEqual(s2.reason, 'PERSISTENT_WRITE_FAILURE', 'a denial streak still counts as a write failure')


class BidStyles(Base):
    """Ways to raise a bid (config.bid_styles): step, ladder, cap."""
    def live(self, style, **values):
        h = self.make(1, step_up=(0.5,), bid_styles=(style,), interleave=True, **values)
        for r in h.ea.rows: r['expires'] = 100
        return h

    def rebid(self, h, current, expires=30):
        row = h.ea.rows[0]; row.update(bid_state='outbid', current_bid=current, expires=expires)
        n = len(h.calls('bid')); h.controller.step(); h.controller.step()
        out = [c['command']['params'] for c in h.calls('bid')[n:]]
        return out[0] if out else None

    def opening(self, h):
        h.controller._acquire()
        return h.calls('bid')[0]['command']['params']

    def test_step_is_the_default_and_bids_the_minimum(self):
        for h in (self.make(1, step_up=(0.5,)), self.live('step')):
            b = self.opening(h); self.assertEqual(b['amount'], b['minimum'])
            self.assertEqual(h.metrics('BID')[0]['style'], 'step')

    def test_cap_goes_straight_to_the_cap_on_a_legal_tick(self):
        h = self.live('cap'); b = self.opening(h)
        self.assertGreater(b['amount'], b['minimum']); self.assertLessEqual(b['amount'], b['cap'])
        self.assertEqual(b['amount'], b['cap']//100*100)
        self.assertEqual(h.metrics('BID')[0]['style'], 'cap')

    def test_the_ladder_opens_at_half_the_cap_and_climbs_to_it(self):
        h = self.live('ladder'); b = self.opening(h); cap = b['cap']
        self.assertEqual(b['amount'], int(cap*.5)//100*100 if cap*.5 >= 1000 else int(cap*.5)//50*50)
        self.assertLess(b['amount'], cap)
        second = self.rebid(h, b['amount']+100)
        self.assertGreater(second['amount'], second['minimum'])
        self.assertEqual(second['amount'], int(cap*.75)//100*100 if cap*.75 >= 1000 else int(cap*.75)//50*50)
        third = self.rebid(h, second['amount']+100)
        self.assertEqual(third['amount'], cap//100*100)
        self.assertIsNone(self.rebid(h, third['amount']+100), 'outbid above our cap: no more bids')

    def test_a_rung_equal_to_the_minimum_is_used(self):
        h = self.live('ladder'); c = h.controller
        class Rules:
            floor = staticmethod(lambda n: n//100*100)
        row = dict(buy_now_price=0); cand = dict(cap=4000, target={'trade_id': 'x'})
        c.config = replace(c.config, bid_styles=('ladder',))
        self.assertEqual(c._styled_bid(2000, cand, row, Rules), 2000)
        self.assertEqual(c._styled_bid(2100, cand, row, Rules), 3000)
        self.assertEqual(c._styled_bid(3100, cand, row, Rules), 4000)
        self.assertEqual(c._styled_bid(4000, cand, row, Rules), 4000)

    def test_the_style_is_fixed_by_the_trade_id_and_spread_over_all_three(self):
        from fc_access.controller_v1.controller import bid_style
        styles = ('step', 'ladder', 'cap')
        seen = [bid_style(f'trade:{i}', styles) for i in range(3000)]
        self.assertEqual(seen, [bid_style(f'trade:{i}', styles) for i in range(3000)])
        for s in styles: self.assertGreater(seen.count(s), 850)

    def test_a_closed_auction_records_its_style(self):
        h = self.live('cap'); self.opening(h)
        row = h.ea.rows[0]; row.update(trade_state='closed', bid_state='outbid', current_bid=99999, expires=-1)
        h.controller.step(); h.controller.step()
        self.assertEqual(h.metrics('AUCTION_CLOSED')[-1]['style'], 'cap')

    def test_invalid_styles_are_refused(self):
        for bad in (dict(bid_styles=('jump',), step_up=(0.5,)), dict(bid_styles=('step', 'step'), step_up=(0.5,)),
                    dict(bid_styles=('cap',)), dict(bid_styles=['cap'], step_up=(0.5,))):
            with self.assertRaises(ValueError): ControllerConfig(**bad)
        ControllerConfig(bid_styles=('step', 'ladder', 'cap'), step_up=(0.5,))


class BidHoldCollects(Modes):
    """Searches are their own EA limit: while bids are paused (daily bid limit), monitoring keeps searching."""
    def test_monitoring_searches_while_bids_are_paused(self):
        h, _ = self.live(); c = h.controller
        c.bid_hold_until = h.clock.clock()+600; c.credit_view = (100000, h.clock.clock())
        c.low_credit_maintenance = h.clock.clock()
        n = len(h.calls('search'))
        for _ in range(3): c._acquisition_hold()
        self.assertEqual(h.metrics('ACQUISITION_HOLD')[-1]['reason'], 'BID_THROTTLED')
        self.assertGreater(len(h.calls('search')), n, 'discovery runs during a bid hold')
        self.assertEqual(len(h.calls('bid')), 0)

    def test_not_while_searches_are_throttled(self):
        h, _ = self.live(); c = h.controller
        c.bid_hold_until = h.clock.clock()+600; c.search_hold_until = h.clock.clock()+600
        c.credit_view = (100000, h.clock.clock()); c.low_credit_maintenance = h.clock.clock()
        n = len(h.calls('search'))
        for _ in range(3): c._acquisition_hold()
        self.assertEqual(len(h.calls('search')), n)


class EntryShare(Base):
    """The step-up entry limit (config.entry_share): default 35% of the low; 1.0 leaves only the cap."""
    def candidates(self, share, current):
        h = self.make(3, step_up=(0.65,), bid_styles=('cap',), entry_share=share)
        for r in h.ea.rows: r.update(current_bid=current, expires=200)
        h.controller._acquire()
        return h.calls('bid')

    def low(self):
        h = self.make(1, step_up=(0.65,)); h.controller._acquire()
        return h.metrics('BID')[0]['cap']/0.65 if h.metrics('BID') else None

    def test_default_is_35_percent(self):
        self.assertEqual(ControllerConfig().entry_share, 0.35)

    def test_a_high_current_bid_is_skipped_at_35_and_taken_at_1(self):
        low = self.low(); self.assertIsNotNone(low)
        current = int(low*0.5)//100*100
        self.assertEqual(self.candidates(0.35, current), [], 'next bid above 35% of the low: skipped')
        bids = self.candidates(1.0, current)
        self.assertTrue(bids, 'with 1.0 only the cap limits entry')
        p = bids[0]['command']['params']; self.assertEqual(p['amount'], p['cap']//100*100)

    def test_the_cap_still_limits_entry(self):
        low = self.low(); current = int(low*0.7)//100*100
        self.assertEqual(self.candidates(1.0, current), [], 'next bid above the cap: never entered')

    def test_invalid_values_are_refused(self):
        for bad in (0, -0.1, 1.5, True, '0.5'):
            with self.assertRaises(ValueError): ControllerConfig(entry_share=bad)


class LeanModes(Modes):
    def test_no_data_collection(self):
        h, _ = self.live(lean=True); mon = h.controller.monitor
        h.controller._acquire(); n = len(h.ea.calls)
        self.assertFalse(mon.reads()); self.assertFalse(mon.step(True))
        mon.run(h.controller.journal.state()['batch_id'], h.clock.clock()+30)
        self.assertEqual(len(h.ea.calls), n, 'no request from monitoring')

    def test_a_hold_keeps_ea_answering_at_least_once_a_minute(self):
        h, _ = self.live(lean=True); c = h.controller; c.denial_hold_until = h.clock.clock()+600
        c.credit_view = (100000, h.clock.clock()); c.low_credit_maintenance = h.clock.clock()
        starts = []
        for _ in range(12):
            n = len(h.ea.calls); c._acquisition_hold()
            if len(h.ea.calls) > n: starts.append(h.clock.clock())
        self.assertTrue(starts, 'some read in six minutes of hold')
        gaps = [b-a for a, b in zip(starts, starts[1:])]
        self.assertTrue(all(g <= 75 for g in gaps), gaps)
        self.assertLess(len(starts), 9, 'fewer reads than one per 30 s slice')

    def test_the_full_version_collects(self):
        h, _ = self.live(); h.controller._acquire(); n = len(h.ea.calls)
        h.controller.monitor.run(h.controller.journal.state()['batch_id'], h.clock.clock()+30)
        self.assertGreater(len(h.ea.calls), n)


class Lean(Base):
    """Barebones load (config.lean): no data collection, our auctions read only near their end."""
    def live(self, lean=True, expires=300, **values):
        h = self.make(3, step_up=(0.5,), interleave=True, max_auction_seconds=1200, min_seconds_left=15,
                      denial_pause=0, lean=lean, **values)
        for r in h.ea.rows: r['expires'] = expires
        h.controller._acquire()
        return h

    def statuses(self, h): return len(h.calls('status_batch'))

    def advance(self, h, seconds, step=5):
        end = h.clock.value+seconds
        while h.clock.value < end:
            h.controller.step(); h.clock.value += step

    def test_no_reads_of_our_auctions_far_from_their_end(self):
        h = self.live(); n = self.statuses(h)
        h.clock.value += 1; h.controller.journal.checkpoint(phase='MANAGING')
        for _ in range(6): h.controller._manage(); h.clock.value += 5
        self.assertEqual(self.statuses(h), n, 'nothing read with 270 s left and EA answered recently')

    def test_the_full_version_keeps_reading(self):
        h = self.live(lean=False); n = self.statuses(h)
        h.controller.journal.checkpoint(phase='MANAGING')
        for _ in range(6): h.controller._manage(); h.clock.value += 5
        self.assertGreater(self.statuses(h), n)

    def test_a_heartbeat_read_when_nothing_was_sent_for_a_minute(self):
        h = self.live(); h.controller.journal.checkpoint(phase='MANAGING'); n = self.statuses(h)
        h.clock.value += 61; h.controller._manage()
        self.assertEqual(self.statuses(h), n+1)
        h.clock.value += 5; h.controller._manage()
        self.assertEqual(self.statuses(h), n+1, 'and not again right after')

    def test_near_the_end_reads_at_most_every_ten_seconds(self):
        h = self.live(expires=40); h.controller.journal.checkpoint(phase='MANAGING'); n = self.statuses(h)
        h.controller.lean_read = None
        h.controller._manage(); first = self.statuses(h)
        self.assertEqual(first, n+1)
        h.clock.value += 4; h.controller._manage()
        self.assertEqual(self.statuses(h), first, 'not within 10 s')
        h.clock.value += 7; h.controller._manage()
        self.assertEqual(self.statuses(h), first+1)

    def test_an_outbid_auction_near_its_end_is_still_answered(self):
        h = self.live(expires=40); c = h.controller; c.journal.checkpoint(phase='MANAGING'); c.lean_read = None
        row = h.ea.rows[0]; row.update(bid_state='outbid', current_bid=row['current_bid']+300, expires=30)
        n = len(rebids(h)); c._manage()
        self.assertEqual(len(rebids(h)), n+1)

    def test_an_auction_past_its_end_is_read_to_close_it(self):
        h = self.live(expires=300); c = h.controller; c.journal.checkpoint(phase='MANAGING')
        h.clock.value += 320
        for r in h.ea.rows: r.update(trade_state='closed', bid_state='outbid', current_bid=99999, expires=-1)
        n = len(h.metrics('AUCTION_CLOSED'))
        for _ in range(4): c._manage(); h.clock.value += 11
        self.assertGreater(len(h.metrics('AUCTION_CLOSED')), n)

    def test_after_a_round_with_nothing_eligible_the_next_waits(self):
        h = self.live(); c = h.controller
        for r in h.ea.rows: r['trade_state'] = 'closed'
        c.journal.checkpoint(phase='ACQUIRING'); c.round_hold = 0.
        n = len(discoveries(h)); c._acquire()
        self.assertEqual(h.metrics('ACQUISITION')[-1]['eligible'], 0)
        self.assertGreater(c.round_hold, h.clock.clock())
        d = len(discoveries(h))
        for _ in range(10): c.step(); h.clock.value += 1
        self.assertEqual(len(discoveries(h)), d, 'no round within 30 s')
        h.clock.value += 25
        for _ in range(6): c.step()
        self.assertGreater(len(discoveries(h)), d)

    def test_a_hold_ending_during_the_wait_check_does_not_sleep_negative(self):
        # Live 2026-12-08 12:33: the hold ended between the check and the sleep, and
        # time.sleep got a negative length (ValueError, CONTROLLER_EXCEPTION).
        h = self.live(); c = h.controller; c.journal.checkpoint(phase='ACQUIRING')
        ticks = iter([0.0] + [2.0]*20)  # the hold check, then every later read is past it
        c.clock = lambda: next(ticks); c.round_hold = 1.0
        slept = []
        def sleep(s):
            if s < 0: raise ValueError('sleep length must be non-negative')
            slept.append(s)
        c.sleep = sleep
        c._needs_status = lambda m: False
        self.assertTrue(c._lean_wait())
        self.assertEqual(slept, [0.0])

    def test_the_full_version_does_not_wait(self):
        h = self.live(lean=False); c = h.controller
        for r in h.ea.rows: r['trade_state'] = 'closed'
        c._acquire()
        self.assertFalse(c._lean_wait())

    def test_the_flag_defaults_off_and_must_be_a_bool(self):
        self.assertFalse(ControllerConfig().lean)
        with self.assertRaises(ValueError): ControllerConfig(lean=1)


class BidBudget(Base):
    """Bid budget (user 2026-12-04): at most bid_budget requests in any 24 h, at most
    bid_hourly in any hour, every outcome counted, surviving a restart."""
    def test_the_hourly_limit_holds_bids_until_the_hour_has_passed(self):
        h = self.make(5, bid_hourly=2); c = h.controller
        c._acquire()
        self.assertEqual(len(h.calls('bid')), 2)
        self.assertEqual(h.metrics('BID_HELD')[-1]['reason'], 'BID_BUDGET')
        self.assertEqual(c._acquisition_blocked(), 'BID_BUDGET')
        wait = c._budget_wait(); self.assertTrue(3500 < wait <= 3600, wait)
        h.clock.value += wait-1; self.assertEqual(c._acquisition_blocked(), 'BID_BUDGET')
        h.clock.value += 2; self.assertIsNone(c._acquisition_blocked())

    def test_the_24_hour_limit_outlasts_the_hour(self):
        h = self.make(5, bid_budget=3); c = h.controller
        c._acquire()
        self.assertEqual(len(h.calls('bid')), 3)
        h.clock.value += 3601; self.assertEqual(c._acquisition_blocked(), 'BID_BUDGET')
        h.clock.value += 86400; self.assertIsNone(c._acquisition_blocked())

    def test_denied_bids_count(self):
        h = self.make(5, bid_hourly=2, denial_pause=0); c = h.controller
        h.ea.bid_modes = {r['trade_id']: 'denied' for r in h.ea.rows}
        c._acquire()
        self.assertLessEqual(len(h.calls('bid')), 2)
        self.assertEqual(len(c._bid_history()), len(h.calls('bid')))
        c.denial_hold_until = 0.
        if len(h.calls('bid')) == 2: self.assertEqual(c._acquisition_blocked(), 'BID_BUDGET')

    def test_a_restart_keeps_the_count(self):
        h = self.make(5, bid_hourly=2)
        h.controller._acquire(); self.assertEqual(len(h.calls('bid')), 2)
        fresh = Controller(h.store, h.adapter, h.cache, config=h.config, ids=h.ids, clock=h.clock.clock, sleep=h.clock.sleep)
        self.assertEqual(len(fresh._bid_history()), 2)
        self.assertEqual(fresh._acquisition_blocked(), 'BID_BUDGET')

    def test_no_limit_by_default_and_invalid_values_refused(self):
        h = self.make(5); h.controller._acquire()
        self.assertEqual(len(h.calls('bid')), 5)
        self.assertEqual(h.controller._budget_wait(), 0.)
        for bad in (dict(bid_budget=-1), dict(bid_hourly=1.5), dict(bid_budget=True), dict(bid_hourly=100001)):
            with self.assertRaises(ValueError, msg=bad): ControllerConfig(**bad)


class BandFallback(Base):
    """Bands in priority order (user 2026-12-04): the next band only after a round on the
    previous one found nothing to bid on; back to the first after a round that did."""
    BANDS = ((2600, 11000), (3000, 20000), (5000, 30000))

    def round(self, h):
        h.controller._acquire(); self.reset_phase(h)
        return tuple(h.metrics('ACQUISITION')[-1]['band']), h.metrics('ACQUISITION')[-1]['selected']

    def test_first_band_while_it_has_something_to_bid_on(self):
        h = self.make(3, bands=self.BANDS, band_fallback=True)
        band, selected = self.round(h)
        self.assertEqual(band, self.BANDS[0]); self.assertTrue(selected)
        add_rows(h, 700, 2)
        self.assertEqual(self.round(h)[0], self.BANDS[0])

    def test_falls_back_in_order_and_returns_to_the_first(self):
        h = self.make(3, bands=self.BANDS, band_fallback=True)
        self.round(h)                                  # bids on all three
        seen = [self.round(h) for _ in range(3)]       # nothing new to bid on
        self.assertEqual([b for b, s in seen], [self.BANDS[0], self.BANDS[1], self.BANDS[2]])
        self.assertTrue(all(not s for b, s in seen))
        self.assertEqual(self.round(h)[0], self.BANDS[0], 'after the last band: the first again')
        h2 = self.make(3, bands=self.BANDS, band_fallback=True)
        self.round(h2); self.round(h2)                 # first band found nothing: next round band 2
        add_rows(h2, 700, 2)
        band, selected = self.round(h2)
        self.assertEqual(band, self.BANDS[1]); self.assertTrue(selected)
        self.assertEqual(self.round(h2)[0], self.BANDS[0], 'something to bid on: back to the first band')

    def test_works_with_coin_reservation(self):
        h = self.make(3, bands=self.BANDS, band_fallback=True, coin_reservation=True)
        h.ea.credits = 10**6
        self.round(h)
        self.assertEqual([self.round(h)[0] for _ in range(2)], [self.BANDS[0], self.BANDS[1]])

    def test_off_by_default_and_not_with_ranked_bands(self):
        self.assertFalse(ControllerConfig().band_fallback)
        with self.assertRaises(ValueError): ControllerConfig(band_fallback=True, rank_bands=True)
        with self.assertRaises(ValueError): ControllerConfig(band_fallback=1)


class OldCapByStepUp(Base):
    """User 2026-12-04: the old cap (low - 5% - margin, one bid at it) on the step-up path,
    with a step-up share of 1.0 and cap bids."""
    def test_share_one_with_cap_bids_bids_the_same_as_bid_at_cap(self):
        old = self.make(3, bid_at_cap=True); old.controller._acquire()
        new = self.make(3, step_up=(1.0,), bid_styles=('cap',), entry_share=1.0); new.controller._acquire()
        caps = lambda h: sorted((c['command']['params']['amount'], c['command']['params']['cap']) for c in h.calls('bid'))
        self.assertEqual(len(caps(new)), 3)
        self.assertEqual(caps(new), caps(old))


if __name__ == '__main__': unittest.main(verbosity=2)
