"""The bot holds up to CARD_LIMIT cards (100; 50 until 2026-12-19), offline."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from controller_work_fixture import harness,won,effects
from native_price_fixture import auction
from fc_access.controller_v1.store import CARD_LIMIT
from fc_access.production_v1.contracts import stamp


class CardLimit(unittest.TestCase):
    def setUp(self):
        self.addCleanup(patch.stopall)
        patch('socket.socket',side_effect=AssertionError('fixture_network_forbidden')).start()

    def make(self,held,n=2):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        h=harness(tmp.name,n);self.addCleanup(h.ea.world.close);self.addCleanup(h.close)
        rows=[auction(123,15000,i+100) for i in range(held)]
        for r in rows:r.update(trade_state='active',current_bid=0,expires=9000,bid_state='none',native_is_won=False)
        h.ea.inventory=rows
        return h

    def bids(self,held):
        h=self.make(held);h.controller.step()
        return len(h.calls('bid'))

    def test_the_limit_is_the_transfer_list_size_ea_reported(self):
        self.assertEqual(CARD_LIMIT,100)

    def test_more_than_fifty_cards_do_not_stop_bidding(self):
        for held in (0,49,50,51,75,98):self.assertEqual(self.bids(held),2,held)

    def test_bids_never_pass_the_limit(self):
        self.assertEqual(self.bids(99),1)
        self.assertEqual(self.bids(100),0)

    def test_a_full_list_is_an_ordinary_outcome(self):
        h=self.make(100);h.controller.step()
        state=h.store.db.execute("SELECT json_extract(body,'$.state') FROM c4_metrics WHERE kind='ACQUISITION' ORDER BY seq DESC LIMIT 1").fetchone()
        self.assertEqual(state[0],'CAPACITY_FULL')

    def test_a_win_is_moved_and_listed_past_fifty_cards(self):
        for held in (50,80,98):
            h=self.make(held);won(h)
            for _ in range(6):h.controller.step()
            self.assertEqual(effects(h),[('list',1),('move',1)],held)
            self.assertEqual(len(h.ea.inventory),held+1)

    def test_bulk_relist_takes_a_full_list(self):
        for held in (51,100):
            h=self.make(held,0)
            for r in h.ea.inventory:r.update(trade_state='expired',expires=-1)
            h.ea.save();h.controller.work.inventory=h.controller.work.pile()
            due=h.store.db.execute('SELECT next_due FROM c4_maintenance').fetchone()[0]
            h.clock.value+=(stamp(due)-h.clock.now()).total_seconds()
            h.controller.work.maintenance()
            self.assertEqual(effects(h),[('relist_all',1)],held)
            self.assertEqual({r['trade_state'] for r in h.ea.inventory},{'active'},held)

    def test_a_win_waits_while_the_list_is_full(self):
        h=self.make(98);won(h)
        # The user fills the list by hand before the win is moved.
        h.ea.inventory+=[auction(123,15000,900+i) for i in range(2)]
        for r in h.ea.inventory[-2:]:r.update(trade_state='active',current_bid=0,expires=9000,bid_state='none',native_is_won=False)
        for _ in range(4):h.controller.step()
        self.assertEqual(effects(h),[])
        self.assertEqual([m['state'] for m in h.controller.journal.members() if m['state']=='PENDING_WIN'],['PENDING_WIN'])


if __name__=='__main__':unittest.main()
