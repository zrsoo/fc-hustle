"""A maintenance write EA refused with HTTP 401 (signed out) had no effect: it is
archived with EA's response and may be attempted again. Writes with an unknown
outcome (timeout, other or mixed statuses) are still never repeated.
Offline synthetic EA."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]; sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
from controller_work_fixture import harness, effects
from native_price_fixture import auction
from fc_access.controller_v1.work import Work, refused, refused_locally
from controller_work_fixture import won
from fc_access.production_v1.contracts import ROUTES


def response(status, statuses):
    return dict(result=dict(success=status == 200, status=status, error=None if status == 200 else 'service_failed',
                            network=[dict(method='DELETE', path='/ut/game/fc27/trade/sold', status=s) for s in statuses]))


class Classification(unittest.TestCase):
    def test_only_an_all_401_failure_is_refused(self):
        self.assertTrue(refused(response(401, [401])))
        for v in (response(401, []), response(401, [401, 200]), response(500, [500]), response(403, [403]),
                  response(200, [200]), None, {}, dict(result=dict(success=False, status=401))):
            self.assertFalse(refused(v), v)


class RefusedWrites(unittest.TestCase):
    def make(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        h = harness(tmp.name, 0); self.addCleanup(h.ea.world.close); self.addCleanup(h.close)
        return h

    def inventory(self, h, sold=1, expired=2):
        rows = [auction(123, 15000, n+100) for n in range(sold+expired)]
        for n, r in enumerate(rows):
            r.update(trade_state='closed' if n < sold else 'expired', current_bid=15000 if n < sold else 0,
                     expires=-1, bid_state='none', native_is_won=False)
        h.ea.inventory = rows; h.ea.save(); h.controller.work.inventory = h.controller.work.pile()

    def refuse(self, h, statuses=(401,), times=1):
        """EA answers the next ``times`` writes with these statuses and no effect."""
        original = h.ea.shared; left = [times]
        def shared(c, at):
            if c['operation'] in {'clear_sold', 'relist_all', 'move', 'list'} and left[0] > 0:
                left[0] -= 1
                # EA's live 401 answer to a clear (no effect, empty body), field for field.
                method, path = ROUTES[c['operation']]
                return dict(command_id=c['id'], context=c['context'], fences=c['fences'], operation=c['operation'],
                    schema=2, coverage=dict(complete=False, has_more=None),
                    freshness=dict(network_at=None, observed_at=at, read_id=c['id'], request_count=1,
                                   source=h.adapter.native.source),
                    result=dict(auctions=None, cache_invalidated=False, caps=None, credits=None, error='service_failed',
                                items=None, status=statuses[0], success=False,
                                network=[dict(body_empty=True, host='utas.test.ea.com', method=method, path=path,
                                              query={}, session_header_present=True, status=s) for s in statuses]),
                    timing=dict(ea_rtt_ms=93, native_helper_ms=0, native_service_ms=1000))
            return original(c, at)
        h.ea.shared = shared

    def work(self, h, table='c4_work'):
        return [(json.loads(b)['operation'], s) for b, s in h.store.db.execute(f'SELECT body,state FROM {table} ORDER BY rowid')]

    def test_a_refused_clear_is_archived_and_retried(self):
        h = self.make(); self.inventory(h)
        self.refuse(h)
        h.controller.work.maintenance()
        self.assertEqual(self.work(h), [], 'released from active work')
        self.assertEqual([op for op, _ in self.work(h, 'c4_work_rejected')], ['clear_sold'])
        self.assertEqual(h.store.db.execute('SELECT count(*) FROM c4_tombstones').fetchone()[0], 0)
        self.assertEqual(h.store.db.execute('SELECT count(*) FROM c4_tombstones_rejected').fetchone()[0], 1)
        stored = json.loads(h.store.db.execute('SELECT response FROM c4_work_rejected').fetchone()[0])
        self.assertTrue(refused(stored), 'EA response kept as evidence')
        self.assertEqual(h.metrics('WRITE_REFUSED')[-1]['operation'], 'clear_sold')
        # The next pass clears the sold card and the relist follows on its slot.
        h.controller.work.maintenance()
        self.assertEqual(self.work(h), [('clear_sold', 'CONFIRMED')])
        self.assertEqual([r['trade_state'] for r in h.ea.inventory], ['expired', 'expired'])

    def test_an_unknown_outcome_is_never_repeated(self):
        for statuses in ((401, 200), (500,), (403,)):
            with self.subTest(statuses=statuses):
                h = self.make(); self.inventory(h)
                self.refuse(h, statuses)
                h.controller.work.maintenance()
                self.assertEqual(self.work(h), [('clear_sold', 'UNKNOWN')])
                before = [op for op, _ in effects(h)]
                h.controller.work.maintenance()
                self.assertEqual([op for op, _ in effects(h)], before, 'no second clear_sold')
                self.assertEqual(self.work(h, 'c4_work_rejected'), [])

    def test_a_lost_reply_is_never_treated_as_refused(self):
        h = self.make(); self.inventory(h)
        h.ea.lose_reply = True  # the clear happened, its answer was lost
        h.controller.work.maintenance()
        h.ea.lose_reply = False
        self.assertEqual(self.work(h), [('clear_sold', 'CONFIRMED')], 'proven from the next transfer list read')
        self.assertEqual(self.work(h, 'c4_work_rejected'), [])
        self.assertEqual([op for op, _ in effects(h)].count('clear_sold'), 1)

    def due(self, h, seconds=120):
        h.clock.value += seconds; h.ea.save()
        with h.store.db: h.store.db.execute('UPDATE c4_maintenance SET next_due=?', ('2000-01-01T00:00:00+00:00',))

    def test_a_relist_without_effect_is_released_and_the_cards_listed_one_by_one(self):
        # Live 2026-11-22: EA answered a relist with HTTP 426; the cards stayed
        # expired under their old trade ids and every later relist was refused
        # as a consumed generation.
        h = self.make(); self.inventory(h, sold=0, expired=3)
        for r in h.ea.inventory: r['item']['last_sale_price'] = 9000
        h.ea.save()
        self.refuse(h, (426,))
        self.due(h); h.controller.work.maintenance()
        self.assertEqual(self.work(h), [('relist_all', 'UNKNOWN')])
        self.due(h); h.controller.work.maintenance()
        self.assertEqual([op for op, _ in self.work(h, 'c4_work_rejected')], ['relist_all'])
        self.assertEqual(h.metrics('WRITE_NO_EFFECT')[-1]['reason'], 'RELIST_NO_EFFECT')
        self.assertEqual(self.work(h), [('list', 'CONFIRMED')]*3)
        self.assertEqual([r['trade_state'] for r in h.ea.inventory], ['active']*3)

    def unsent_relist(self, h):
        """A relist all the service refused before queueing it, in a process that stopped
        before it could release the intent (no command, no event, no marker)."""
        real = h.store.enqueue
        def refuse(c, peer):
            if c['operation'] == 'relist_all': raise ValueError('local_rejected')
            return real(c, peer)
        self.due(h)
        with patch.object(h.store, 'enqueue', side_effect=refuse), patch.object(Work, 'released', return_value=False):
            h.controller.work.maintenance()
        self.assertEqual(self.work(h), [('relist_all', 'UNKNOWN')])
        return h.store.db.execute('SELECT id FROM c4_work').fetchone()[0]

    def test_an_unsent_relist_is_released_after_more_cards_expire(self):
        # Live 2026-12-20: a stop cut off a relist all of 5 cards before it was queued. With
        # more cards expired the next relist all was a new action, so the old one was never
        # looked at again and blocked every relist as a consumed generation.
        h = self.make(); self.inventory(h, sold=0, expired=3)
        later = h.ea.inventory[2]; later.update(trade_state='active', expires=600); h.ea.save()
        cid = self.unsent_relist(h)
        later = h.ea.inventory[2]; later.update(trade_state='expired', expires=-1); h.ea.save()
        self.due(h); h.controller.work.maintenance()
        self.assertEqual(h.store.db.execute('SELECT id FROM c4_work_rejected').fetchall(), [(cid,)])
        self.assertEqual(h.metrics('WRITE_UNSENT')[-1]['reason'], 'NOT_ENQUEUED')
        self.assertEqual(self.work(h), [('relist_all', 'CONFIRMED')])
        self.assertEqual([op for op, _ in effects(h)].count('relist_all'), 1, 'sent to EA once')
        self.assertEqual([r['trade_state'] for r in h.ea.inventory], ['active']*3)

    def test_recovery_keeps_an_undispatched_relist_that_may_have_reached_the_queue(self):
        for mode in ('no_reply', 'event', 'queued', 'marker'):
            with self.subTest(mode=mode):
                h = self.make(); self.inventory(h, sold=0, expired=2)
                cid = self.unsent_relist(h)
                with h.store.db:
                    if mode == 'no_reply': h.store.db.execute('UPDATE c4_work SET completed_at=NULL WHERE id=?', (cid,))
                    elif mode == 'event': h.store.event(cid, 'INTENT', {})
                    elif mode == 'queued':
                        h.store.db.execute("INSERT INTO c4_commands SELECT id,body,'UNKNOWN',NULL FROM c4_work WHERE id=?", (cid,))
                    else: h.store.db.execute('INSERT INTO c4_tombstones SELECT action,id FROM c4_work WHERE id=?', (cid,))
                h.controller.work.recover_bulk()
                self.assertEqual(h.controller.work.state(cid), 'UNKNOWN')
                self.assertEqual(self.work(h, 'c4_work_rejected'), [])

    def queued_unclaimed(self, h, cid, state='UNKNOWN', kinds=('INTENT', 'UNCERTAIN')):
        """The queue's trail of a command enqueued and then given up unclaimed."""
        with h.store.db:
            h.store.db.execute("INSERT INTO c4_commands SELECT id,body,?,NULL FROM c4_work WHERE id=?", (state, cid))
            for kind in kinds: h.store.event(cid, kind, {})

    def test_a_queued_relist_the_page_never_claimed_is_released(self):
        # Live 2026-12-21: Edge restarted while a won card's listing waited in the queue.
        # The executor gave up (UNCERTAIN), the page never claimed it, and the unlisted card
        # left the transfer list without a bulk proof, so every later relist failed.
        h = self.make(); self.inventory(h, sold=0, expired=2)
        cid = self.unsent_relist(h)
        self.queued_unclaimed(h, cid)
        h.controller.work.recover_bulk()
        self.assertEqual([op for op, _ in self.work(h, 'c4_work_rejected')], ['relist_all'])
        reason = h.store.db.execute("SELECT body FROM c4_metrics WHERE kind='WRITE_UNSENT'").fetchone()[0]
        self.assertIn('NEVER_CLAIMED', reason)
        self.due(h); h.controller.work.maintenance()
        self.assertEqual(self.work(h), [('relist_all', 'CONFIRMED')])

    def test_a_queued_command_that_may_reach_the_page_is_kept(self):
        for mode in ('claimed', 'waiting', 'answered', 'no_intent', 'no_reply'):
            with self.subTest(mode=mode):
                h = self.make(); self.inventory(h, sold=0, expired=2)
                cid = self.unsent_relist(h)
                if mode == 'claimed': self.queued_unclaimed(h, cid, kinds=('INTENT', 'CLAIMED', 'UNCERTAIN'))
                elif mode == 'waiting': self.queued_unclaimed(h, cid, state='WAITING', kinds=('INTENT',))
                elif mode == 'answered': self.queued_unclaimed(h, cid, kinds=('INTENT', 'RESULT'))
                elif mode == 'no_intent': self.queued_unclaimed(h, cid, kinds=('UNCERTAIN',))
                else:
                    self.queued_unclaimed(h, cid)
                    with h.store.db: h.store.db.execute('UPDATE c4_work SET completed_at=NULL WHERE id=?', (cid,))
                h.controller.work.recover_bulk()
                self.assertEqual(h.controller.work.state(cid), 'UNKNOWN')
                self.assertEqual(self.work(h, 'c4_work_rejected'), [])

    def test_a_relist_is_kept_while_a_read_cannot_prove_it_had_no_effect(self):
        for mode in ('too_soon', 'relisted', 'gone'):
            with self.subTest(mode=mode):
                h = self.make(); self.inventory(h, sold=0, expired=3)
                self.refuse(h, (426,))
                self.due(h); h.controller.work.maintenance()
                cid = h.store.db.execute('SELECT id FROM c4_work').fetchone()[0]
                if mode == 'too_soon': h.clock.value += 5; h.ea.save()
                else:
                    h.clock.value += 120
                    if mode == 'relisted': h.ea.inventory[0]['trade_id'] = 'trade:'+'9'*24
                    else: h.ea.inventory = h.ea.inventory[1:]
                    h.ea.save()
                h.controller.work.inventory = None
                self.assertEqual(h.controller.work.release_no_effect(h.controller.work.pile()), 0)
                self.assertEqual(h.controller.work.state(cid), 'UNKNOWN')
                self.assertEqual(self.work(h, 'c4_work_rejected'), [])

    def test_an_already_stuck_refused_write_is_released_on_the_next_pass(self):
        h = self.make(); self.inventory(h)
        self.refuse(h)
        with patch.object(Work, 'release_refused', return_value=False):  # the previous version
            h.controller.work.maintenance()
        self.assertEqual(self.work(h), [('clear_sold', 'UNKNOWN')])
        h.controller.work.maintenance()
        self.assertEqual(self.work(h), [('clear_sold', 'CONFIRMED')])
        self.assertEqual([op for op, _ in self.work(h, 'c4_work_rejected')], ['clear_sold'])


    def test_a_refused_write_behind_an_older_unknown_one_is_released(self):
        h = self.make(); self.inventory(h)
        h.ea.lose_reply = True; h.ea.effect = False  # an older write whose outcome is unknown
        h.controller.work.maintenance()
        h.ea.lose_reply = False; h.ea.effect = True
        self.assertEqual(self.work(h), [('clear_sold', 'UNKNOWN')])
        # That sold card is cleared by hand; a later sale is cleared next and EA refuses it with 401.
        h.ea.inventory = [r for r in h.ea.inventory if r['trade_state'] != 'closed']
        extra = auction(123, 15000, 300); extra.update(trade_state='closed', current_bid=15000, expires=-1, bid_state='none')
        h.ea.inventory.append(extra); h.ea.save()
        self.refuse(h)
        with patch.object(Work, 'release_refused', return_value=False):  # stuck as before the fix
            h.controller.work.maintenance()
        self.assertEqual([s for _, s in self.work(h)], ['UNKNOWN', 'UNKNOWN'])
        h.controller.work.recover_bulk()
        self.assertEqual(self.work(h), [('clear_sold', 'UNKNOWN')], 'the refused one is released, the unknown one stays')
        self.assertEqual([op for op, _ in self.work(h, 'c4_work_rejected')], ['clear_sold'])


