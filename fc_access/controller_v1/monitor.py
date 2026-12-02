"""Monitoring mode (config.modes): what the bot does with the lane time trading does not need.

Read-only: searches and trade status reads, never a bid. Composed from the collector's
streams and the control group. What runs is a recipe, a small JSON file read again
whenever it changes, so the collection can follow the research question without a
restart. Every switch between trading and monitoring is recorded in mode_v1, which
tags every row collected in between.
"""
import json
from pathlib import Path
import secrets

from .collector import WATCH_LADDER, WATCH_RUN, Collector

# 'trading': false in the recipe drains the bot: no new opening bids, live auctions are still
# answered to the end. Used before every restart: a restart takes ~80 s and loses them.
DEFAULT = dict(searches_per_hour=100, holdout=True, watch=True, follow=True, ladder=True, discovery_interval=120, trading=True, probe_fast_share=0.8)
# Monitoring leaves this many of the hour's search budget to trading.
TRADING_SEARCHES = 80
# A ladder is several searches in a row: it starts only with room for this many.
LADDER_ROOM = 10
DISCOVERY_ROOM = 3
# Ladders leave this many of the monitoring searches to discovery, which answers the
# open question and is cheap (live 2026-12-01: ladders used the hour's cap and starved it).
LADDER_KEEPS = 30
SCHEMA = '''
CREATE TABLE IF NOT EXISTS mode_v1(at REAL NOT NULL, mode TEXT NOT NULL, cause TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS mode_v1_at ON mode_v1(at);
'''


def parse_recipe(text):
    value = json.loads(text)
    if type(value) is not dict or set(value) - set(DEFAULT): raise ValueError('invalid_recipe')
    out = {**DEFAULT, **value}
    for key in ('holdout', 'watch', 'follow', 'ladder', 'trading'):
        if type(out[key]) is not bool: raise ValueError('invalid_recipe')
    if isinstance(out['probe_fast_share'], bool) or not isinstance(out['probe_fast_share'], (int, float)) or not 0 <= out['probe_fast_share'] <= 1:
        raise ValueError('invalid_recipe')
    for key, low, high in (('searches_per_hour', 0, 1000), ('discovery_interval', 30, 86400)):
        if type(out[key]) is not int or not low <= out[key] <= high: raise ValueError('invalid_recipe')
    return out


class Monitor:
    def __init__(self, controller):
        self.c = controller
        self.db = controller.market_data.db
        self.db.executescript(SCHEMA)
        self.collector = Collector(controller)
        self.recipe, self.recipe_stamp = dict(DEFAULT), None
        self.searched = []
        self.queue, self.queue_at = None, None
        self.mode = None

    # -- recipe and mode log ---------------------------------------------------
    def load_recipe(self):
        """Read the recipe again when its file changed. A bad one leaves the last good one."""
        path = self.c.config.recipe
        stamp = None
        if not path: return
        try:
            stamp = Path(path).stat().st_mtime_ns
            if stamp == self.recipe_stamp: return
            recipe = parse_recipe(Path(path).read_text(encoding='utf-8'))
        except FileNotFoundError:
            return
        except (ValueError, OSError, TypeError):
            self.c.journal.metric(self.c.journal.state()['batch_id'], 'RECIPE_INVALID')
            self.recipe_stamp = stamp
            return
        self.recipe, self.recipe_stamp = recipe, stamp
        self.c.journal.metric(self.c.journal.state()['batch_id'], 'RECIPE', **recipe)

    def set_mode(self, mode, cause):
        if (mode, cause) == self.mode: return
        self.mode = (mode, cause)
        with self.db: self.db.execute('INSERT INTO mode_v1 VALUES(?,?,?)', (self.c.now().timestamp(), mode, cause))
        self.c.journal.metric(self.c.journal.state()['batch_id'], 'MODE', mode=mode, cause=cause)

    # -- work --------------------------------------------------------------
    def allow(self, n):
        now = self.c.clock()
        self.searched = [t for t in self.searched if now-t < 3600]
        budget = self.c.config.search_budget
        return (len(self.searched)+n <= self.recipe['searches_per_hour'] and
                (not budget or self.c.searches_last_hour()+n <= budget-TRADING_SEARCHES))

    def _search(self, work):
        before = self.collector.stats.get('searches', 0)
        work()
        done = self.collector.stats.get('searches', 0)-before
        self.searched += [self.c.clock()]*done

    def reads(self):
        """One status read of something that is due. Never a search. True if it read."""
        r, col = self.recipe, self.collector
        if self.c.config.lean: return False  # lean: no data collection
        if r['holdout'] and self.c.holdout and self.c.holdout.step(): return True
        if r['follow'] and col.follow_due(first=True): return True
        if r['watch'] and col.watch_run < WATCH_RUN and col.watch_step():
            col.watch_run += 1; return True
        col.watch_run = 0
        return False

    def step(self, searches):
        """One unit of work. True if it did something."""
        col, r = self.collector, self.recipe
        if self.c.config.lean: return False
        if self.reads(): return True
        if searches:
            if self.c.clock() >= col.next_discovery and self.allow(DISCOVERY_ROOM):
                def work(): col.discovery()
                self._search(work)
                if col.next_discovery > self.c.clock(): col.next_discovery = self.c.clock()+r['discovery_interval']
                return True
            if r['ladder'] and self.allow(LADDER_ROOM+LADDER_KEEPS):
                if self.queue is None or not self.queue or self.c.clock()-self.queue_at > 60:
                    self.queue, self.queue_at = col.targets(), self.c.clock()
                quiet = not col.watching or self.c.clock()-col.last_ladder >= WATCH_LADDER
                if self.queue and quiet:
                    d, _, source = self.queue.pop(0); col.last_ladder = self.c.clock()
                    self._search(lambda: col.ladder(d, source))
                    return True
        if r['follow'] and col.follow_due(first=False): return True
        return bool(r['watch'] and col.watch_step())

    def run(self, bid, until, *, searches=True):
        """Work until ``until`` (monotonic clock). Stops searching on an EA refusal."""
        self.load_recipe()
        col = self.collector
        col.stats = {}
        error = None
        try:
            while self.c.clock() < until:
                self.c.store.require_supervision()
                if not self.step(searches): break
        except ValueError as e:
            if type(e).__name__ == 'SupervisionLost': raise
            if str(e) == 'service_failed':
                # EA refused a search (429): the usual search pause applies.
                self.c.search_hold_until = self.c.clock()+self.c.config.throttle_pause
                self.c.journal.metric(bid, 'SEARCH_THROTTLED', pause=self.c.config.throttle_pause, source='monitor')
            error = 'ValueError:'+str(e)[:40]
        except Exception as e:
            if type(e).__name__ == 'SupervisionLost': raise
            error = type(e).__name__
        if col.stats or error: self.c.journal.metric(bid, 'MONITOR', error=error, **col.stats)

    def quick(self, bid):
        """One status read inside a trading cycle that had nothing to answer."""
        self.load_recipe()
        try: self.reads()
        except Exception as e:
            if type(e).__name__ == 'SupervisionLost': raise
            self.c.journal.metric(bid, 'MONITOR', error=type(e).__name__)


# Probe spacing while EA denies opening bids: drawn once per block, so the two can be compared.
PROBE_SECONDS = (120., 480.)


def probe_seconds(fast_share=0.5):
    """The fast interval with this probability, so a block's interval stays random but mostly cheap."""
    return PROBE_SECONDS[0] if secrets.randbelow(10**6) < fast_share*10**6 else PROBE_SECONDS[1]
