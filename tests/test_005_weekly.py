"""Weekly book (user 2026-12-06); offline synthetic EA.

No new bids Thursday 00:00 to Saturday 00:00 (Romania time). Saturday 00:00 to Sunday 12:00
a won card joins the weekly book while that book holds at most weekly_share of all assets;
it is listed at the smallest legal tick >= paid * (1 + markup) / 0.95 with a one-tick start,
and the book a card joined never changes.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT),str(ROOT/'tests')]
import controller_policy_fixture as fixture
from controller_policy_fixture import Harness
from controller_work_fixture import harness, won, effects
from fc_access.controller_v1 import weekly
from fc_access.controller_v1.config import ControllerConfig
from fc_access.controller_v1.controller import Controller

UTC=timezone.utc
# 2030-01-01 is a Tuesday; Romania is UTC+2 in winter.
TUESDAY=datetime(2030,1,1,10,tzinfo=UTC)
THURSDAY=datetime(2030,1,3,10,tzinfo=UTC)       # 12:00 Romania
SATURDAY=datetime(2030,1,5,8,tzinfo=UTC)        # 10:00 Romania


def at(base):
    """Patch the fixture clock to start at ``base`` (bound at harness construction)."""
    return patch.object(fixture.Clock,'now',lambda self:base+timedelta(seconds=self.value))


def configured(h,**values):
    h.config=replace(h.config,**values)
    h.controller=Controller(h.store,h.adapter,h.cache,config=h.config,ids=h.ids,clock=h.clock.clock,sleep=h.clock.sleep)
    h.controller.ids=h.controller.prices.command_ids=h.controller.pricing.command_ids=h.ids
    h.controller.resume()
    return h


class Calendar(unittest.TestCase):
    def phase(self,*a):return weekly.phase(datetime(*a,tzinfo=UTC))

    def test_winter_boundaries_in_romania_time(self):
        # Thursday 10 Dec 2026 00:00 Romania = Wednesday 22:00 UTC.
        self.assertEqual(self.phase(2026,12,9,21,59),weekly.FLIP)
        self.assertEqual(self.phase(2026,12,9,22,0),weekly.SAVING)
        self.assertEqual(self.phase(2026,12,11,15,59),weekly.SAVING)
        self.assertEqual(self.phase(2026,12,11,16,0),weekly.FRIDAY_CRASH)      # Friday 18:00
        self.assertEqual(self.phase(2026,12,11,21,59),weekly.FRIDAY_CRASH)
        self.assertEqual(self.phase(2026,12,11,22,0),weekly.WEEKLY_BUY)        # Saturday 00:00
        self.assertEqual(self.phase(2026,12,13,9,59),weekly.WEEKLY_BUY)
        self.assertEqual(self.phase(2026,12,13,10,0),weekly.FLIP)              # Sunday 12:00
        self.assertEqual(self.phase(2026,12,14,12,0),weekly.FLIP)              # Monday

    def test_summer_time_moves_every_boundary_an_hour_earlier_in_utc(self):
        # 2 July 2026 is a Thursday; Romania is UTC+3 (EEST).
        self.assertEqual(self.phase(2026,7,1,20,59),weekly.FLIP)
        self.assertEqual(self.phase(2026,7,1,21,0),weekly.SAVING)
        self.assertEqual(self.phase(2026,7,3,14,59),weekly.SAVING)
        self.assertEqual(self.phase(2026,7,3,15,0),weekly.FRIDAY_CRASH)
        # The switches: last Sunday of March / October at 01:00 UTC.
        self.assertEqual(weekly.romania(datetime(2026,3,29,0,59,tzinfo=UTC)).hour,2)
        self.assertEqual(weekly.romania(datetime(2026,3,29,1,0,tzinfo=UTC)).hour,4)
        self.assertEqual(weekly.romania(datetime(2026,10,25,0,59,tzinfo=UTC)).hour,3)
        self.assertEqual(weekly.romania(datetime(2026,10,25,1,0,tzinfo=UTC)).hour,3)

    def test_phase_end(self):
        self.assertEqual(weekly.phase_end(datetime(2026,12,11,15,0,tzinfo=UTC)),3600)   # Friday 17:00 -> 18:00
        self.assertEqual(weekly.phase_end(datetime(2026,12,9,21,0,tzinfo=UTC)),3600)    # Wednesday 23:00 -> Thursday


class Rules:
    """Native ticks: 100 below 10,000, 250 up to 50,000."""
    def __init__(self,maximum=50000):self.maximum=maximum
    def step(self,v):return 100 if v<10000 else 250
    def floor(self,v):
        if v<10000:return v//100*100
        return 10000+(v-10000)//250*250
    def above(self,v):return v+self.step(v)


class Prices(unittest.TestCase):
    def test_listing_price_is_the_smallest_tick_returning_the_markup_after_tax(self):
        r=Rules()
        self.assertEqual(weekly.listing_price(r,3600,0.20),4600)     # 3600*1.2/0.95 = 4547.4
        self.assertEqual(weekly.listing_price(r,9500,0.20),12000)    # exactly 12000
        self.assertEqual(weekly.listing_price(r,7900,0.20),10000)    # 9978.9 -> 10000
        self.assertEqual(weekly.listing_price(r,8000,0.20),10250)    # 10105.3 -> 10250
        for paid in (2600,3600,4400,7900,8000,11000):
            p=weekly.listing_price(r,paid,0.20)
            self.assertGreaterEqual(0.95*p,1.2*paid);self.assertLess(r.floor(p-1),weekly.target_price(paid,0.20))
        self.assertIsNone(weekly.listing_price(Rules(maximum=4000),3600,0.20))

    def test_price_allowed(self):
        self.assertTrue(weekly.price_allowed(4600,3600,0.20))
        self.assertFalse(weekly.price_allowed(4500,3600,0.20))     # below +20% after tax
        self.assertFalse(weekly.price_allowed(6000,3600,0.20))     # far above the target

    def test_share_counts_coins_and_every_held_card(self):
        # 78k coins, 78k held: half of all assets is 78k.
        self.assertTrue(weekly.is_weekly(70000,4000,74000,78000,0.5))
        self.assertFalse(weekly.is_weekly(76000,4000,74000,78000,0.5))
        self.assertTrue(weekly.is_weekly(0,4000,4000,0,0.5))
        self.assertFalse(weekly.is_weekly(0,4000,3000,0,0.5))

    def test_config(self):
        c=ControllerConfig()
        self.assertEqual((c.weekly,c.weekly_share,c.weekly_markup),(False,0.5,0.20))
        for bad in (dict(weekly=1),dict(weekly_share=0),dict(weekly_share=1.5),dict(weekly_markup=True),dict(weekly_markup=-0.1)):
            with self.assertRaises(ValueError,msg=bad):ControllerConfig(**bad)


class Hold(unittest.TestCase):
    def run_steps(self,base,on):
        self.enterContext(at(base))
        h=Harness(self.enterContext(tempfile.TemporaryDirectory()),3);self.addCleanup(h.close)
        configured(h,weekly=on)
        for _ in range(4):h.controller.step()
        return h

    def test_no_bids_from_thursday(self):
        h=self.run_steps(THURSDAY,True)
        self.assertEqual(h.calls('bid'),[])
        self.assertIn('WEEKLY_SAVING',[m.get('reason') for m in h.metrics('ACQUISITION_HOLD')])

    def test_bids_on_thursday_without_the_weekly_book_and_on_saturday_with_it(self):
        self.assertTrue(self.run_steps(THURSDAY,False).calls('bid'))

    def test_bids_on_saturday(self):
        self.assertTrue(self.run_steps(SATURDAY,True).calls('bid'))


class Listing(unittest.TestCase):
    def make(self,base,**values):
        self.enterContext(at(base))
        h=harness(self.enterContext(tempfile.TemporaryDirectory()));self.addCleanup(h.ea.world.close);self.addCleanup(h.close)
        return configured(h,list_markup=500,list_start='low',weekly=True,**values)

    def listed(self,h):
        won(h);member=h.controller.journal.members()[0]
        for _ in range(2):h.controller.step()
        self.assertEqual(effects(h),[('list',1),('move',1)])
        return member,h.calls('list')[0]['command']['params']

    def book(self,h):return [r for r in h.store.db.execute('SELECT book,paid FROM c4_books')]

    def test_a_saturday_win_lists_at_plus_20_after_tax_with_a_one_tick_start(self):
        h=self.make(SATURDAY,bid_at_cap=True);member,p=self.listed(h)
        self.assertEqual(self.book(h),[('weekly',p['paid'])])
        self.assertGreaterEqual(0.95*p['buy_now_price'],1.2*p['paid'])
        self.assertTrue(weekly.price_allowed(p['buy_now_price'],p['paid'],0.20))
        self.assertGreater(p['buy_now_price'],member['resale_price']+500)
        self.assertGreater(p['starting_bid'],member['resale_price'],'one tick below the buy-now, not the low')
        self.assertEqual(h.metrics('BOOK')[0]['book'],'weekly')

    def test_a_weekly_card_won_far_under_its_low_lists_at_the_flip_price(self):
        h=self.make(SATURDAY);member,p=self.listed(h)    # the fixture wins at 150 on a 12,000 card
        self.assertEqual(self.book(h),[('weekly',p['paid'])])
        self.assertGreater(p['buy_now_price'],member['resale_price']);self.assertLessEqual(p['buy_now_price'],member['resale_price']+500)
        self.assertGreater(p['starting_bid'],member['resale_price'],'one tick below the buy-now, not the low')

    def test_a_tuesday_win_is_a_flip(self):
        h=self.make(TUESDAY);member,p=self.listed(h)
        self.assertEqual(self.book(h),[('flip',p['paid'])])
        self.assertLessEqual(p['buy_now_price'],member['resale_price']+500)
        self.assertLessEqual(p['starting_bid'],member['resale_price'])

    def test_a_saturday_win_beyond_the_share_is_a_flip(self):
        h=self.make(SATURDAY,weekly_share=0.001);member,p=self.listed(h)
        self.assertEqual(self.book(h),[('flip',p['paid'])])
        self.assertLessEqual(p['buy_now_price'],member['resale_price']+500)

    def test_the_book_is_kept_once_decided(self):
        h=self.make(SATURDAY,bid_at_cap=True);won(h);h.controller.step()
        captured=[];real=h.controller.work.dispatch
        def capture(op,p):
            if op=='move':return real(op,p)
            captured.append((op,p))
        with patch.object(h.controller.work,'dispatch',side_effect=capture):h.controller.step()
        self.assertEqual(self.book(h)[0][0],'weekly')
        with patch.object(weekly,'phase',return_value=weekly.FLIP):
            for _ in range(8):
                if h.calls('list'):break
                h.controller.step()
        p=h.calls('list')[0]['command']['params']
        self.assertTrue(weekly.price_allowed(p['buy_now_price'],p['paid'],0.20))
        with self.assertRaises(sqlite3.IntegrityError):
            with h.store.db:h.store.db.execute("UPDATE c4_books SET book='flip'")

    def test_dispatch_authority_holds_a_weekly_card_at_its_price(self):
        h=self.make(SATURDAY,bid_at_cap=True);won(h);h.controller.step();resale=h.controller.journal.members()[0]['resale_price']
        captured=[];real=h.controller.work.dispatch
        def capture(op,p):
            if op=='move':return real(op,p)
            captured.append((op,p))
        with patch.object(h.controller.work,'dispatch',side_effect=capture):h.controller.step()
        op,p=captured[0];self.assertEqual(op,'list')
        for bad in (dict(p,buy_now_price=resale+500),                       # the flip price
                    dict(p,starting_bid=resale-resale%100),                  # a start at the low
                    dict(p,paid=p['paid']-100)):                             # another cost
            with self.assertRaises((ValueError,sqlite3.IntegrityError),msg=bad):real(op,bad)
        self.assertEqual(effects(h),[('move',1)])
        real(op,p);self.assertEqual(effects(h),[('list',1),('move',1)])


if __name__=='__main__':unittest.main(verbosity=2)
