"""Market data collection for the relist-only mode (--collect). Read-only: searches
and trade status reads, never a bid or a listing.

Four streams, all in market-data.sqlite3, run in the idle time of each hold:
- ladder: per card about hourly (held cards, priced cards and the universe), a
          page sample (samples_v1), the true cheapest buy-now and the listings
          within +5% and +10% of the cheapest still on offer when counting (ladder_v1);
- follow: listings sampled from every price page (up to 10 each, 'depth' for
          the ladder's depth pages nearest the true low), and every auction a
          discovery search shows, followed with trade status reads until they
          end: sold (at what price) or expired (followed_v1);
- shadow: the discovery searches acquisition would make in each band, without
          bidding; every card they show joins the universe (universe_v1).
Times are epoch seconds.
"""
import statistics

from fc_access.production_v1.contracts import Search, stamp

LADDER_INTERVAL = 3600.0
DISCOVERY_INTERVAL = 120.0
UNIVERSE_HOURS = 24
# Listings followed per price-search page (spread from cheapest to dearest).
FOLLOW_PER_PAGE = 10
LADDER_STEPS = 6
# A listing found at the bottom of a walk can be gone by the depth search (live
# 2026-11-28/29: 29% of ladders; 14% had nothing within +5% left). Depth is then
# counted again from the cheapest listing still on offer, up to this many more times.
LADDER_RECOUNTS = 2
FOLLOW_GRACE = 5.0
# A bid near the end pushes an auction's end back (~30 s; live bidding wars ran
# minutes), so a still-running auction is checked again up to this many times.
FOLLOW_MAX_CHECKS = 40
# ...and no sooner than this: its final price needs one read after it closes,
# while reading at every pushed-back end (15-30 s) took ~60% of status reads in
# hot hours (live 2026-11-28: 1,063 rechecks/h) and starved the ladders.
WAR_RECHECK = 60.0
# A status read takes up to 10 listings: a read waits until 10 are due, or until the
# oldest has been due this long. Before, 144 of 471 reads an hour carried only 1-2
# listings (live 2026-11-28). Reads up to 223 s after an end still gave its final state.
READ_HOLD = 30.0
BATCH = 10
# Last-minute watch (config.watch_final, read-only): discovery auctions whose bid is
# below WATCH_BID of the card's newest ladder low and which end within WATCH_SECONDS
# are read again and again, up to BATCH at once, until they close (at most WATCH_KEEP
# seconds each), to see when rivals bid and when they stop.
WATCH_BID = 0.35
WATCH_SECONDS = 150.0
WATCH_KEEP = 900.0
# Every third request serves the other streams, and a ladder (several searches, a
# hole of ~30 s in the watch) runs at most this often while auctions are watched.
WATCH_RUN = 2
WATCH_LADDER = 300.0

SCHEMA = '''
CREATE TABLE IF NOT EXISTS ladder_v1(definition_id INTEGER NOT NULL, at REAL NOT NULL, page_low INTEGER,
    true_low INTEGER, steps INTEGER NOT NULL, n5 INTEGER, more5 INTEGER, n10 INTEGER, more10 INTEGER, searches INTEGER NOT NULL,
    settled_low INTEGER);
CREATE INDEX IF NOT EXISTS ladder_v1_def_at ON ladder_v1(definition_id, at);
CREATE TABLE IF NOT EXISTS followed_v1(trade_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, definition_id INTEGER NOT NULL,
    source TEXT NOT NULL, band TEXT, seen_at REAL NOT NULL, expires_at REAL NOT NULL, starting_bid INTEGER,
    buy_now INTEGER, current_bid INTEGER, bid_state TEXT, page_low INTEGER, rank INTEGER, page_n INTEGER,
    status TEXT NOT NULL, final_state TEXT, final_bid INTEGER, checked_at REAL, checks INTEGER NOT NULL DEFAULT 0,
    single INTEGER NOT NULL DEFAULT 0, error TEXT);
CREATE INDEX IF NOT EXISTS followed_v1_due ON followed_v1(status, expires_at);
CREATE TABLE IF NOT EXISTS watched_v1(trade_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, definition_id INTEGER NOT NULL,
    start_at REAL NOT NULL, first_bid INTEGER, low INTEGER NOT NULL, starting_bid INTEGER, buy_now INTEGER, outcome TEXT);
CREATE TABLE IF NOT EXISTS watch_v1(trade_id TEXT NOT NULL, at REAL NOT NULL, expires INTEGER, current_bid INTEGER,
    bid_state TEXT, trade_state TEXT);
CREATE INDEX IF NOT EXISTS watch_v1_trade ON watch_v1(trade_id, at);
CREATE TABLE IF NOT EXISTS universe_v1(definition_id INTEGER PRIMARY KEY, first_seen REAL NOT NULL,
    last_seen REAL NOT NULL, seen INTEGER NOT NULL);
'''


