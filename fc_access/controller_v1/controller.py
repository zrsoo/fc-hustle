"""Sequential ACQUIRING -> MANAGING -> MAINTENANCE policy; explicit steps.

Each phase owns its writes: initial bids in ACQUIRING, rebids in MANAGING and
every account maintenance write (won-item move/list, clear_sold, relist_all and
clear_lost when the watch list is at capacity) only in MAINTENANCE. After a
maintenance write no bid is sent for ``maintenance_gap`` seconds.

The hosting application supplies a single owned SerializedExecutor, an isolated
store and completed quote cache. Verified win handling is integrated. No actors or
timers are launched here. step() is finite; run() has no acquisition backoff.
"""
from copy import deepcopy
from dataclasses import asdict
from datetime import timedelta
import math
import json
import re
import secrets
import statistics
import time
import zlib

from fc_access.production_v1.contracts import Search, stamp, parse_response, fresh
from fc_access.production_v1.prices import PriceService, CardKey
from fc_access.production_v1.pricing import PricingService, affordable_cap
from .config import ControllerConfig
from .executor import SerializedExecutor
from .journal import BatchJournal
from .store import CARD_LIMIT
from .collector import below
from . import weekly
from .semantic import search_refused


SAFE_ERRORS = {'ValueError','TypeError','KeyError','RuntimeError','TimeoutError','OSError','IndexError',
               'AttributeError','LookupError','ConnectionError','PermissionError','SupervisionLost'}
# Relist-only holds read coins at most this often while the collector keeps EA
# answering: every ~30 s hold read them, ~80 of a ~700 requests/h lane (live 2026-11-28).
HOLD_BALANCE_INTERVAL = 300.
# Step-up test (config.step_up): an auction is entered only while its next bid is at
# most this share of the resale price, so every cap arm starts from the same place.
STEP_UP_ENTRY = 0.35
# ...and a round starts no new price quote after this long: a quote costs two searches
# (~4 s), and the auctions found end within seconds or minutes.
STEP_UP_QUOTING = 20.
# ...and takes at most this many: one cycle (a read, a bid on each, a readback, 2 s
# apart) must fit well inside the ~30 s every late bid leaves on an auction's clock.
STEP_UP_SELECT = 6
# Overlap (config.overlap): a short round during bidding wars. Every bid puts an auction's
# clock back to ~30 s, so a round of ~16 s started with more than OVERLAP_MIN left on the
# soonest live auction cannot cost an answer. It prices nothing new, bids on at most
# QUICK_BIDS auctions and drops them if it is already slow (6 requests, 2 s each).
OVERLAP_MIN = 26.
QUICK_BIDS = 2
# Pause after EA refuses a bid for load (426, 429, 5xx): doubles from the first to the last
# while every try is refused, and starts again after an accepted one.
BID_THROTTLE_PAUSE = (60., 900.)
# Lean (config.lean): our auctions are read only within LEAN_EDGE s of the soonest end we can
# still answer, then at most every LEAN_POLL s (a rival's bid leaves about 30 s); otherwise only
# when nothing was sent for LEAN_HEARTBEAT s (the watchdog wants a fresh EA answer every 90 s).
LEAN_EDGE = 50.
LEAN_POLL = 10.
LEAN_HEARTBEAT = 60.
# Lean: after a round that found nothing to bid on, the next waits this long (each round is
# about four requests; live 2026-12-02 07:45-07:55, 33 empty rounds made 132 of 168 requests).
LEAN_EMPTY_WAIT = 30.
QUICK_YIELD_WIN = 300.
QUICK_YIELD_LATE = 600.
# Seconds between maintenance passes while a relist is owed (an unclear read, or cards
# going one by one after EA refused relist all), holding or with live auctions alike.
OWED_RELIST_RETRY = 30
QUICK_IDLE = 45.
REFUSED_SECONDS = 120.
QUICK_LATE = 14.
# A walked low is used for this long, and a walk takes at most this many searches.
WALK_FRESH = 1800.
WALK_STEPS = 3
# Seconds of monitoring per managing cycle when every live auction is past our cap.
MONITOR_SLICE = 8.
# ...and answers a rival only inside this many seconds of the end: a bid there puts
# the clock back to ~30 s, while an earlier one only raises the price.
STEP_UP_REBID_LEFT = 45.
# A card whose low reads at least LOW_HISTORY_RATIO times the median of its own recorded
# search lows (over LOW_HISTORY_SPAN, leaving out the last LOW_HISTORY_GAP) is not bid on:
# that low is a search artefact, not the market (live 2026-12-16 07:50: bronze keeper
# 50412366 read 2,200 on a page of 3-5 listings against a 200 median over 39 searches;
# won at 1,800, worth ~200). Needs LOW_HISTORY_MIN recorded lows; with fewer, no check.
LOW_HISTORY_RATIO = 1.5
LOW_HISTORY_SPAN = 2*86400.
LOW_HISTORY_GAP = 1800.
LOW_HISTORY_MIN = 4


def error_code(error):
    """Finite diagnostic for an exception: its type, plus its message only when the
    message is itself a code (lower_snake_case), never free text or values."""
    name=type(error).__name__
    name=name if name in SAFE_ERRORS else 'Exception'
    text=str(error)
    return f'{name}:{text}' if re.fullmatch(r'[a-z0-9_]{1,64}',text) else name


# How an auction's bids are raised (config.bid_styles, ledger cycle 7): by the next increment,
# by rungs at these shares of our cap, or straight to the cap. Fixed by the trade id.
LADDER_RUNGS = (0.5, 0.75, 1.0)


def bid_style(trade_id, styles):
    return styles[zlib.crc32(('style'+trade_id).encode())%len(styles)] if styles else 'step'


def step_up_arm(trade_id, shares):
    """The cap share of this auction: fixed by its trade id, so a retry keeps it."""
    return shares[zlib.crc32(trade_id.encode())%len(shares)]


def identity(row):
    return dict(trade_id=row['trade_id'],item_id=row['item']['item_id'],definition_id=row['item']['definition_id'])