def local(c, at, *, requests=0, network=(), rtt=0, error='invalid_preconditions'):
    """The page's answer to a write it refused before calling EA (live 2026-12-04 19:32)."""
    return dict(command_id=c['id'], context=c['context'], fences=c['fences'], operation=c['operation'], schema=2,
                coverage=dict(complete=False, has_more=None),
                freshness=dict(network_at=None, observed_at=at, read_id=c['id'], request_count=requests, source='native'),
                result=dict(auctions=None, cache_invalidated=False, caps=None, credits=None, error=error, items=None,
                            network=list(network), status=None, success=False),
                timing=dict(ea_rtt_ms=rtt, native_helper_ms=0, native_service_ms=0.2))


class LocalRefusal(unittest.TestCase):
    """A write the page refused before any EA request had no effect and is released."""
    def test_classification(self):
        c = dict(id='a'*32, context={}, fences={}, operation='move')
        self.assertTrue(refused_locally(local(c, None)))
        for v in (local(c, None, requests=1), local(c, None, network=[dict(status=200)]), local(c, None, rtt=5),
                  local(c, None, error='ambiguous_network'), None, {}, dict(result=dict(success=False))):
            self.assertFalse(refused_locally(v), v)

    def make(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        h = harness(tmp.name); self.addCleanup(h.ea.world.close); self.addCleanup(h.close)
        return h

    def refuse_moves(self, h, times=1, **answer):
        original = h.ea.shared; left = [times]
        def shared(c, at):
            if c['operation'] == 'move' and left[0] > 0:
                left[0] -= 1; return local(c, at, **answer)
            return original(c, at)
        h.ea.shared = shared

    def moves(self, h, table='c4_work'):
        return [s for b, s in h.store.db.execute(f'SELECT body,state FROM {table} ORDER BY rowid') if json.loads(b)['operation'] == 'move']

    def test_a_won_card_refused_by_the_page_is_moved_on_a_later_pass(self):
        h = self.make(); won(h)
        self.refuse_moves(h)
        for _ in range(8):
            h.controller.step()
            if ('list', 1) in effects(h): break
        self.assertEqual(self.moves(h, 'c4_work_rejected'), ['UNKNOWN'], 'the refused move is archived')
        self.assertEqual(h.metrics('WRITE_REFUSED_LOCALLY')[-1]['operation'], 'move')
        self.assertIn(('move', 1), effects(h), 'and the card is moved by a fresh move')
        self.assertIn(('list', 1), effects(h))

    def test_a_refusal_with_a_request_stays_unknown(self):
        h = self.make(); won(h)
        self.refuse_moves(h, times=10, requests=1, network=[dict(method='PUT', path='/ut/game/fc27/item', status=500)], rtt=80)
        for _ in range(4): h.controller.step()
        self.assertEqual(self.moves(h, 'c4_work_rejected'), [])
        self.assertEqual(self.moves(h), ['UNKNOWN'], 'never repeated')


if __name__ == '__main__': unittest.main(verbosity=2)
