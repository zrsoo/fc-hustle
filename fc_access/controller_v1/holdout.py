"""Read-only control group for the step-up test: the auctions a round found and did not
bid on, followed with trade status reads until they end. Never a search or a bid.

Groups: 'holdout' (left out by the round's random order alone), 'coins' (its cap was not
affordable), 'denied' (EA refused the opening bid; nothing was placed). Compared with
the auctions we bid on, they show what the same auctions do without us.
"""
BATCH = 10
# A bidding war moves an auction's end; it is read again this long after, up to CHECKS times.
RECHECK = 20.0
CHECKS = 60
GRACE = 5.0
SCHEMA = '''
CREATE TABLE IF NOT EXISTS holdout_v1(trade_id TEXT PRIMARY KEY, item_id TEXT NOT NULL, definition_id INTEGER NOT NULL,
    batch_id TEXT NOT NULL, grp TEXT NOT NULL, arm REAL, cap INTEGER NOT NULL, low INTEGER NOT NULL, price INTEGER NOT NULL,
    seen_at REAL NOT NULL, expires_at REAL NOT NULL, status TEXT NOT NULL, final_bid INTEGER, final_state TEXT,
    checked_at REAL, checks INTEGER NOT NULL DEFAULT 0, single INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS holdout_v1_due ON holdout_v1(status, expires_at);
'''


class Holdout:
    def __init__(self, controller):
        self.c = controller
        self.db = controller.market_data.db
        self.db.executescript(SCHEMA)
        # A new worker may run on a reloaded page, which knows none of these trades.
        with self.db: self.db.execute("UPDATE holdout_v1 SET status='lost' WHERE status='open'")

    def now(self):
        return self.c.now().timestamp()

    def add(self, batch_id, group, candidates):
        at = self.now()
        with self.db:
            for c in candidates:
                t = c['target']
                self.db.execute('''INSERT OR IGNORE INTO holdout_v1(trade_id,item_id,definition_id,batch_id,grp,arm,cap,low,price,
                    seen_at,expires_at,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,'open')''',
                    (t['trade_id'], t['item_id'], t['definition_id'], batch_id, group, c.get('arm'), c['cap'], c['resale_price'],
                     c['minimum'], at, at+max(0, c['row']['expires'])))

    def step(self):
        """One status read of auctions that should have ended. True if it read."""
        now = self.now()
        rows = self.db.execute("SELECT trade_id,item_id,definition_id,checks,single FROM holdout_v1 WHERE status='open' "
                               "AND expires_at+?<=? ORDER BY expires_at LIMIT ?", (GRACE, now, BATCH)).fetchall()
        if not rows: return False
        if any(r[4] for r in rows): rows = [next(r for r in rows if r[4])]
        targets = [dict(trade_id=r[0], item_id=r[1], definition_id=r[2]) for r in rows]
        self.c.store.require_supervision()
        try:
            v = self.c.adapter.status_batch(self.c.ids(), targets)
            ok = v['success']
        except Exception as error:
            if type(error).__name__ == 'SupervisionLost': raise
            v, ok = None, False
        with self.db:
            if not ok:
                # One trade the page no longer knows fails the whole read: read singly, then give up on it.
                for r in rows:
                    self.db.execute('UPDATE holdout_v1 SET single=1,status=?,checked_at=? WHERE trade_id=?',
                                    ('lost' if r[4] or len(rows) == 1 else 'open', now, r[0]))
                return True
            seen = {r['trade_id']: r for r in v['auctions']}
            for r in rows:
                t, checks = r[0], r[3]
                a = seen.get(t)
                if a is None: self._end(t, 'missing', None, None, now)
                elif a['trade_state'] in ('closed', 'expired'):
                    sold = a['trade_state'] == 'closed' and (a.get('current_bid') or 0) > 0
                    self._end(t, 'sold' if sold else 'expired', a.get('current_bid'), a['trade_state'], now)
                elif checks+1 >= CHECKS: self._end(t, 'stale', None, None, now)
                else:
                    left = a.get('expires') if (a.get('expires') or 0) > 0 else RECHECK
                    self.db.execute('UPDATE holdout_v1 SET expires_at=?,checked_at=?,checks=checks+1,single=0 WHERE trade_id=?',
                                    (now+min(max(left, 10), 60), now, t))
        return True

    def _end(self, trade_id, status, bid, state, now):
        self.db.execute('UPDATE holdout_v1 SET status=?,final_bid=?,final_state=?,checked_at=?,checks=checks+1 WHERE trade_id=?',
                        (status, bid, state, now, trade_id))