class Controller:
    def __init__(self, store, adapter, cache, *, config=None, ids=lambda:secrets.token_hex(16),
                 clock=time.monotonic, sleep=time.sleep, win_handler=None, rules=None, market=None):
        self.store,self.adapter,self.native=store,adapter,adapter.native
        self.config=config or ControllerConfig()
        if not isinstance(adapter.executor,SerializedExecutor) or self.native.executor is not adapter.executor:
            raise ValueError('one_serialized_executor_required')
        if adapter.executor.spacing!=self.config.request_spacing:
            raise ValueError('pacing_config_mismatch')
        if store.peer!={'context':adapter.context,'fences':adapter.fences}:
            raise ValueError('attached_scope_required')
        store.check_peer({'context':adapter.context,'fences':adapter.fences})
        self.ids,self.clock,self.sleep,self.now=ids,clock,sleep,store.now
        # Listing (maintenance) always asks the page: its authority needs recorded
        # native tick answers. Acquisition pricing may answer from the durable
        # store (stored_price_rules); both write every native answer to it.
        if self.config.stored_price_rules and rules is None:raise ValueError('price_rule_store_required')
        self.rules=rules
        self.prices=PriceService(self.native,ids,rules=rules)
        self.market=PriceService(self.native,ids,rules=rules,use_rules=True) if self.config.stored_price_rules else self.prices
        self.rules_prepared=None
        # Bid caps (and the listing price locked to them) come only from quotes
        # younger than quote_max_age.
        cache.ttl=self.config.quote_max_age
        # Market history: pricing searches are recorded as they happen.
        self.market_data=market
        self.market_searches=[]
        # Full market data collection (config.collect): read-only streams in holds.
        from .collector import Collector
        self.collector=Collector(self) if self.config.collect and market is not None else None
        from .holdout import Holdout
        self.holdout=Holdout(self) if self.config.holdout and market is not None else None
        from .monitor import Monitor
        self.monitor=Monitor(self) if self.config.modes and market is not None else None
        # True lows found by a walk (config.walk_low): card -> (low, clock, quoted low, searches).
        self.walked={}
        # Opening bids EA denied in a row (config.modes): two start a block.
        self.denied_run=0
        # A short round running during a war, and the last half hour whose setting was logged.
        self.quick=False;self.overlap_logged=None
        # Auctions a status read refused (not selected again until then), no short round before
        # quick_hold, and since when a verified win waits for listing.
        self.refused={};self.quick_hold=0.;self.win_since=None
        # Bids EA refused for load: until when no bid is sent, and the next pause.
        self.bid_hold_until=0.;self.bid_pause=BID_THROTTLE_PAUSE[0]
        # Lean: when our auctions were last read.
        self.lean_read=None;self.round_hold=0.
        self.pricing=PricingService(self.native,ids,cache,fetch=self._pricing_fetch)
        self.lock=store.controller_lock
        if not self.lock.acquire(blocking=False):raise RuntimeError('controller_step_already_running')
        try:
            self.journal=BatchJournal(store)
            self.journal.recover()
        finally:self.lock.release()
        self.win_handler=win_handler
        self.win_watch_at=None  # clock of the last watched read made to renew won cards' selectors
        adapter.executor.guard=store.dispatch_guard
        # Dispatch-time listing authority (work.validate) reads the same markup.
        store.list_markup=self.config.list_markup
        store.list_start=self.config.list_start
        store.weekly_markup=self.config.weekly_markup
        from .work import Work
        self.work=Work(self)
        self.last_cycle=None
        # After a restart the page can map only auctions present in the fresh
        # watch list. Members whose auction left it (e.g. won and moved off it by
        # EA) cannot be status-read in this runtime; they stay members with an
        # unknown outcome and never block management of the others.
        self.unmapped=set()
        # Acquisition holds (monotonic deadlines): EA search throttle and 461 bursts.
        self.search_hold_until=0.
        self.denial_hold_until=0.
        self.band_index=0
        # Band fallback (config.band_fallback): index of the band the next round searches.
        self.fallback_level=0
        # Bid budget (config.bid_budget/bid_hourly): wall times of bid requests sent, last 24 h.
        self.bid_times=None
        # Credit gate: armed by an EA 470 NOT_ENOUGH_CREDIT. Bids above the last
        # balance read (refreshed at most every 30 s) are held instead of sent.
        self.credit_gate=False
        self.credit_view=None
        self.low_credit_maintenance=None
        # Coin reservation: per-band smallest cap seen in its last search (expires),
        # and whether the last round found that no band fits the spendable coins.
        self.band_floor={}
        self.coins_short=False
        self.last_maintenance=None
        # Diagnostics that log only on change (per auction, per decision point).
        self.hold_reasons={}
        self.last_interleave_wait=None
        self.last_hold_handoff=None
        self.credit_held_now=None
        # 461 wave: rounds whose opening bids were all denied, since the last
        # accepted opening bid (None when no wave is under way).
        self.denial_wave=None
        # Auctions outbid beyond our cap: prices only rise, so we can never act on
        # them again. They are still read until settled, but neither hold the
        # interleave window shut nor reserve coins.
        self.priced_out=set()
        self.rounds=0
        self.band_order_logged=None
        self._restore_band_floors()
        self.mapping_refresh_needed=any(
            json.loads(row[0])['peer']!=store.peer for m in self.journal.members()
            for row in store.db.execute('SELECT body FROM c4_batches WHERE id=?',(m['batch_id'],)))

    def status(self):
        work=getattr(self,'work',None)
        return dict(**self.journal.state(),members=self.journal.members(),**self.journal.uncertainty(),
            maintenance=work.status() if work else {})

    def stop(self):
        return self._control('STOPPED')

    def pause(self):
        return self._control('PAUSED')

    def resume(self):
        self.store.check_peer({'context':self.adapter.context,'fences':self.adapter.fences})
        self.journal.checkpoint(lifecycle='RUNNING',reason='OPERATOR_RUN')
        return self.status()

    def _control(self, state):
        self.store.check_peer({'context':self.adapter.context,'fences':self.adapter.fences})
        with self.store.lock,self.store.db:
            self.journal.checkpoint(lifecycle=state,reason='OPERATOR_'+state)
            self.store.db.execute("UPDATE c4_commands SET state='UNKNOWN' WHERE state='WAITING'")
        # Dispatch checks the durable lifecycle again after pacing. This lock
        # drains the sole in-flight call; no maintenance thread is launched.
        with self.adapter.executor.lock:pass
        return self.status()

    def _read(self, op, **params):
        return self.native.read(self.ids(),op,params)

    def step(self):
        self.store.require_supervision()
        if not self.lock.acquire(blocking=False):raise RuntimeError('controller_step_already_running')
        try:
            if self.journal.state()['lifecycle']!='RUNNING':return self.status()
            self.store.check_peer({'context':self.adapter.context,'fences':self.adapter.fences})
            phase=self.journal.state()['phase']
            if phase=='MANAGING':self._manage()
            elif phase=='MAINTENANCE':self._maintain()
            elif self._window_closed():pass
            elif self._gap_wait():pass
            elif self._acquisition_hold():pass
            elif self._lean_wait():pass
            else:self._acquire()
            return self.status()
        finally:self.lock.release()

    def run(self, *, steps=None, progress=None):
        self.resume()
        count=0
        while self.journal.state()['lifecycle']=='RUNNING' and (steps is None or count<steps):
            if progress:progress(self.status())
            state=self.step();count+=1
            if progress:progress(state)

    def _acquire(self):
        j=self.journal;bid=self.ids();start=self.clock()
        quick,self.quick=self.quick,False
        j.begin(bid,asdict(self.config),self.now().isoformat())
        burst=None;handoff=None;expiry_misses=0;long_skips=0;retries={};denied=0;attempted=0;coin_skips=0;accepted=0
        page=None;pages_skipped=0
        found=None;n_eligible=None;n_selected=None;band=None;spendable=None;spendable_start=None;min_skipped=None;cheapest=None;floor=None
        interleaved=self.config.interleave and any(self._needs_status(m) for m in j.members())
        price_before=dict(self.market.stats)
        try:
            if not quick:self._prepare_rules(bid)
            price_before=dict(self.market.stats)  # warm-up is reported by PRICE_RULES
            balance_id=self.ids()
            try:balance=self.adapter.read(balance_id,'balance')
            except Exception:
                j.update_batch(bid,state='READ_FAILED',reason='CREDITS_READ_FAILED');return
            if not balance['success']:
                j.update_batch(bid,state='READ_FAILED',reason='CREDITS_READ_FAILED');return
            j.update_batch(bid,balance_read_id=balance_id,credits=balance['credits'],credits_at=balance['network_at'])
            self.credit_view=(balance['credits'],self.clock())
            if balance['credits']<=self.config.entry_threshold and self.config.low_credit_hold:
                # Coins are tied up in listings and highest bids: wait for sales and
                # settlements instead of halting; members keep being managed.
                j.metric(bid,'LOW_CREDITS',credits=balance['credits'],threshold=self.config.entry_threshold)
                self.low_credit_maintenance=self.clock()  # maintenance follows this batch
                j.update_batch(bid,state='LOW_CREDITS',reason='ENTRY_CREDITS_AT_OR_BELOW_THRESHOLD');return
            if balance['credits']<=self.config.entry_threshold:
                reason='ENTRY_CREDITS_AT_OR_BELOW_THRESHOLD'
                j.update_batch(bid,state='HALTED',reason=reason)
                j.checkpoint(lifecycle='HALTED',reason=reason);return
            spendable=None
            if self.config.coin_reservation:
                reserved,claims=self._reserved(detail=True)
                spendable=spendable_start=balance['credits']-reserved
                j.update_batch(bid,reserved=reserved,spendable=spendable,claims=claims)
                band=self._fitting_band(spendable)
                if band is None:
                    # Nothing can be funded: wait for settlements and sales; members
                    # stay managed and maintenance keeps relisting.
                    self.coins_short=True
                    self.low_credit_maintenance=self.clock()
                    j.metric(bid,'COINS_RESERVED',credits=balance['credits'],reserved=reserved,spendable=spendable)
                    j.update_batch(bid,state='COINS_RESERVED',reason='NO_BAND_FITS');return
                self.coins_short=False
            else:
                if self.config.band_fallback:band=self.config.bands[self.fallback_level%len(self.config.bands)]
                else:
                    band=self.config.bands[self.band_index%len(self.config.bands)]
                    self.band_index+=1
            page=0
            while True:
                page+=1
                try:discovery=self.native.search(self.ids(),Search.discovery(page=page,max_bid=band[0],min_buy=band[1]))
                except ValueError as error:
                    if str(error)!='service_failed':raise
                    # EA refused the search (HTTP 429 throttle): no acquisition for a while;
                    # managing and maintenance continue.
                    self.search_hold_until=self.clock()+self.config.throttle_pause
                    j.metric(bid,'SEARCH_THROTTLED',pause=self.config.throttle_pause,band=list(band))
                    j.update_batch(bid,state='THROTTLED',reason='SEARCH_THROTTLED');return
                at=discovery['freshness']['network_at']
                rows=discovery['result']['auctions'] or []
                age=(self.now()-stamp(at)).total_seconds()
                # A busy market fills a page with auctions in their last seconds: step to
                # the next page (results are ordered by time left) when none has enough.
                if (any(r['expires']-age>self.config.min_seconds_left for r in rows) or
                        page>=(1 if quick else self.config.discovery_pages) or len(rows)<21):break
                pages_skipped+=1
            found=len(rows)
            j.update_batch(bid,discovery=discovery,discovery_at=at,band=list(band),discovery_page=page)
            # Price each exact version once; the imported service owns all cache,
            # exclusion, early rejection, tax and native flooring policy.
            quotes={};rules_by_version={};prepared=[];eligible=[];trades=set();items=set()
            existing={m['target']['trade_id'] for m in j.members()}
            for row in discovery['result']['auctions']:
                t=identity(row)
                if t['trade_id'] in trades or t['item_id'] in items:continue
                trades.add(t['trade_id']);items.add(t['item_id'])
                if t['trade_id'] in existing or row['trade_state']!='active' or row['bid_state'] not in {'none','outbid'} or row['item']['untradeable'] is not False:continue
                retry=self._retry_of(t)
                if retry is False:continue
                if row['expires']-(self.now()-stamp(at)).total_seconds()<=self.config.min_seconds_left:
                    expiry_misses+=1;continue
                if self.config.max_auction_seconds and row['expires']-(self.now()-stamp(at)).total_seconds()>self.config.max_auction_seconds:
                    long_skips+=1;continue
                if retry is not None:retries[t['trade_id']]=retry
                version=t['definition_id']
                if quick and not self._ready(version):continue
                if version not in rules_by_version:
                    try:
                        rules_by_version[version]=self.market.load(key=CardKey(version))
                    except Exception:
                        rules_by_version[version]=None
                rules=rules_by_version[version]
                if not rules:continue
                try:minimum=self._minimum(row,rules)
                except Exception:continue
                if minimum is not None:prepared.append((row,minimum,rules))
            # An illegal/expensive first row must not poison its whole version.
            # Price the cheapest legal representative once. Subsequent calls use
            # completed hits and still apply candidate-specific exclusions.
            quoting=self.clock()
            for row,minimum,rules in sorted(prepared,key=lambda v:v[1]):
                version=row['item']['definition_id']
                if self.config.step_up and self.clock()-quoting>STEP_UP_QUOTING:break
                if version not in quotes:
                    quotes[version]=self.pricing.quote(row,rules,X=self.config.margin)
                    if self.config.walk_low:self._walk_low(bid,version,quotes[version])
            history={}
            for row,minimum,rules in prepared:
                t=identity(row);quote=quotes.get(t['definition_id'])
                if quote is None or not quote.completed:continue
                quote=self.pricing.quote(row,rules,X=self.config.margin)
                if quote.status!='COMPLETE' or not quote.completed:continue
                if minimum is None or quote.max_affordable_bid is None or minimum>quote.max_affordable_bid or row['buy_now_price'] and minimum>=row['buy_now_price']:continue
                cap=quote.max_affordable_bid;extra={};resale=quote.resale_price
                if self.config.walk_low:
                    w=self.walked.get(t['definition_id'])
                    if w and self.clock()-w[1]<WALK_FRESH and w[0]<resale:
                        resale=w[0];extra=dict(quoted_price=quote.resale_price)
                        try:cap=affordable_cap(rules,resale,self.config.margin)
                        except (ValueError,TimeoutError):continue
                        if cap is None or minimum>cap:continue
                key=(t['definition_id'],resale)
                if key not in history:
                    history[key]=self._low_above_history(*key)
                    if history[key] is not None:
                        j.metric(bid,'LOW_ABOVE_HISTORY',definition_id=key[0],low=resale,median=history[key])
                if history[key] is not None:continue
                if self.config.step_up:
                    arm=step_up_arm(t['trade_id'],self.config.step_up)
                    # Rounded down to a 50-coin value first: those ticks are stored.
                    cap=min(cap,rules.floor(int(arm*resale)//50*50) or 0)
                    if minimum>min(cap,self.config.entry_share*resale):continue
                    extra['arm']=arm
                eligible.append(dict(target=t,row=row,read_id=discovery['command_id'],observed_at=at,
                    deadline=(stamp(at)+timedelta(seconds=row['expires'])).isoformat(),minimum=minimum,**extra,
                    cap=cap,resale_price=resale,quote=asdict(quote)))
                if t['trade_id'] in retries:eligible[-1]['retry_of']=retries[t['trade_id']]
            n_eligible=len(eligible)
            if eligible:cheapest=min(c['cap'] for c in eligible)
            # The band's floor is a price, not a timing: the cheapest bid limit of any
            # listing on the page, whatever its time left (user 2026-12-05, after a
            # page with one auction inside the entry window set 11,750 for an hour
            # while auctions at ~3,100 sat a few minutes further down the page).
            floor=self._page_floor(discovery['result']['auctions'],cheapest)
            if floor is not None:self.band_floor[tuple(band)]=(floor,self.clock())
            # Complete physical inventory plus all known participations. A failed
            # watch/inventory read is unknown authority, never an empty pipeline.
            # Lost targets are cleared only by MAINTENANCE at capacity; a full
            # list is an ordinary CAPACITY_FULL outcome here, never a write.
            watched=self._read('watched')
            from .watch_capacity import slots
            watch_slots=slots(watched)
            j.update_batch(bid,watch_read_id=watched['command_id'],watch_slots=watch_slots)
            if self.config.coin_reservation:self._orphans(bid,watched)
            inventory=self._read('transfer_list')
            ic=self.native.commands[inventory['command_id']]
            parse_response(inventory,ic,now=self.now(),source=self.native.source)
            if not inventory['coverage']['complete']:
                j.update_batch(bid,state='INVENTORY_UNKNOWN',reason='COMPLETE_INVENTORY_REQUIRED');return
            self.work.inventory=inventory
            physical={r['item']['item_id'] for r in inventory['result']['auctions']}
            pending={r['item']['item_id'] for r in watched['result']['auctions'] if
                r['trade_state']=='active' and r['bid_state'] in {'highest','outbid'} or
                r['trade_state']=='closed' and r['bid_state']=='highest'}
            pending.update(m['target']['item_id'] for m in j.members())
            known=len(physical|pending)
            inv_at=inventory['freshness']['network_at']
            j.update_batch(bid,inventory_at=inv_at,inventory_read_id=inventory['command_id'],
                physical_count=len(physical),known_pipeline=known,known_pending_items=sorted(pending-physical))
            if len(physical)>=CARD_LIMIT or known>=CARD_LIMIT or watch_slots==0:
                j.update_batch(bid,state='CAPACITY_FULL');return
            self.store.admit_batch(bid,balance_read_id=balance_id,inventory_command=ic,
                                   inventory_response=inventory,threshold=self.config.entry_threshold)
            with self.store.lock,self.store.db:self.store.db.execute('UPDATE c4_inventory SET valid=1 WHERE singleton=1')
            selected=[];no_coins=[]
            if self.config.step_up:
                # Ledger cycle 1: which auctions a round bids on must not depend on their
                # time left, or a denial wave would look like an effect of it.
                eligible.sort(key=lambda c:zlib.crc32((bid+c['target']['trade_id']).encode()))
            for candidate in eligible:
                age=(self.now()-stamp(at)).total_seconds()
                remaining=candidate['row']['expires']-age
                if remaining<=self.config.min_seconds_left:
                    expiry_misses+=1;continue
                if candidate['target']['item_id'] in physical|pending:continue
                if self.refused.get(candidate['target']['trade_id'],0.)>self.clock():continue
                if spendable is not None:
                    if candidate['cap']>spendable:
                        no_coins.append(candidate)
                        coin_skips+=1;min_skipped=candidate['cap'] if min_skipped is None else min(min_skipped,candidate['cap']);continue
                    spendable-=candidate['cap']
                c=deepcopy(candidate);c.update(selection_age=age,selection_remaining=remaining)
                selected.append(c)
                # In a block one real candidate is enough to see whether EA accepts again.
                probe=1 if self.config.modes and self.denial_wave else 99
                if quick:probe=min(probe,QUICK_BIDS)
                if len(selected)>=min(STEP_UP_SELECT if self.config.step_up else 10,CARD_LIMIT-known,watch_slots,probe):break
            n_selected=len(selected)
            if self.holdout:
                # The rest of this round's random order, and what coins did not allow.
                taken={c['target']['trade_id'] for c in selected}
                short={c['target']['trade_id'] for c in no_coins}
                rest=[c for c in eligible if c['target']['trade_id'] not in taken and c['target']['item_id'] not in physical|pending
                      and c['row']['expires']-(self.now()-stamp(at)).total_seconds()>self.config.min_seconds_left]
                self.holdout.add(bid,'holdout',[c for c in rest if c['target']['trade_id'] not in short])
                self.holdout.add(bid,'coins',[c for c in rest if c['target']['trade_id'] in short])
            if selected:
                refreshed=self._refresh_selection(bid,selected)
                if refreshed is None:
                    j.update_batch(bid,state='READ_FAILED',reason='PRE_BURST_STATUS_REQUIRED');return
                selected=refreshed
            j.select(bid,selected)
            j.update_batch(bid,selection_at=self.now().isoformat(),selected_count=len(selected))
            burst=self.clock();submitted=[]
            for c in selected:
                age=(self.now()-stamp(c['observed_at'])).total_seconds()
                inv_age=(self.now()-stamp(inv_at)).total_seconds()
                reason=None
                if self.now()>=stamp(c['deadline']):reason='EXPIRED';expiry_misses+=1
                elif not j.inventory_valid() or not fresh(inv_age,self.config.inventory_max_age):reason='INVENTORY_INVALID'
                if not reason and quick and self.clock()-start>QUICK_LATE:reason='QUICK_LATE'
                if reason:
                    j.metric(bid,'INITIAL_SKIPPED',target=c['target'],reason=reason,observation_age=age,inventory_age=inv_age);continue
                result=self._bid(bid,c,c['read_id'],c['row'],'initial')
                if result:
                    submitted.append(result);attempted+=1
                    state=self.store.db.execute('SELECT state FROM c4_attempts WHERE id=?',(result[1],)).fetchone()
                    denied+=bool(state) and state[0]=='DENIED'
                    if self.holdout and state and state[0]=='DENIED':self.holdout.add(bid,'denied',[c])
                    accepted+=bool(state) and state[0]=='ACKNOWLEDGED'
                    if attempted==2 and denied==2 and self.config.denial_pause>0:
                        # A 461 burst denies whole batches and clears within minutes:
                        # keep the remaining candidates for a later batch.
                        self.denial_hold_until=self.clock()+self.config.denial_pause
                        j.metric(bid,'DENIAL_BURST',pause=self.config.denial_pause,skipped=len(selected)-2)
                        break
            handoff=self.clock()
            self._denial_wave(bid,denied,accepted)
            if submitted:
                status=self._status([c['target'] for c,_,_ in submitted],bid)
                if status:
                    self._apply(status,{c['target']['trade_id']:c for c,_,_ in submitted},bid,initial=True,
                                after={c['target']['trade_id']:at for c,_,at in submitted})
                for c,cid,_ in submitted:
                    established=self.store.db.execute('SELECT 1 FROM c4_members WHERE trade_id=?',(c['target']['trade_id'],)).fetchone()
                    if not established:j.abandon(cid)
            j.update_batch(bid,state='MANAGING' if j.members() else 'SETTLED')
            j.checkpoint(phase='MANAGING' if j.members() else 'MAINTENANCE',batch_id=bid)
        except Exception as error:
            # Only finite enumerated categories enter the audit. Commands already
            # intended remain consumed even if the surrounding batch fails.
            j.update_batch(bid,state='OPERATION_FAILED',reason='ACQUISITION_OPERATION_FAILED',error=error_code(error))
            for cid,body in self.store.db.execute("SELECT id,body FROM c4_attempts WHERE batch_id=? AND state='ACKNOWLEDGED'",(bid,)).fetchall():
                trade=json.loads(body)['candidate']['target']['trade_id']
                if not self.store.db.execute('SELECT 1 FROM c4_members WHERE trade_id=?',(trade,)).fetchone():j.abandon(cid)
        finally:
            if j.state()['lifecycle']=='RUNNING' and j.state()['phase']=='ACQUIRING':
                j.checkpoint(phase='MANAGING' if j.members() else 'MAINTENANCE',batch_id=bid)
            report=getattr(self.store,'semantic_report',None)
            if report:
                with self.store.lock:
                    confirmed=self.store.db.execute('SELECT count(*) FROM c4_members WHERE batch_id=?',(bid,)).fetchone()[0]
                    uncertain=self.store.db.execute("SELECT count(*) FROM c4_attempts WHERE batch_id=? AND state IN ('UNKNOWN','ACKNOWLEDGED','INTENT')",(bid,)).fetchone()[0]
                    batch_state=self.store.db.execute('SELECT state FROM c4_policy_batches WHERE id=?',(bid,)).fetchone()[0]
                report(batch_id=bid,state=batch_state,confirmed=confirmed,uncertain=uncertain)
            end=self.clock()
            price={k:v-price_before.get(k,0) for k,v in self.market.stats.items()}
            if quick and not attempted:self.quick_hold=self.clock()+QUICK_IDLE
            if self.config.lean and not n_eligible:self.round_hold=self.clock()+LEAN_EMPTY_WAIT
            if self.config.band_fallback and band and n_selected is not None:
                # Something to bid on: back to the first band; nothing: the next band.
                bands=[tuple(b) for b in self.config.bands]
                self.fallback_level=0 if n_selected else (bands.index(tuple(band))+1)%len(bands)
            j.metric(bid,'ACQUISITION',elapsed=end-start,price_calls=price['helper_calls']+price['caps_calls'],
                     tick_hits=price['tick_hits'],caps_hits=price['caps_hits'],burst_elapsed=(handoff or end)-burst if burst is not None else 0,
                     handoff_elapsed=end-handoff if handoff is not None else 0,expiry_misses=expiry_misses,
                     long_skips=long_skips,retries=len(retries),denied=denied,attempted=attempted,coin_skips=coin_skips,
                     band=list(band) if band else None,found=found,eligible=n_eligible,selected=n_selected,
                     page=page,pages_skipped=pages_skipped,
                     spendable_start=spendable_start,spendable_end=spendable,min_skipped_cap=min_skipped,cheapest_cap=cheapest,band_floor=floor,
                     searches_last_hour=self.searches_last_hour(),interleaved=interleaved,quick=quick,
                     state=self.store.db.execute('SELECT state FROM c4_policy_batches WHERE id=?',(bid,)).fetchone()[0])
            if interleaved:self._overrun_check(bid,'ACQUIRING',end-start)

    # Tick values warmed at startup: every 50 coins over the traded range. Each is
    # a question to the page, never a derived tick.
    WARM_VALUES=tuple(range(150,31001,50))
    WARM_CALLS_PER_ROUND=15

    def _walk_low(self, bid, version, quote):
        """The true cheapest listing of a card, when its quote's second page came back full.

        A quote's two pages show 21 listings each, unsorted: the second is capped at the first
        one's low and holds the cheapest only when it is not full. Otherwise up to WALK_STEPS
        further searches just below the cheapest seen find out whether there is one."""
        known=self.walked.get(version)
        if known and self.clock()-known[1]<WALK_FRESH:return
        if not quote.completed:return
        samples=quote.evidence['samples'];low=quote.resale_price;searches=0
        try:
            while searches<WALK_STEPS and len(samples)>1 and (samples[1].get('returned_count') or 0)>=21 and low>150:
                v=self.native.search(self.ids(),Search.pricing(version,max_buy=below(low)))
                searches+=1
                prices=[r['buy_now_price'] for r in v['result']['auctions'] or [] if r['trade_state']=='active' and r['buy_now_price']
                        and r['item']['definition_id']==version and (r['starting_bid'],r['buy_now_price'])!=(600,10000)]
                if not prices:break
                low=min(prices)
        except ValueError as error:
            if type(error).__name__=='SupervisionLost':raise
            if str(error)=='service_failed':
                self.search_hold_until=self.clock()+self.config.throttle_pause
                self.journal.metric(bid,'SEARCH_THROTTLED',pause=self.config.throttle_pause,source='walk')
            return
        self.walked[version]=(low,self.clock(),quote.resale_price,searches)
        self.journal.metric(bid,'WALK_LOW',definition_id=version,quoted=quote.resale_price,walked=low,searches=searches,
                            second_page=samples[1].get('returned_count') if len(samples)>1 else None)

    def _prepare_rules(self, bid):
        """Stored price rules: one startup check of stored ticks against the page,
        then the warm-up spread over rounds (a bounded number of calls each, so
        local calls never crowd out EA reads)."""
        if self.market is self.prices or self.rules_prepared=='done':return
        startup=self.rules_prepared is None
        try:
            result=self.market.prepare(self.WARM_VALUES,max_calls=self.WARM_CALLS_PER_ROUND,check=startup)
        except Exception as error:
            self.journal.metric(bid,'PRICE_RULES',error=error_code(error),startup=startup);return
        self.journal.metric(bid,'PRICE_RULES',**result,startup=startup)
        self.rules_prepared='done' if result['remaining']==0 else 'warming'

    def _recheck_rules(self, bid, candidate, row, amount, minimum):
        """A rejected bid may come from a stale stored tick: ask the page again for
        the ticks this bid relied on; a disagreement drops the stored ladder."""
        probes=[('below',amount),('above',amount),('below',minimum),('above',minimum)]
        if row['current_bid']:probes.append(('above',row['current_bid']))
        try:disagreements=self.market.recheck(probes)
        except Exception as error:
            self.journal.metric(bid,'PRICE_RULES_RECHECK',target=candidate['target'],error=error_code(error));return
        self.journal.metric(bid,'PRICE_RULES_RECHECK',target=candidate['target'],disagreements=disagreements)
        if disagreements:self.rules_prepared=None

    def _page_floor(self, rows, cheapest=None):
        """Cheapest bid limit among all listings of a discovery page, from what the
        bot already holds (cached quote, stored card limits): never a search. Rows
        that cannot be bid on at their limit do not count. cheapest: the cheapest
        limit of the round's auctions inside the entry window, if any."""
        caps=[cheapest] if cheapest is not None else []
        if not self.config.stored_price_rules:return min(caps,default=None)
        by_version={}
        for row in rows:
            try:
                if row['trade_state']!='active' or row['bid_state'] not in {'none','outbid'} or row['item']['untradeable'] is not False:continue
                version=row['item']['definition_id']
                if version not in by_version:
                    by_version[version]=self.market.load(key=CardKey(version)) if self._ready(version) else None
                rules=by_version[version]
                if rules is None:continue
                # The cached quote only (the low a bid would use), never a search.
                a=self.adapter.native
                cached=self.pricing.cache.get(a.context,version,now=a.now(),source=a.source)
                comps=[c['row']['buy_now_price'] for c in (cached or {}).get('comparables') or []
                       if c['row']['trade_id']!=row['trade_id'] and c['row']['item']['item_id']!=row['item']['item_id']]
                if not comps:continue
                resale=min(comps);cap=affordable_cap(rules,resale,self.config.margin)
                if cap is None:continue
                if self.config.step_up:
                    arm=step_up_arm(row['trade_id'],self.config.step_up)
                    cap=min(cap,rules.floor(int(arm*resale)//50*50) or 0)
                minimum=self._minimum(row,rules)
                if minimum is None or minimum>cap or row['buy_now_price'] and minimum>=row['buy_now_price']:continue
                caps.append(cap)
            except Exception:continue
        return min(caps,default=None)

    def _minimum(self, row, rules):
        return rules.minimum_bid(definition_id=row['item']['definition_id'],platform=self.adapter.context['platform'],
                                 starting_bid=row['starting_bid'],current_bid=row['current_bid'])

    def _refuse(self, candidate):
        now=self.clock()
        self.refused={t:u for t,u in self.refused.items() if u>now}
        self.refused[candidate['target']['trade_id']]=now+REFUSED_SECONDS

    def _refresh_selection(self, bid, candidates):
        """One exact batch read after pricing, before immutable selection/intents.

        The quote and full version provenance remain unchanged. Only current
        auction state, expiry and its minimum legal bid come from this new read.
        Missing or no-longer-profitable rows confer no write authority.
        """
        status=self._status([c['target'] for c in candidates],bid)
        if status is None:return None
        refreshed=[]
        for old in candidates:
            try:row,_=self.store.linked_row(status['command_id'],old['target'])
            except ValueError:
                self.journal.metric(bid,'INITIAL_SKIPPED',target=old['target'],reason='PRE_BURST_TARGET_MISSING');continue
            age=(self.now()-stamp(status['network_at'])).total_seconds()
            remaining=row['expires']-age
            rules=self.market.loaded[self.market.latest[CardKey(old['target']['definition_id'])]]
            minimum=self._minimum(row,rules)
            if row['trade_state']!='active' or row['bid_state'] not in {'none','outbid'} or row['item']['untradeable'] is not False or remaining<=self.config.min_seconds_left or minimum is None or minimum>old['cap'] or row['buy_now_price'] and minimum>=row['buy_now_price']:
                self._refuse(old)
                self.journal.metric(bid,'INITIAL_SKIPPED',target=old['target'],reason='PRE_BURST_NOT_ELIGIBLE');continue
            if 'arm' in old and minimum>self.config.entry_share*old['resale_price']:
                self._refuse(old)
                self.journal.metric(bid,'INITIAL_SKIPPED',target=old['target'],reason='STEP_UP_ENTRY');continue
            candidate=deepcopy(old)
            candidate.update(row=row,read_id=status['command_id'],observed_at=status['network_at'],minimum=minimum,
                deadline=(stamp(status['network_at'])+timedelta(seconds=row['expires'])).isoformat(),
                selection_age=age,selection_remaining=remaining,discovery_read_id=old['read_id'],
                discovery_observed_at=old['observed_at'],discovery_selection_age=old['selection_age'])
            refreshed.append(candidate)
        self.journal.metric(bid,'PRE_BURST_STATUS',read_id=status['command_id'],requested=len(candidates),eligible=len(refreshed))
        return refreshed

    def _bid(self, bid, candidate, read_id, row, kind):
        self.store.require_supervision()
        j=self.journal;self.credit_held_now=None
        if self.clock()<self.bid_hold_until:
            j.metric(bid,'BID_HELD',target=candidate['target'],reason='BID_THROTTLED',bid_kind=kind);return None
        if self._budget_wait()>0:
            j.metric(bid,'BID_HELD',target=candidate['target'],reason='BID_BUDGET',bid_kind=kind);return None
        try:
            rules=self.market.latest.get(CardKey(candidate['target']['definition_id']))
            rules=self.market.loaded[rules] if rules else self.market.load(key=CardKey(candidate['target']['definition_id']))
            amount=self._minimum(row,rules)
            if amount is None or amount>candidate['cap'] or row['buy_now_price'] and amount>=row['buy_now_price']:
                if kind=='rebid' and amount is not None:self._mark_priced_out(bid,candidate,row,amount)
                return None
            minimum=amount
            if self.config.bid_at_cap:amount=self._cap_bid(minimum,candidate['cap'],row,rules)
            elif self.config.bid_styles:amount=self._styled_bid(minimum,candidate,row,rules)
            retry_of=candidate.get('retry_of') if kind=='initial' else None
            if j.attempted(candidate['target'],kind,amount=amount,read_id=read_id,retry_of=retry_of):return None
            if self.credit_gate:
                credits=self._credits()
                if credits is not None and amount>credits:
                    self._hold(bid,candidate['target'],'NOT_ENOUGH_CREDIT',amount=amount,credits=credits)
                    self.credit_held_now=candidate['target']['trade_id']
                    return None
            deadline=(stamp(self._observation_at(read_id))+timedelta(seconds=row['expires'])).isoformat()
            if stamp(deadline)<=self.now():
                j.metric(bid,'EXPIRY_MISS',target=candidate['target']);return None
            decision=self.ids();cid=self.ids()
            self.store.decide(decision,batch_id=bid,status_read_id=read_id,identity=candidate['target'],
                amount=amount,minimum=minimum,cap=candidate['cap'],deadline=deadline,kind=kind,retry_of=retry_of)
            params=dict(target=candidate['target'],amount=amount,minimum=minimum,cap=candidate['cap'],
                deadline=deadline,status_read_id=read_id,batch_id=bid,decision_id=decision)
            j.intend(cid,bid,candidate,kind,params)
        except Exception as error:
            j.metric(bid,'DECISION_SKIPPED',target=candidate['target'],reason='LOCAL_AUTHORITY_INVALID',bid_kind=kind,
                     error=error_code(error));return None
        returned=None
        try:result=self.adapter.deliver(cid,params)
        except Exception:result=dict(command_id=cid,outcome='UNKNOWN',reason='DELIVERY_UNCONFIRMED',receipt=None,independently_confirmed=False)
        finally:returned=self.now().isoformat()
        j.outcome(cid,result)
        self._count_bid()
        if result['outcome']=='REJECTED' and result.get('reason')=='not_enough_credit':
            self.credit_gate=True;self.credit_view=None
        elif result['outcome']=='REJECTED' and self.market is not self.prices:
            self._recheck_rules(bid,candidate,row,amount,minimum)
        receipt=result.get('receipt') or {}
        if result['outcome']=='ACKNOWLEDGED':self.bid_pause=BID_THROTTLE_PAUSE[0]
        elif result['outcome']=='UNKNOWN' and search_refused((receipt.get('native_error_code'),)):
            self.bid_hold_until=self.clock()+self.bid_pause
            j.metric(bid,'BID_THROTTLED',status=receipt['native_error_code'],pause=self.bid_pause)
            self.bid_pause=min(2*self.bid_pause,BID_THROTTLE_PAUSE[1])
        j.metric(bid,'BID',command_id=cid,target=candidate['target'],amount=amount,cap=candidate['cap'],
                 observation_age=(stamp(returned)-stamp(self._observation_at(read_id))).total_seconds(),
                 returned_at=returned,outcome=result['outcome'],bid_kind=kind,reason=result.get('reason'),
                 native_error=receipt.get('native_error_name') or receipt.get('native_error_code'),
                 receipt_reason=receipt.get('reason'),style=bid_style(candidate['target']['trade_id'],self.config.bid_styles),retry_of=candidate.get('retry_of') if kind=='initial' else None)
        self.hold_reasons.pop(candidate['target']['trade_id'],None)
        return candidate,cid,returned

    def _observation_at(self, cid):
        if cid in self.adapter.responses:return self.adapter.responses[cid]['network_at']
        return self.native.responses[cid]['freshness']['network_at']

    def _status(self, targets, bid):
        cid=self.ids();failure=None
        try:
            status=self.adapter.status_batch(cid,targets)
            if status['success']:return status
        except Exception as error:
            failure=type(error).__name__ if type(error).__name__ in {'ValueError','TypeError','KeyError','RuntimeError','TimeoutError','OSError'} else 'LOCAL_EXCEPTION'
        # A pre-transport failure has no native result to correlate. Retain its
        # planned logical invocation and safe type, never the exception value.
        self.journal.metric(bid,'STATUS_UNKNOWN',targets=targets,read_id=cid,exception_type=failure)
        return None

    def _apply(self, status, candidates, bid, *, initial=False, after=None):
        j=self.journal
        for trade,c in candidates.items():
            if after and stamp(status['network_at'])<=stamp(after[trade]):
                j.metric(bid,'UNCORRELATED_READBACK',target=c['target']);continue
            try:row,_=self.store.linked_row(status['command_id'],c['target'])
            except ValueError:
                j.metric(bid,'MISSING_OR_INVALID_ROW',target=c['target']);continue
            if row['trade_state']=='active' and row['bid_state'] in {'highest','outbid'}:
                j.member(c.get('batch_id',bid),c,proof=dict(read_id=status['command_id'],row=row,at=status['network_at']))
            elif row['trade_state']=='closed' and row['bid_state']=='outbid' and row['native_is_won'] is not True:
                if initial:j.member(c.get('batch_id',bid),c,proof=dict(read_id=status['command_id'],row=row))
                j.settle(trade,'LOST',dict(read_id=status['command_id'],row=row))
                self._closed(bid,c,row,'LOST')
            elif row['trade_state']=='closed' and row['bid_state']=='highest' and row['native_is_won'] is not False:
                before=self.store.db.execute('SELECT state FROM c4_members WHERE trade_id=?',(trade,)).fetchone()
                j.member(c.get('batch_id',bid),c,state='PENDING_WIN',proof=dict(read_id=status['command_id'],row=row,at=status['network_at']))
                if not before or before[0]!='PENDING_WIN':self._closed(bid,c,row,'WON')
        # Missing rows and elapsed countdowns deliberately preserve membership.

    def _wins(self):
        j=self.journal
        for m in j.members():
            if m['state']!='PENDING_WIN':continue
            try:
                prior=self.store.db.execute("SELECT 1 FROM c4_work WHERE json_extract(body,'$.params.item_id')=?",(m['target']['item_id'],)).fetchone()
                if prior and not self.win_handler:
                    proof=dict(terminal=m['proof'],paid=m['proof']['row']['current_bid'],recovery=True)
                    if self.work.win(m,proof):
                        j.settle(m['target']['trade_id'],'WON_ACCOUNTED',proof);j.invalidate_inventory()
                    continue
                self._renew_win_selector(m)
                owned=self._read('owned_item',**m['target'])
                rows=owned['result']['items'];row=m['proof']['row'];paid=row['current_bid']
                attempts=self.store.db.execute('SELECT a.body FROM c4_attempts a JOIN c4_tombstones t ON t.command_id=a.id WHERE a.batch_id=?',(m['batch_id'],))
                amounts=[v['params']['amount'] for v in map(lambda r:json.loads(r[0]),attempts)
                         if v['candidate']['target']==m['target']]
                if len(rows)!=1 or rows[0]['item_id']!=m['target']['item_id'] or rows[0]['definition_id']!=m['target']['definition_id'] or rows[0]['untradeable'] is not False or rows[0]['last_sale_price']!=paid or paid<=0 or paid not in amounts:
                    continue
                if row['expires']>0 or row['native_is_won'] is not True:continue
                proof=dict(terminal=m['proof'],owned=owned,paid=paid)
                j.metric(m['batch_id'],'WIN_VERIFIED',target=m['target'],paid=paid,cap=m.get('cap'),owned_read_id=owned['command_id'])
                # Required move/list work is accounted for only by the verified
                # resale integration. Missing integration keeps the win pending.
                if (self.win_handler(deepcopy(m),proof) if self.win_handler else self.work.win(m,proof)):
                    j.settle(m['target']['trade_id'],'WON_ACCOUNTED',proof)
                    j.invalidate_inventory()
            except Exception as e:
                j.metric(m['batch_id'],'WIN_PENDING',target=m['target'],error=error_code(e))

    def _renew_win_selector(self, m):
        """The page reads a won card that is still on the watch list only within 30 s of
        the card's latest status or watched observation. A retry after a slow or failed
        attempt would be refused locally (known_identity_unavailable), and three such
        refusals in a row stop the runtime (live 2026-12-05 21:48 Romania: two wins, a
        ~47 s stall in the move step, then three refused owned reads). One watched read
        renews every won card's observation; at most one every 20 s."""
        at=m['proof'].get('at')
        try:age=(self.store.now()-stamp(at)).total_seconds() if at else math.inf
        except (TypeError,ValueError):age=math.inf
        if age<=20:return
        if self.win_watch_at is not None and 0<=self.clock()-self.win_watch_at<=20:return
        self.win_watch_at=self.clock()
        self._read('watched')

    def _retry_of(self, target):
        """None: never tried. A command id: every earlier initial bid on this auction
        was 461-denied (no effect) and a retry is still allowed. False: not eligible."""
        history=self.journal.initial_history(target)
        if not history:return None
        if any(state!='DENIED' for _,state in history) or len(history)>self.config.denial_retries:return False
        return history[-1][0]

    def _credits(self):
        """Spendable coins from a balance read at most 30 s old, or None."""
        if self.credit_view is None or self.clock()-self.credit_view[1]>30:
            try:balance=self.adapter.read(self.ids(),'balance')
            except Exception:return None
            if not balance['success']:return None
            self.credit_view=(balance['credits'],self.clock())
            self._balance_metric(self.journal.state()['batch_id'],balance['credits'],'CREDIT_CHECK')
        return self.credit_view[0]

    def _denial_wave(self, bid, denied, accepted):
        """Wait out a 461 wave in-process. A round whose opening bids were all
        denied extends the acquisition pause (doubling, capped); the first
        accepted opening bid ends the wave. Rebids and management continue."""
        if self.config.modes:self._block(bid,denied,accepted);return
        if accepted:
            if self.denial_wave:
                w=self.denial_wave
                self.journal.metric(bid,'DENIAL_WAVE',state='ENDED',rounds=w['rounds'],denials=w['denials'],
                                    started_at=w['started_at'],seconds=self.clock()-w['started'])
            self.denial_wave=None;return
        if not denied:return
        w=self.denial_wave or dict(rounds=0,denials=0,started=self.clock(),started_at=self.now().isoformat())
        w['rounds']+=1;w['denials']+=denied;self.denial_wave=w
        pause=min(self.config.denial_pause*2**(w['rounds']-1),self.config.denial_pause_max) if self.config.denial_pause>0 else 0
        if pause:self.denial_hold_until=max(self.denial_hold_until,self.clock()+pause)
        self.journal.metric(bid,'DENIAL_WAVE',state='ONGOING',rounds=w['rounds'],denials=w['denials'],pause=pause,
                            started_at=w['started_at'],seconds=self.clock()-w['started'])

    def _block(self, bid, denied, accepted):
        """Mode switch (config.modes): two opening bids denied in a row start a block and
        monitoring mode; the first accepted opening bid ends it. In a block one real bid is
        tried every probe interval, which is drawn per block so the intervals can be compared."""
        if accepted:
            self.denied_run=0
            if self.denial_wave:
                w=self.denial_wave
                self.journal.metric(bid,'DENIAL_WAVE',state='ENDED',rounds=w['rounds'],denials=w['denials'],
                                    interval=w['interval'],started_at=w['started_at'],seconds=self.clock()-w['started'])
            self.denial_wave=None;self.denial_hold_until=0.
            if self.monitor:self.monitor.set_mode('trading','OPENING_ACCEPTED')
            return
        if not denied:return
        self.denied_run+=denied
        if self.denied_run<2 and not self.denial_wave:return
        from .monitor import probe_seconds
        w=self.denial_wave or dict(rounds=0,denials=0,started=self.clock(),started_at=self.now().isoformat(),
            interval=probe_seconds(self.monitor.recipe['probe_fast_share'] if self.monitor else 0.5))
        w['rounds']+=1;w['denials']+=denied;self.denial_wave=w
        self.denial_hold_until=self.clock()+w['interval']
        self.journal.metric(bid,'DENIAL_WAVE',state='ONGOING',rounds=w['rounds'],denials=w['denials'],pause=w['interval'],
                            interval=w['interval'],started_at=w['started_at'],seconds=self.clock()-w['started'])
        if self.monitor:self.monitor.set_mode('monitoring','OPENING_DENIED')

    def _balance_metric(self, bid, credits, source):
        values=dict(credits=credits,source=source)
        if self.config.coin_reservation:
            reserved=self._reserved();values.update(reserved=reserved,spendable=credits-reserved)
        self.journal.metric(bid,'BALANCE_READ',**values)

    def _hold(self, bid, target, reason, **values):
        """Per-auction hold, logged only when its reason (or held amount) changes."""
        key=(reason,values.get('amount'))
        if self.hold_reasons.get(target['trade_id'])==key:return
        self.hold_reasons[target['trade_id']]=key
        self.journal.metric(bid,'HOLD',target=target,reason=reason,**values)

    def _closed(self, bid, member, row, outcome):
        """One record per auction outcome: final price against our cap and bids."""
        trade=member['target']['trade_id']
        bids=[(json.loads(b)['params']['amount'],s) for b,s in self.store.db.execute(
            "SELECT body,state FROM c4_attempts WHERE json_extract(body,'$.params.target.trade_id')=?",(trade,))]
        accepted=[a for a,s in bids if s=='ACKNOWLEDGED']
        self.journal.metric(bid,'AUCTION_CLOSED',target=member['target'],outcome=outcome,cap=member.get('cap'),
            arm=member.get('arm'),style=bid_style(trade,self.config.bid_styles),resale_price=member.get('resale_price'),
            final_price=row.get('current_bid'),above_cap=(row.get('current_bid') or 0)>(member.get('cap') or 0),
            our_last_bid=max(accepted) if accepted else None,bids=len(bids),
            unconfirmed=sum(1 for _,s in bids if s=='UNKNOWN'),
            credit_held=self.hold_reasons.get(trade,(None,))[0]=='NOT_ENOUGH_CREDIT')
        self.hold_reasons.pop(trade,None)
        if self.market_data is not None and row.get('current_bid'):
            try:self.market_data.record(member['target']['definition_id'],self.now().timestamp(),'final',[row['current_bid']])
            except Exception:pass

    # -- market data ------------------------------------------------------
    def _low_above_history(self, definition_id, low):
        """The median of this card's recorded search lows when ``low`` is at least
        LOW_HISTORY_RATIO times it (do not bid), else None."""
        if self.market_data is None or not low:return None
        now=self.now().timestamp()
        try:lows=self.market_data.lows(definition_id,now-LOW_HISTORY_SPAN,now-LOW_HISTORY_GAP)
        except Exception:return None
        if len(lows)<LOW_HISTORY_MIN:return None
        median=statistics.median(lows)
        return median if low>=LOW_HISTORY_RATIO*median else None

    def _pricing_fetch(self, cid, query):
        v=self.native.search(cid,query)
        if self.market_data is not None:self._record_search(query.definition_id,v,'quote')
        return v

    def _record_search(self, definition_id, v, source):
        try:
            rows=(v.get('result') or {}).get('auctions') or []
            prices=[r['buy_now_price'] for r in rows if r.get('item',{}).get('definition_id')==definition_id and
                    r.get('trade_state')=='active' and r.get('buy_now_price')]
            at=(v.get('freshness') or {}).get('network_at')
            when=stamp(at).timestamp() if at else self.now().timestamp()
            self.market_data.record(definition_id,when,source,prices)
            # Every listing of the page too (user 2026-12-05), with the page's max-buy cap.
            net=(v.get('result') or {}).get('network') or []
            max_buy=((net[0].get('query') or {}).get('maxb') if net and type(net[0]) is dict else None)
            if type(max_buy) is str and max_buy.isdigit():max_buy=int(max_buy)
            self.market_data.record_listings(definition_id,when,source,rows,max_buy=max_buy)
        except Exception:pass

    def _market_targets(self):
        """Due price searches: cards we hold first, then recently priced cards."""
        now=self.now().timestamp();due=[];held=set()
        row=self.store.db.execute("SELECT result FROM c4_commands WHERE state='DONE' AND "
            "json_extract(body,'$.operation')='transfer_list' ORDER BY rowid DESC LIMIT 1").fetchone()
        if row and row[0]:
            held={r['item']['definition_id'] for r in (json.loads(row[0]).get('result') or {}).get('auctions') or []}
        for d in sorted(held):
            last=self.market_data.last_at(d,('held',))
            if last is None or now-last>=self.config.market_held_interval:due.append((d,'held'))
        if self.config.market_index_size:
            c=self.adapter.context
            recent=[d for (d,) in self.pricing.cache.db.execute(
                'SELECT definition_id FROM completed_quotes_v1 WHERE account=? AND game=? AND platform=? '
                'ORDER BY observed_at DESC LIMIT ?',(c['account'],c['game'],c['platform'],self.config.market_index_size))]
            for d in recent:
                if d in held:continue
                last=self.market_data.last_at(d,('quote','held','index'))
                if last is None or now-last>=self.config.market_index_interval:due.append((d,'index'))
        return due

    def _collect_market(self, bid, until):
        """Idle-time market searches until ``until`` (monotonic), within the
        hourly market budget. Never runs inside an acquisition round."""
        if self.market_data is None or not self.config.market_budget:return
        now=self.clock();self.market_searches=[t for t in self.market_searches if now-t<3600]
        if len(self.market_searches)>=self.config.market_budget:return
        try:due=self._market_targets()
        except Exception as error:
            self.journal.metric(bid,'MARKET_DATA',error=error_code(error));return
        searched=dict(held=0,index=0);error=None
        for d,source in due:
            if self.clock()>=until or len(self.market_searches)>=self.config.market_budget:break
            self.store.require_supervision()
            self.market_searches.append(self.clock())
            try:v=self.native.search(self.ids(),Search.pricing(d))
            except ValueError as e:
                if str(e)=='service_failed':
                    # EA refused the search (429): same pause as acquisition.
                    self.search_hold_until=self.clock()+self.config.throttle_pause
                    self.journal.metric(bid,'SEARCH_THROTTLED',pause=self.config.throttle_pause,source='market')
                error=error_code(e);break
            except Exception as e:
                error=error_code(e);break
            self._record_search(d,v,source);searched[source]+=1
        if searched['held'] or searched['index'] or error:
            self.journal.metric(bid,'MARKET_DATA',held=searched['held'],index=searched['index'],
                held_due=sum(1 for _,s in due if s=='held'),index_due=sum(1 for _,s in due if s=='index'),
                last_hour=len(self.market_searches),error=error)

    def _overrun_check(self, bid, step, elapsed):
        """Interleave safety: a step taken in a quiet window must finish before the
        soonest live auction ends; otherwise that auction went unwatched."""
        soonest=self._soonest_end()
        self.journal.metric(bid,'INTERLEAVE_STEP',step=step,elapsed=elapsed,soonest_end_after=soonest)
        if soonest is not None and soonest<0:
            self.journal.metric(bid,'INTERLEAVE_OVERRUN',step=step,elapsed=elapsed,soonest_end_after=soonest)

    def _reserved(self, *, detail=False):
        """Coins live tracked auctions may still claim: cap minus our standing top bid
        (EA already deducted that from the free balance); an outbid auction may claim
        its whole cap again. Won (PENDING_WIN) auctions are paid; unmapped and
        untracked auctions are never rebid, so they claim nothing further."""
        total=0;claims=[]
        for m in self.journal.members():
            if m['state']!='ACTIVE' or m['target']['trade_id'] in self.unmapped:continue
            if self._is_priced_out(m):continue
            row=(m.get('proof') or {}).get('row') or {}
            top=(row.get('current_bid') or 0) if row.get('bid_state')=='highest' else 0
            claim=max(0,m['cap']-top);total+=claim
            claims.append([m['target']['trade_id'],m['cap'],top,claim])
        return (total,claims) if detail else total

    def _fitting_band(self, spendable, *, peek=False):
        """First band, in ranked (or rotation) order, whose remembered cheapest cap
        fits the spendable coins; None if none. A band never searched, or whose
        memory is older than band_recheck, may be searched once to refresh it."""
        n=len(self.config.bands)
        if spendable is None or spendable<=0:return None
        explore=not self.config.rank_bands or self.rounds%self.config.explore_every==0
        if self.config.band_fallback:order=[self.config.bands[(self.fallback_level+k)%n] for k in range(n)];explore=False
        elif explore:order=[self.config.bands[(self.band_index+k)%n] for k in range(n)]
        else:order=self._band_order(peek=peek)
        # No auction can be funded below EA's smallest practical bid: never search
        # with less (a never-searched band is otherwise searched once to learn it).
        if spendable<200:return None
        for band in order:
            floor=self.band_floor.get(tuple(band))
            if floor and spendable<floor[0] and self.clock()-floor[1]<self.config.band_recheck:
                if not peek:self.journal.metric(self.journal.state()['batch_id'],'BAND_SKIPPED',band=list(band),
                                                cheapest_cap=floor[0],spendable=spendable)
                continue
            if not peek:
                self.rounds+=1
                if explore:self.band_index=(self.config.bands.index(band)+1)%n
            return band
        return None

    def _restore_band_floors(self):
        """Band cheapest caps from the latest round records (survive restarts)."""
        try:
            rows=self.store.db.execute("""SELECT body FROM c4_metrics WHERE kind='ACQUISITION'
                AND json_extract(body,'$.cheapest_cap') IS NOT NULL ORDER BY seq DESC LIMIT 200""").fetchall()
        except Exception:return
        now=self.now()
        for (body,) in rows:
            b=json.loads(body);band=tuple(b.get('band') or ())
            if band not in {tuple(x) for x in self.config.bands} or band in self.band_floor:continue
            age=max(0.,(now-stamp(b['at'])).total_seconds()) if b.get('at') else self.config.band_recheck
            self.band_floor[band]=(b.get('band_floor') or b['cheapest_cap'],self.clock()-age)

    def _band_scores(self):
        """Per band: expected profit per coin-hour of its settled auctions. Profit
        per win is about the same at any card price, so the score is
        p / (cap * (bid_hours + p * sell_hours)): a lost bid holds its cap only
        while bidding, a win holds it until the card sells."""
        stats={tuple(b):[0,[]] for b in self.config.bands}
        for state,mbody,bbody in self.store.db.execute("""SELECT m.state,m.body,b.body FROM c4_members m
                JOIN c4_policy_batches b ON b.id=m.batch_id WHERE m.state IN ('WON_ACCOUNTED','LOST','PENDING_WIN')"""):
            band=tuple(json.loads(bbody).get('band') or ())
            if band not in stats:continue
            s=stats[band];s[0]+=state!='LOST';s[1].append(json.loads(mbody)['cap'])
        wins=sum(s[0] for s in stats.values());n=sum(len(s[1]) for s in stats.values())
        base=wins/n if n else .05;k=10
        scores={}
        for band,(w,caps) in stats.items():
            if not caps:continue
            caps=sorted(caps);median=caps[len(caps)//2]
            p=(w+k*base)/(len(caps)+k)
            hold=median*(self.config.rank_bid_hours+p*self.config.rank_sell_hours)
            scores[band]=dict(win_rate=p,median_cap=median,settled=len(caps),score=p/hold if hold else 0)
        return scores

    def _band_order(self, *, peek=False):
        scores=self._band_scores()
        ranked=sorted((b for b in self.config.bands if tuple(b) in scores),key=lambda b:-scores[tuple(b)]['score'])
        order=ranked+[b for b in self.config.bands if tuple(b) not in scores]
        if not peek and order!=self.band_order_logged:
            self.band_order_logged=order
            self.journal.metric(self.journal.state()['batch_id'],'BAND_RANK',order=[list(b) for b in order],
                scores={f'{b[0]}:{b[1]}':dict(win_rate=round(scores[tuple(b)]['win_rate'],4),
                        median_cap=scores[tuple(b)]['median_cap'],settled=scores[tuple(b)]['settled'],
                        profit_per_10k_coin_hours=round(scores[tuple(b)]['score']*(0.95*self.config.list_markup+self.config.margin)*10000,1))
                        for b in order if tuple(b) in scores})
        return order

    def _orphans(self, bid, watched):
        """Watch-list participations the controller does not track (diagnostic)."""
        known={r[0] for r in self.store.db.execute('SELECT trade_id FROM c4_members')}
        orphans=[r['trade_id'] for r in watched['result']['auctions'] if r['trade_state']=='active'
                 and r['bid_state'] in {'highest','outbid'} and r['trade_id'] not in known]
        if orphans:self.journal.metric(bid,'ORPHAN_PARTICIPATION',count=len(orphans),trades=orphans[:10])

    def _cap_bid(self, minimum, cap, row, rules):
        """Greatest native legal tick <= cap and < Buy Now, never below the minimum."""
        top=rules.floor(cap)
        if row.get('buy_now_price'):
            below=rules.floor(row['buy_now_price']-1)
            top=min(top,below) if top and below else None
        return top if top and top>=minimum else minimum

    def _styled_bid(self, minimum, candidate, row, rules):
        """The next bid of this auction's style: a legal tick from the minimum up to our cap."""
        style=bid_style(candidate['target']['trade_id'],self.config.bid_styles);cap=candidate['cap']
        if style=='cap':return self._cap_bid(minimum,cap,row,rules)
        if style!='ladder':return minimum
        for share in LADDER_RUNGS:
            # The first rung at or above what we have to bid now.
            if (rules.floor(int(cap*share)) or 0)>=minimum:return self._cap_bid(minimum,int(cap*share),row,rules)
        return minimum

    def _mark_priced_out(self, bid, member, row, amount):
        trade=member['target']['trade_id']
        if trade in self.priced_out:return
        self.priced_out.add(trade)
        self.journal.metric(bid,'PRICED_OUT',target=member['target'],cap=member['cap'],
                            current_bid=row.get('current_bid'),next_bid=amount)

    def _is_priced_out(self, m):
        """Outbid beyond our cap (also after a restart, from the last status row)."""
        if m['target']['trade_id'] in self.priced_out:return True
        row=(m.get('proof') or {}).get('row') or {}
        return (m['state']=='ACTIVE' and row.get('bid_state')=='outbid' and
                type(row.get('current_bid')) is int and row['current_bid']>=m['cap'])

    def _ready(self, version):
        """A quick round prices nothing new: the card's quote, limits and (if used) walk are at hand."""
        key=CardKey(version);a=self.adapter.native
        if key not in self.market.latest and (self.rules is None or self.rules.caps(key.game,key.platform,version,now=time.time()) is None):return False
        if self.config.walk_low:
            w=self.walked.get(version)
            if not w or self.clock()-w[1]>=WALK_FRESH:return False
        return self.pricing.cache.get(a.context,version,now=a.now(),source=a.source) is not None

    def _overlap_on(self):
        """Overlap alternates by half hour, on or off by a hash of it, so both settings
        are measured under the same conditions (ledger cycle 6)."""
        block=int(self.now().timestamp()//1800);on=zlib.crc32(f'overlap{block}'.encode())%2==0
        if self.overlap_logged!=block:
            self.overlap_logged=block
            self.journal.metric(self.journal.state()['batch_id'],'OVERLAP',block=block,on=on)
        return on

    def _quick_yields(self):
        """Short rounds keep wars going, and maintenance needs a gap: they stop when it is owed."""
        now=self.clock()
        waiting=any(m['state']=='PENDING_WIN' and not self._needs_status(m) for m in self.journal.members())
        self.win_since=(self.win_since or now) if waiting else None
        if now<self.quick_hold or self.win_since is not None and now-self.win_since>=QUICK_YIELD_WIN:return True
        if self.work.relist_retry and self._maintenance_due():return True
        return self.last_maintenance is not None and now-self.last_maintenance>=self.config.maintenance_interval+QUICK_YIELD_LATE

    def _idle_for_monitor(self):
        """No opening bids can be sent now: a denial block, a search pause, coins short or a drain."""
        return bool(self.denial_wave or self.clock()<max(self.search_hold_until,self.bid_hold_until) or self.coins_short or
                    not self.monitor.recipe['trading'])

    def _answer_end(self):
        """Seconds until the soonest auction we must still answer ends: one where we are outbid
        and below our cap. An auction we lead needs no answer until a rival bids, and that puts
        its clock back to ~30 s, so it does not hold a short round up. None if there is none."""
        ends=[]
        for m in self.journal.members():
            if not self._needs_status(m) or self._is_priced_out(m):continue
            proof=m.get('proof') or {};row=proof.get('row') or {}
            if row.get('bid_state')!='outbid' or not proof.get('at') or row.get('expires') is None:continue
            ends.append((stamp(proof['at'])+timedelta(seconds=row['expires'])-self.now()).total_seconds())
        return min(ends) if ends else None

    def _soonest_end(self):
        """Seconds until the soonest live tracked auction we can still act on ends
        (None if none). Auctions priced out of our cap do not count; with
        bid_at_cap no auction is ever rebid (we hold our cap, or are priced
        out), so none counts and acquisition runs continuously."""
        if self.config.bid_at_cap:return None
        ends=[]
        for m in self.journal.members():
            if not self._needs_status(m) or self._is_priced_out(m):continue
            proof=m.get('proof') or {};row=proof.get('row') or {}
            if proof.get('at') and row.get('expires') is not None:
                ends.append((stamp(proof['at'])+timedelta(seconds=row['expires'])-self.now()).total_seconds())
            else:ends.append(0.)
        return min(ends) if ends else None

    def _maintenance_due(self):
        if any(m['state']=='PENDING_WIN' and not self._needs_status(m) for m in self.journal.members()):return True
        # Live 2026-12-13 19:04: EA refused relist all, and with a bid live the single listings
        # waited the whole interval although nothing needed an answer (off the market 15 min).
        interval=min(OWED_RELIST_RETRY,self.config.maintenance_interval) if self.work.relist_retry else self.config.maintenance_interval
        return self.last_maintenance is None or self.clock()-self.last_maintenance>=interval

    def _acquisition_blocked(self):
        """Interleave hand-off check: the acquisition hold that would apply now, or None."""
        now=self.clock()
        if self.config.relist_only:return 'RELIST_ONLY'
        if self.monitor and not self.monitor.recipe['trading']:return 'DRAIN'
        if self._weekly_hold():return 'WEEKLY_'+weekly.phase(self.now())
        if now<self.search_hold_until:return 'SEARCH_THROTTLED'
        if now<self.bid_hold_until:return 'BID_THROTTLED'
        if now<self.denial_hold_until:return 'DENIAL_BURST'
        if self.config.search_budget and self.searches_last_hour()>=self.config.search_budget:return 'SEARCH_BUDGET'
        if self._budget_wait()>0:return 'BID_BUDGET'
        if self.config.low_credit_hold and self.credit_view is not None and self.credit_view[0]<=self.config.entry_threshold:
            credits=self._credits()
            if credits is None or credits<=self.config.entry_threshold:return 'LOW_CREDITS'
        if self.config.coin_reservation and self.coins_short:
            credits=self._credits()
            if credits is None or self._fitting_band(credits-self._reserved(),peek=True) is None:return 'COINS_RESERVED'
            self.coins_short=False
        return None

    def _weekly_hold(self):
        """Weekly book: no new bids from Thursday 00:00 to Saturday 00:00 (Romania): sales
        collect coins for Saturday's buying, and nothing is bought into Friday's crash."""
        return self.config.weekly and weekly.phase(self.now()) in (weekly.SAVING,weekly.FRIDAY_CRASH)

    def _window_closed(self):
        """Interleave: acquisition waits (managing resumes) unless the soonest live
        auction ends more than interleave_window seconds from now."""
        if not self.config.interleave:return False
        soonest=self._soonest_end()
        if self.quick or soonest is None or soonest>self.config.interleave_window:return False
        self.journal.checkpoint(phase='MANAGING');return True

    def _bid_history(self):
        """Wall times of the bid requests of the last 24 h, from the BID records (survive restarts)."""
        if self.bid_times is None:
            now=self.now().timestamp();times=[]
            try:
                rows=self.store.db.execute("SELECT body FROM c4_metrics WHERE kind='BID' ORDER BY seq DESC LIMIT 5000").fetchall()
            except Exception:rows=[]
            for (body,) in rows:
                at=json.loads(body).get('at')
                if at:
                    t=stamp(at).timestamp()
                    if 0<=now-t<86400:times.append(t)
            self.bid_times=sorted(times)
        return self.bid_times

    def _count_bid(self):
        if self.config.bid_budget or self.config.bid_hourly:self._bid_history().append(self.now().timestamp())

    def _budget_wait(self):
        """Seconds until the next bid request fits the bid budget (0: it fits now)."""
        if not (self.config.bid_budget or self.config.bid_hourly):return 0.
        times=self._bid_history();now=self.now().timestamp()
        while times and now-times[0]>=86400:times.pop(0)
        wait=0.
        if self.config.bid_budget and len(times)>=self.config.bid_budget:
            wait=times[len(times)-self.config.bid_budget]+86400-now
        hour=[t for t in times if now-t<3600]
        if self.config.bid_hourly and len(hour)>=self.config.bid_hourly:
            wait=max(wait,hour[len(hour)-self.config.bid_hourly]+3600-now)
        return max(0.,wait)

    def searches_last_hour(self):
        now=self.adapter.executor.clock()
        return sum(1 for m in self.adapter.executor.metrics if m['operation']=='search' and now-m['started']<=3600)

    def _acquisition_hold(self):
        """True while acquisition waits on the search throttle, a 461 burst or
        the hourly search budget. Members keep being managed meanwhile."""
        j=self.journal;bid=j.state()['batch_id'];now=self.clock()
        reasons=[('RELIST_ONLY',30.)] if self.config.relist_only else []
        if self.monitor:
            self.monitor.load_recipe()
            if not self.monitor.recipe['trading']:reasons.append(('DRAIN',30.))
        if self._weekly_hold():
            reasons.append(('WEEKLY_'+weekly.phase(self.now()),min(weekly.phase_end(self.now()),300.)))
        if now<self.search_hold_until:reasons.append(('SEARCH_THROTTLED',self.search_hold_until-now))
        if now<self.bid_hold_until:reasons.append(('BID_THROTTLED',self.bid_hold_until-now))
        if now<self.denial_hold_until:reasons.append(('DENIAL_BURST',self.denial_hold_until-now))
        if self.config.search_budget and self.searches_last_hour()>=self.config.search_budget:reasons.append(('SEARCH_BUDGET',60.))
        wait=self._budget_wait()
        if wait>0:reasons.append(('BID_BUDGET',min(wait,300.)))
        if (not reasons and self.config.low_credit_hold and self.credit_view is not None and
                self.credit_view[0]<=self.config.entry_threshold):
            credits=self._credits()
            if credits is not None and credits<=self.config.entry_threshold:reasons.append(('LOW_CREDITS',30.))
        if not reasons and self.config.coin_reservation and self.coins_short:
            credits=self._credits()
            if credits is not None and self._fitting_band(credits-self._reserved(),peek=True) is None:
                reasons.append(('COINS_RESERVED',30.))
            elif credits is not None:self.coins_short=False
        if not reasons:
            if self.monitor and not self.denial_wave:self.monitor.set_mode('trading','FREE')
            return False
        reason,remaining=max(reasons,key=lambda r:r[1])
        if self.monitor:self.monitor.set_mode('monitoring',reason)
        if any(self._needs_status(m) for m in j.members()):
            if self.last_hold_handoff!=reason:
                self.last_hold_handoff=reason
                j.metric(bid,'ACQUISITION_HOLD',reason=reason,remaining=remaining,managing=True)
            j.checkpoint(phase='MANAGING');return True
        self.last_hold_handoff=None
        if self.low_credit_maintenance is None:  # 5 min into the hold; relist-only maintains at once
            self.low_credit_maintenance=self.clock()-(300 if reason=='RELIST_ONLY' else 0)
        # A relist left owed by an unclear read comes back after one hold step: EA
        # shows a run-out card as active with 0 s for 14 s (median) to 106 s, and
        # passes 5 min apart meet the next batch running out every time.
        if self.clock()-self.low_credit_maintenance>=(OWED_RELIST_RETRY if self.work.relist_retry else 300):
            # Whatever acquisition waits on (coins, a 461 wave, the search
            # throttle or budget), keep relisting expired listings and clearing
            # sold ones: coins come back only through sales.
            self.low_credit_maintenance=self.clock()
            j.checkpoint(phase='MAINTENANCE');return True
        j.metric(bid,'ACQUISITION_HOLD',reason=reason,remaining=remaining)
        start=self.clock();end=start+min(remaining,30)
        # Relist-only keeps the full market data collection (searches, never bids).
        if self.monitor is not None:
            self.monitor.run(bid,end-3,searches=reason not in {'SEARCH_THROTTLED','SEARCH_BUDGET'})
        elif self.collector is not None:
            self.collector.run(bid,end-3,searches=reason not in {'SEARCH_THROTTLED','SEARCH_BUDGET'})
        elif reason not in {'SEARCH_THROTTLED','SEARCH_BUDGET'}:self._collect_market(bid,end-3)
        while self.clock()<end:
            self.store.require_supervision()
            if self.holdout and self.clock()<end-3 and self.holdout.step():continue
            self.sleep(min(1,max(0,end-self.clock())))
        # The read stays whenever the collector got no answer this hold: the
        # watchdog needs a fresh EA answer (90 s), e.g. while searches are blocked.
        source=self.monitor.collector if self.monitor is not None else self.collector
        answered=source.answered_at if source is not None else None
        if ((self.config.relist_only or self.monitor is not None) and self.credit_view is not None and
                self.clock()-self.credit_view[1]<HOLD_BALANCE_INTERVAL and
                answered is not None and answered>=start):
            return True
        # Lean: no read while something else reached EA within the heartbeat.
        if (self.config.lean and self.credit_view is not None and self.clock()-self.credit_view[1]<HOLD_BALANCE_INTERVAL and
                self._idle()<LEAN_HEARTBEAT):
            return True
        try:
            balance=self.adapter.read(self.ids(),'balance')
            if balance['success']:
                self.credit_view=(balance['credits'],self.clock())
                self._balance_metric(bid,balance['credits'],'HOLD')
            else:j.metric(bid,'ACQUISITION_HOLD_READ_FAILED',error=balance.get('error'))
        except Exception as error:j.metric(bid,'ACQUISITION_HOLD_READ_FAILED',error=error_code(error))
        return True

    def _gap_wait(self):
        """True while bids are held after a maintenance write.

        Waits at most 30s per step in one-second supervised slices, then one
        balance read keeps native freshness. Reads never write or bid.
        """
        remaining=self.gap_remaining()
        if remaining<=0:return False
        bid=self.journal.state()['batch_id']
        self.journal.metric(bid,'MAINTENANCE_GAP',remaining=remaining,gap=self.config.maintenance_gap)
        end=self.clock()+min(remaining,30)
        while self.clock()<end:
            self.store.require_supervision();self.sleep(min(1,max(0,end-self.clock())))
        try:self.adapter.read(self.ids(),'balance')
        except Exception:self.journal.metric(bid,'MAINTENANCE_GAP_READ_FAILED')
        return True

    def gap_remaining(self):
        if self.config.maintenance_gap<=0:return 0
        row=self.store.db.execute("SELECT max(coalesce(completed_at,dispatched_at)) FROM c4_work WHERE dispatched_at IS NOT NULL").fetchone()
        if not row or not row[0]:return 0
        return max(0.,self.config.maintenance_gap-(self.now()-stamp(row[0])).total_seconds())

    def _maintain(self):
        """One maintenance pass: each check writes only when it has work."""
        j=self.journal;bid=j.state()['batch_id']
        self.last_maintenance=start=self.clock()
        interleaved=self.config.interleave and any(self._needs_status(m) for m in j.members())
        mark=self.store.db.execute('SELECT coalesce(max(rowid),0) FROM c4_work').fetchone()[0]
        wins=sum(1 for m in j.members() if m['state']=='PENDING_WIN')
        error=None
        try:
            self.work.recover_bulk()
            # A verified win is moved, then listed, within the same pass.
            for _ in range(2):
                if not any(m['state']=='PENDING_WIN' for m in j.members()):break
                self._wins()
            self.work.maintenance(scan=True)
            self.work.lost_at_capacity()
        except Exception as e:
            error=error_code(e)
            j.metric(bid,'MAINTENANCE_UNKNOWN',reason='MAINTENANCE_PASS_INCOMPLETE',error=error)
        finally:
            writes=[dict(op=json.loads(a)[1],state=s) for a,s in self.store.db.execute(
                'SELECT action,state FROM c4_work WHERE rowid>?',(mark,))]
            j.metric(bid,'MAINTENANCE_PASS',elapsed=self.clock()-start,interleaved=interleaved,wins_before=wins,
                     wins_after=sum(1 for m in j.members() if m['state']=='PENDING_WIN'),writes=writes,error=error)
            if interleaved:self._overrun_check(bid,'MAINTENANCE',self.clock()-start)
            if j.state()['lifecycle']=='RUNNING' and j.state()['phase']=='MAINTENANCE':
                j.checkpoint(phase='ACQUIRING',batch_id=bid)

    def _needs_status(self, m):
        """Active auctions, and wins whose terminal proof is not yet complete."""
        if m['target']['trade_id'] in self.unmapped:return False
        if m['state']=='ACTIVE':return True
        if m['state']!='PENDING_WIN' or self.work.moved(m):return False
        row=(m.get('proof') or {}).get('row') or {}
        return not (row.get('expires',1)<=0 and row.get('native_is_won') is True)

    def _remap(self, members):
        """After a restart, map members from one fresh watch-list read.

        Members absent from it cannot be status-read in this runtime (the page
        has no native DTO for them); they are excluded until a later re-map
        finds them again. Returns False while the read itself is unavailable.
        """
        j=self.journal;bid=members[0]['batch_id']
        try:refreshed=self._read('watched')
        except Exception:
            j.metric(bid,'MAPPING_RECOVERY_PENDING');return False
        if refreshed.get('result',{}).get('success') is not True:
            j.metric(bid,'MAPPING_RECOVERY_PENDING');return False
        self.mapping_refresh_needed=False
        present={r['trade_id'] for r in refreshed['result']['auctions']}
        self.unmapped-=present
        for m in members:
            trade=m['target']['trade_id']
            if trade not in present and trade not in self.unmapped and not self.work.moved(m):
                self.unmapped.add(trade)
                j.metric(m['batch_id'],'MAPPING_LOST',target=m['target'],state=m['state'])
        return True

    def _lean_wait(self):
        """Lean: no new round soon after one that found nothing; our auctions are still managed."""
        if not self.config.lean or self.clock()>=self.round_hold:return False
        self.quick=False
        if any(self._needs_status(m) for m in self.journal.members()):
            self.journal.checkpoint(phase='MANAGING');return True
        # The hold can end while members are checked (live 2026-12-08: negative sleep).
        self.sleep(max(0.,min(1.,self.round_hold-self.clock())));return True

    def _idle(self):
        """Seconds since the last request sent to EA."""
        e=self.adapter.executor
        return float('inf') if e.last_start is None else e.clock()-e.last_start

    def _lean_read_due(self):
        """Lean: read our auctions only near an end we can still answer, or one already past."""
        if self._idle()>=LEAN_HEARTBEAT:return True
        if self.lean_read is not None and self.clock()-self.lean_read<LEAN_POLL:return False
        answer=self._soonest_end()
        if answer is not None and answer<=LEAN_EDGE:return True
        for m in self.journal.members():
            if not self._needs_status(m):continue
            proof=m.get('proof') or {};row=proof.get('row') or {}
            if not proof.get('at') or row.get('expires') is None:return True
            if (stamp(proof['at'])+timedelta(seconds=row['expires'])-self.now()).total_seconds()<=0:return True
        return False

    def _interleave_step(self, bid, submitted):
        """After a managing cycle: open a round, a maintenance pass or a short round, or wait. True if it handed off."""
        j=self.journal
        soonest=self._soonest_end()
        # Only a rebid actually sent is a live bidding war. An auction
        # outbid beyond our cap cannot be rebid and must not block.
        # Nothing actionable live (all priced out, or bid_at_cap): no window.
        horizon=float('inf') if soonest is None else soonest
        answer=self._answer_end()
        quick=(self.config.overlap and (answer is None or answer>OVERLAP_MIN) and horizon<=self.config.interleave_window and
               not self._quick_yields() and self._acquisition_blocked() is None and self._overlap_on())
        if quick:
            self.last_interleave_wait=None;self.quick=True
            j.metric(bid,'INTERLEAVE',step='QUICK',soonest_end=soonest)
            j.checkpoint(phase='ACQUIRING');return True
        if submitted:wait='REBID_CYCLE'
        elif horizon>self.config.maintenance_window and self._maintenance_due():
            self.last_interleave_wait=None
            j.metric(bid,'INTERLEAVE',step='MAINTENANCE',soonest_end=soonest)
            j.checkpoint(phase='MAINTENANCE');return True
        elif horizon<=self.config.interleave_window:wait='WINDOW'
        else:
            blocked=self._acquisition_blocked()
            if blocked is None:
                self.last_interleave_wait=None
                j.metric(bid,'INTERLEAVE',step='ACQUIRING',soonest_end=soonest)
                j.checkpoint(phase='ACQUIRING');return True
            wait='ACQUISITION_HELD:'+blocked
        if wait and wait!=self.last_interleave_wait:
            j.metric(bid,'INTERLEAVE_WAIT',reason=wait,soonest_end=soonest)
        self.last_interleave_wait=wait
        return False

    def _manage(self):
        j=self.journal;members=j.members()
        if members and self.mapping_refresh_needed and not self._remap(members):return
        if not any(self._needs_status(m) for m in members):
            # Won items and every other account write belong to MAINTENANCE.
            j.checkpoint(phase='MAINTENANCE');return
        if self.last_cycle is not None:
            delay=self.last_cycle+self.config.cycle_target-self.clock()
            if delay>0:self.sleep(delay)
        start=self.clock();self.last_cycle=start;bid=members[0]['batch_id']
        # A claimed auction can disappear from watched/status. Its independently
        # confirmed move retains terminal/paid provenance; listing still requires
        # a new exact physical inventory and current caps in this runtime.
        active=[m for m in members if m['state']!='PENDING_WIN' or not self.work.moved(m)]
        try:
            if self.config.lean and not self._lean_read_due():
                if self.config.interleave and self._interleave_step(bid,[]):return
                return
            self.lean_read=self.clock()
            active=[m for m in active if m['target']['trade_id'] not in self.unmapped]
            # A native status read takes at most 10 targets: read live members in
            # chunks (continuous acquisition can track more than one batch's 10).
            reads=[]
            for i in range(0,len(active),10):
                chunk=active[i:i+10]
                status=self._status([m['target'] for m in chunk],bid)
                if status:
                    self._apply(status,{m['target']['trade_id']:m for m in chunk},bid);reads.append((status,chunk))
            if reads:
                actions=[]
                current={m['target']['trade_id'] for m in j.members() if m['state']=='ACTIVE'}
                for status,chunk in reads:
                    for m in chunk:
                        if m['target']['trade_id'] not in current:continue
                        try:row,_=self.store.linked_row(status['command_id'],m['target'])
                        except ValueError:continue
                        deadline=stamp(status['network_at'])+timedelta(seconds=row['expires'])
                        if (self.config.step_up and row['bid_state']=='outbid' and
                                (deadline-self.now()).total_seconds()>STEP_UP_REBID_LEFT):
                            self._hold(bid,m['target'],'STEP_UP_WAIT');continue
                        if row['trade_state']=='active' and row['bid_state']=='outbid' and deadline>self.now():
                            actions.append((deadline,m,row,status['command_id']))
                        else:self._hold(bid,m['target'],'HIGHEST_OR_NOT_ACTIONABLE',bid_state=row['bid_state'],trade_state=row['trade_state'])
                submitted=[]
                # A quiet cycle (nothing to answer) has room for one control-group read.
                if not actions:
                    soonest=self._soonest_end()
                    if self.monitor and soonest is None and self._idle_for_monitor():
                        # Nothing live can still be answered (all past our cap): use the hold fully.
                        self.monitor.run(bid,self.clock()+MONITOR_SLICE,searches=self.clock()>=self.search_hold_until and not(
                            self.config.search_budget and self.searches_last_hour()>=self.config.search_budget))
                    elif self.monitor and (soonest is None or soonest>8):self.monitor.quick(bid)
                    elif self.holdout and not self.monitor:self.holdout.step()
                for _,m,row,read_id in sorted(actions,key=lambda a:(a[0],a[1]['target']['trade_id'])):
                    # Members can come from different batches once an unresolved
                    # win or unmapped auction outlives its batch; each keeps its own.
                    result=self._bid(m['batch_id'],m,read_id,row,'rebid')
                    if result:submitted.append(result)
                    elif self.credit_held_now!=m['target']['trade_id']:
                        self._hold(bid,m['target'],'CAP_OR_LOCAL_AUTHORITY',current_bid=row['current_bid'],cap=m['cap'])
                for i in range(0,len(submitted),10):
                    part=submitted[i:i+10]
                    readback=self._status([m['target'] for m,_,_ in part],bid)
                    if readback:self._apply(readback,{m['target']['trade_id']:m for m,_,_ in part},bid,
                        after={m['target']['trade_id']:at for m,_,at in part})
                    for m,cid,_ in part:
                        if not readback or m['target'] in readback['missing']:j.abandon(cid)
                if self.config.interleave and self._interleave_step(bid,submitted):return
            if not j.members():j.update_batch(bid,state='SETTLED')
            if not any(self._needs_status(m) for m in j.members()):j.checkpoint(phase='MAINTENANCE')
        finally:
            elapsed=self.clock()-start
            j.metric(bid,'CYCLE',elapsed=elapsed,target=self.config.cycle_target,
                     missed_targets=max(0,math.ceil(elapsed/self.config.cycle_target)-1))