def step(price):
    """EA's price step at or above ``price``."""
    return 50 if price < 1000 else 100 if price < 10000 else 250 if price < 50000 else 500 if price < 100000 else 1000


def below(price):
    """The highest legal price under ``price``."""
    p = price - 1
    return max(150, p - p % step(p))


def floor_tick(price):
    return max(150, price - price % step(price))


def rows_of(v, definition_id=None):
    rows = (v.get('result') or {}).get('auctions') or []
    return [r for r in rows if r.get('trade_state') == 'active' and r.get('buy_now_price') and
            (definition_id is None or r['item']['definition_id'] == definition_id)]


class Collector:
    def __init__(self, controller):
        self.c = controller
        self.db = controller.market_data.db
        self.db.executescript(SCHEMA)
        # Databases made before settled_low keep their rows with it NULL.
        if 'settled_low' not in {r[1] for r in self.db.execute('PRAGMA table_info(ladder_v1)')}:
            self.db.execute('ALTER TABLE ladder_v1 ADD COLUMN settled_low INTEGER')
        # Status reads work only for trades this page load has seen in a search; a
        # new worker may run on a reloaded page, so earlier open listings are lost
        # (reading them would fail and count as persistent read failures).
        self.db.execute("UPDATE followed_v1 SET status='lost',error='restart' WHERE status='open'")
        self.db.commit()
        self.next_discovery = 0.0
        self.band_index = 0
        self.stats = {}
        self.urgent = set()
        # When EA last answered one of the collector's requests (monotonic clock).
        self.answered_at = None
        # Last-minute watch: trade -> [item, card, start, estimated end], the run of
        # watch reads since another stream was served, and when a ladder last ran.
        self.watching, self.watch_run, self.last_ladder = {}, 0, float('-inf')

    # -- helpers -------------------------------------------------------------
    def now(self):
        return self.c.now().timestamp()

    def count(self, key, n=1):
        self.stats[key] = self.stats.get(key, 0)+n

    def search(self, query):
        self.c.store.require_supervision()
        self.count('searches')
        v = self.c.native.search(self.c.ids(), query)
        self.answered_at = self.c.clock()
        return v

    def follow(self, v, source, *, band=None, rows=None):
        """Store listings from a search page to follow until they end."""
        rows = rows if rows is not None else rows_of(v)
        if not rows: return 0
        at = stamp(v['freshness']['network_at']).timestamp() if v['freshness'].get('network_at') else self.now()
        low = min(r['buy_now_price'] for r in rows)
        ordered = sorted(rows, key=lambda r: r['buy_now_price'])
        if source != 'discovery' and len(ordered) > FOLLOW_PER_PAGE:
            k = len(ordered)-1
            ordered = [ordered[round(k*i/(FOLLOW_PER_PAGE-1))] for i in range(FOLLOW_PER_PAGE)]
        added = 0
        with self.db:
            for rank, r in enumerate(ordered):
                if r.get('expires', 0) <= 0: continue
                cur = self.db.execute('''INSERT OR IGNORE INTO followed_v1(trade_id,item_id,definition_id,source,band,seen_at,
                    expires_at,starting_bid,buy_now,current_bid,bid_state,page_low,rank,page_n,status)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'open')''',
                    (r['trade_id'], r['item']['item_id'], r['item']['definition_id'], source, band, at, at+r['expires'],
                     r.get('starting_bid'), r['buy_now_price'], r.get('current_bid'), r.get('bid_state'), low,
                     sorted(x['buy_now_price'] for x in rows).index(r['buy_now_price']), len(rows)))
                added += cur.rowcount
        self.count('followed', added)
        return added

    def universe(self, definition_ids):
        now = self.now()
        with self.db:
            for d in set(definition_ids):
                self.db.execute('''INSERT INTO universe_v1 VALUES(?,?,?,1) ON CONFLICT(definition_id)
                    DO UPDATE SET last_seen=excluded.last_seen, seen=seen+1''', (d, now, now))

    # -- streams -------------------------------------------------------------
    def follow_due(self, first=True):
        """One status read for followed listings whose end has passed. True if it read.

        ``first``: listings not read since their end, and bidding wars more than
        WAR_RECHECK overdue for their next read; these come before every search.
        Otherwise: the bidding wars due now, which wait behind the ladders of cards
        with live discovery follows (run).

        A read waits until it can carry BATCH listings (the other kind fills it), or
        until its oldest has been due READ_HOLD; one to be read singly is read at once."""
        now = self.now()
        def due(which, args):
            return self.db.execute(f'''SELECT trade_id,item_id,definition_id,single,checks,expires_at FROM followed_v1
                WHERE status='open' AND expires_at+?<=? {which} ORDER BY expires_at LIMIT {2*BATCH}''', (FOLLOW_GRACE, now, *args)).fetchall()
        first_class = ('AND (checks=0 OR expires_at+?<=?)', (WAR_RECHECK, now))
        rest_class = ('AND checks>0', ())
        rows = due(*(first_class if first else rest_class))[:BATCH]
        if not rows: return False
        if any(r[3] for r in rows):
            rows = [next(r for r in rows if r[3])]
        else:
            # Fill the read with the other listings due (no extra read), and hold it
            # until it is full or its oldest listing has waited READ_HOLD.
            oldest = rows[0][5]
            have = {r[0] for r in rows}
            rows += [r for r in due(*(rest_class if first else first_class)) if r[0] not in have and not r[3]][:BATCH-len(rows)]
            if len(rows) < BATCH and now-(oldest+FOLLOW_GRACE) < READ_HOLD: return False
        targets = [dict(trade_id=t, item_id=i, definition_id=d) for t, i, d, *_ in rows]
        self.c.store.require_supervision()
        self.count('status_reads')
        try:
            v = self.c.adapter.status_batch(self.c.ids(), targets)
            ok = v['success']
        except Exception as error:
            v, ok = None, False; err = type(error).__name__
        else:
            err = v.get('error') if not ok else None
            if ok: self.answered_at = self.c.clock()
        with self.db:
            if not ok:
                if len(targets) > 1:
                    # One trade the page no longer knows fails the batch: read singly.
                    self.db.executemany('UPDATE followed_v1 SET single=1 WHERE trade_id=?', [(t['trade_id'],) for t in targets])
                else:
                    self.db.execute("UPDATE followed_v1 SET status='lost',error=?,checked_at=? WHERE trade_id=?",
                                    (str(err)[:60], now, targets[0]['trade_id']))
                    self.count('lost')
                return True
            seen = {r['trade_id']: r for r in v['auctions']}
            for t, _, _, _, checks, _ in rows:
                r = seen.get(t)
                if r is None:
                    self.db.execute("UPDATE followed_v1 SET status='missing',checked_at=?,checks=checks+1 WHERE trade_id=?", (now, t))
                    self.count('missing')
                elif r['trade_state'] == 'closed' and (r.get('current_bid') or 0) > 0:
                    self.db.execute('''UPDATE followed_v1 SET status='sold',final_state='closed',final_bid=?,checked_at=?,
                        checks=checks+1 WHERE trade_id=?''', (r['current_bid'], now, t))
                    self.count('sold')
                elif r['trade_state'] in ('expired', 'closed'):
                    self.db.execute('''UPDATE followed_v1 SET status='expired',final_state=?,final_bid=?,checked_at=?,
                        checks=checks+1 WHERE trade_id=?''', (r['trade_state'], r.get('current_bid'), now, t))
                    self.count('expired')
                elif checks+1 >= FOLLOW_MAX_CHECKS:
                    self.db.execute("UPDATE followed_v1 SET status='stale',checked_at=?,checks=checks+1 WHERE trade_id=?", (now, t))
                else:
                    left = r.get('expires') if (r.get('expires') or 0) > 0 else 15
                    self.db.execute('UPDATE followed_v1 SET expires_at=?,checked_at=?,checks=checks+1 WHERE trade_id=?',
                                    (now+max(left, WAR_RECHECK), now, t))
        return True

    def watch_fill(self, now):
        """Add discovery auctions that end soon with a low bid, up to BATCH watched."""
        room = BATCH-len(self.watching)
        if room <= 0: return
        for t, i, d, e, bid, start, bn in self.db.execute('''SELECT trade_id,item_id,definition_id,expires_at,current_bid,
                starting_bid,buy_now FROM followed_v1 WHERE status='open' AND source='discovery' AND expires_at>? AND expires_at<=?
                AND trade_id NOT IN (SELECT trade_id FROM watched_v1) ORDER BY expires_at LIMIT 60''',
                (now, now+WATCH_SECONDS)).fetchall():
            low = self.db.execute('SELECT COALESCE(settled_low,true_low) FROM ladder_v1 WHERE definition_id=? AND at>=? '
                                  'AND COALESCE(settled_low,true_low) IS NOT NULL ORDER BY at DESC LIMIT 1', (d, now-86400)).fetchone()
            if not low or (bid or start or 0) >= WATCH_BID*low[0]: continue
            with self.db:
                self.db.execute('INSERT INTO watched_v1 VALUES(?,?,?,?,?,?,?,?,NULL)', (t, i, d, now, bid, low[0], start, bn))
            self.watching[t] = [i, d, now, e]
            room -= 1
            if room == 0: break

    def watch_end(self, trade_id, outcome):
        self.watching.pop(trade_id, None)
        with self.db: self.db.execute('UPDATE watched_v1 SET outcome=? WHERE trade_id=?', (outcome, trade_id))
        self.count('watch_ended')

    def watch_step(self):
        """One status read of the watched auctions. True if it read. Never a bid or a search."""
        now = self.now()
        for t, w in list(self.watching.items()):
            if now-w[2] > WATCH_KEEP: self.watch_end(t, 'timeout')
        self.watch_fill(now)
        if not self.watching: return False
        targets = [dict(trade_id=t, item_id=w[0], definition_id=w[1]) for t, w in self.watching.items()]
        self.c.store.require_supervision()
        self.count('watch_reads')
        try:
            v = self.c.adapter.status_batch(self.c.ids(), targets); ok = v['success']
        except Exception as error:
            if type(error).__name__ == 'SupervisionLost': raise
            v, ok = None, False
        if not ok:
            # One trade the page no longer knows fails the batch: stop watching them all.
            for t in list(self.watching): self.watch_end(t, 'unreadable')
            return True
        self.answered_at = self.c.clock()
        now = self.now(); seen = {r['trade_id']: r for r in v['auctions']}
        for t in list(self.watching):
            r = seen.get(t)
            if r is None:
                self.watch_end(t, 'missing'); continue
            with self.db:
                self.db.execute('INSERT INTO watch_v1 VALUES(?,?,?,?,?,?)', (t, now, r.get('expires'), r.get('current_bid'),
                                                                              r.get('bid_state'), r['trade_state']))
            if r['trade_state'] != 'active': self.watch_end(t, r['trade_state'])
            else: self.watching[t][3] = now+(r.get('expires') or 0)
        return True

    def discovery(self):
        """One band's discovery search, as acquisition would make it, without bidding."""
        bands = list(self.c.config.bands)
        band = bands[self.band_index % len(bands)]; self.band_index += 1
        if self.band_index % len(bands) == 0: self.next_discovery = self.c.clock()+DISCOVERY_INTERVAL
        page = 0
        while True:
            page += 1
            v = self.search(Search.discovery(page=page, max_bid=band[0], min_buy=band[1]))
            rows = rows_of(v)
            self.follow(v, 'discovery', band=f'{band[0]}:{band[1]}', rows=rows)
            self.universe(r['item']['definition_id'] for r in rows)
            if (any(r['expires'] > self.c.config.min_seconds_left for r in rows) or
                    page >= self.c.config.discovery_pages or len(rows) < 21): break

    def targets(self):
        """Due ladders: held cards, priced cards and the universe, each about hourly.
        Between ladders a card's price moves no more than the noise of one page
        (live 2026-11-23: page median change ~3-4% at 15, 30, 60 and 120 min), so
        each ladder's first page is the card's only page sample."""
        now = self.now(); held = set()
        row = self.c.store.db.execute("SELECT result FROM c4_commands WHERE state='DONE' AND "
            "json_extract(body,'$.operation')='transfer_list' ORDER BY rowid DESC LIMIT 1").fetchone()
        if row and row[0]:
            import json
            held = {r['item']['definition_id'] for r in (json.loads(row[0]).get('result') or {}).get('auctions') or []}
        cards = set()
        ctx = self.c.adapter.context
        cards |= {d for (d,) in self.c.pricing.cache.db.execute(
            'SELECT definition_id FROM completed_quotes_v1 WHERE account=? AND game=? AND platform=?',
            (ctx['account'], ctx['game'], ctx['platform']))}
        cards |= {d for (d,) in self.db.execute('SELECT definition_id FROM universe_v1 WHERE last_seen>=?', (now-UNIVERSE_HOURS*3600,))}
        # Cards with live discovery follows come first: a follow is read against
        # its card's ladder, and in hot hours (live 2026-11-27/28) about a fifth of
        # discovery follows had no ladder within 2 h.
        live = {d for (d,) in self.db.execute(
            "SELECT DISTINCT definition_id FROM followed_v1 WHERE status='open' AND source='discovery'")}
        due = []
        for d in sorted(held | cards | live):
            last_ladder = self.db.execute('SELECT max(at) FROM ladder_v1 WHERE definition_id=?', (d,)).fetchone()[0]
            if last_ladder is None or now-last_ladder >= LADDER_INTERVAL:
                due.append((d not in live, last_ladder or 0, d, 'ladder', 'held' if d in held else 'index'))
        due.sort()
        self.urgent = live & {d for _, _, d, _, _ in due}
        return [(d, kind, src) for _, _, d, kind, src in due]

    def ladder(self, d, source):
        """True cheapest buy-now of a card, and how many listings sit within +5%/+10%.

        After the first page (low L), one search up to L+10%: when it holds fewer
        than a page (21), it is every listing in that range, so its cheapest is the
        true low and both depths count from it (2 searches). Otherwise walk down
        with a falling max buy-now, then count the depths (live: ~43% complete).

        true_low is the cheapest listing the walk saw. The depths count from
        settled_low, the cheapest one still on offer when they were counted: usually
        the same, but a bargain is often gone seconds after the walk found it. Both
        depths are NULL when no base could be settled."""
        searches = self.stats.get('searches', 0)
        # Listings this ladder has seen and no later page has shown gone. A listing once
        # shown gone stays gone (live 2026-11-29: 99% of those had been bought): EA answers
        # a search it was just asked from a copy up to ~30 s old, which can still show it.
        known, gone, asked = {}, set(), set()
        def page(max_buy=None):
            asked.add(max_buy)
            v = self.search(Search.pricing(d, max_buy=max_buy) if max_buy else Search.pricing(d))
            rows = rows_of(v, d)
            full = bool((v.get('coverage') or {}).get('has_more')) or len(rows) >= 21
            if max_buy and not full:
                # Such a page holds every listing up to max_buy: an earlier one it lacks is gone.
                there = {r['trade_id'] for r in rows}
                for t in [t for t, price in known.items() if price <= max_buy and t not in there]:
                    del known[t]; gone.add(t)
            rows = [r for r in rows if r['trade_id'] not in gone]
            known.update((r['trade_id'], r['buy_now_price']) for r in rows)
            return v, rows, full
        v, rows, _ = page()
        self.c._record_search(d, v, source)
        self.follow(v, source, rows=rows)
        page_low = min((r['buy_now_price'] for r in rows), default=None)
        def unasked(max_buy):
            # A search not made yet, so not a copy: its few dearer rows do not count.
            while max_buy in asked: max_buy += step(max_buy)
            return max_buy
        low, steps, settled, depth = page_low, 0, None, {5: (None, None), 10: (None, None)}
        count = lambda rs, base, pct: sum(1 for r in rs if r['buy_now_price'] <= floor_tick(int(base*(100+pct)/100)))
        ten = None  # a page already searched that covers +10% of the base to count from
        if low:
            # Depth pages hold the listings nearest the true low: follow them too
            # (source 'depth'), at no extra search.
            wide_v, wide, wide_full = page(floor_tick(int(low*110/100)))
            self.follow(wide_v, 'depth', rows=wide)
            ten = (wide, wide_full)
            if wide and not wide_full:
                low = min(low, min(r['buy_now_price'] for r in wide))
            else:
                while steps < LADDER_STEPS and low > 150:
                    steps += 1
                    _, cheaper, _ = page(below(low))
                    if not cheaper: break
                    low = min(r['buy_now_price'] for r in cheaper)
                # The wide page's +10% range is the base's own only when the walk found nothing cheaper.
                if low != page_low: ten = None
            base = low
            for _ in range(LADDER_RECOUNTS+1):
                # +10% first: when that page is not full it holds every listing within
                # +5% too, so both depths come from one search, at one moment (counting
                # them from two searches seconds apart let a sale in between give
                # n5 > n10 or n5 = 0, and cost a search).
                if ten is None:
                    w, w_rows, full = page(unasked(floor_tick(int(base*110/100)))); self.follow(w, 'depth', rows=w_rows)
                    ten = (w_rows, full)
                w_rows, full = ten; five = None
                if full:
                    w, five, five_full = page(unasked(floor_tick(int(base*105/100)))); self.follow(w, 'depth', rows=five)
                alive = min(known.values(), default=None)
                if alive == base:
                    settled = base
                    # A full page shows only 21 of its range and can lack the base itself (live
                    # 2026-11-30: n5 = 0 beside a settled low): a depth read from one is a lower
                    # bound, of what both pages showed plus the base.
                    near = {r['trade_id'] for r in w_rows+(five or []) if r['trade_id'] in known}
                    near |= {t for t, price in known.items() if price == base}
                    least = lambda pct: count([{'buy_now_price': known[t]} for t in near], base, pct)
                    depth = {5: (least(5) if full and five_full else count(five if full else w_rows, base, 5), int(full and five_full)),
                             10: (least(10) if full else count(w_rows, base, 10), int(full))}
                    break
                if alive is None: break
                # The base is gone (or a cheaper listing appeared, which this page covers).
                ten = ten if alive < base and not full else None
                base = alive
        with self.db:
            self.db.execute('INSERT INTO ladder_v1(definition_id,at,page_low,true_low,steps,n5,more5,n10,more10,searches,'
                            'settled_low) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                            (d, self.now(), page_low, low, steps, depth[5][0], depth[5][1], depth[10][0], depth[10][1],
                             self.stats.get('searches', 0)-searches, settled))
        self.count('ladders')

    # -- loop ----------------------------------------------------------------
    def run(self, bid, until, *, searches=True):
        """Collect until ``until`` (monotonic clock). Status reads always; searches
        only when allowed (not throttled). Stops searching on an EA refusal."""
        self.stats = {}
        error = None; queue = None
        try:
            while self.c.clock() < until:
                self.c.store.require_supervision()
                watch = self.c.config.watch_final
                if watch:
                    if self.watch_run < WATCH_RUN and self.watch_step():
                        self.watch_run += 1; continue
                    self.watch_run = 0
                ladders = not watch or not self.watching or self.c.clock()-self.last_ladder >= WATCH_LADDER
                # Order: listings that just ended (their final read), discovery when
                # due, ladders of cards with live discovery follows, bidding wars
                # due a read, then the other ladders.
                if self.follow_due(first=True): continue
                if not searches:
                    if self.follow_due(first=False): continue
                    if watch and self.watch_step(): continue
                    break
                if self.c.clock() >= self.next_discovery:
                    self.discovery(); continue
                if queue is None: queue = self.targets()
                if queue and queue[0][0] in self.urgent and ladders:
                    d, kind, src = queue.pop(0)
                    self.last_ladder = self.c.clock(); self.ladder(d, src); continue
                if self.follow_due(first=False): continue
                if not queue or not ladders:
                    if watch and self.watch_step(): continue
                    break
                d, kind, src = queue.pop(0)
                self.last_ladder = self.c.clock(); self.ladder(d, src)
        except ValueError as e:
            if type(e).__name__ == 'SupervisionLost': raise
            if str(e) == 'service_failed':
                # EA refused a search (429): the usual search pause applies.
                self.c.search_hold_until = self.c.clock()+self.c.config.throttle_pause
                self.c.journal.metric(bid, 'SEARCH_THROTTLED', pause=self.c.config.throttle_pause, source='collect')
            error = 'ValueError:'+str(e)[:40]
        except Exception as e:
            if type(e).__name__ == 'SupervisionLost': raise
            error = type(e).__name__
        if self.stats or error:
            self.c.journal.metric(bid, 'COLLECT', error=error, **self.stats)
        return self.stats
