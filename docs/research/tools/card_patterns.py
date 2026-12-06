"""Card patterns (2026-12-06): which cards trade quicker, and why their lows swing.

Read-only over private-captures/controller-v1 (controller.sqlite, market-data.sqlite3).
1. Market buys per card (listings_v1, since 2026-12-05 03:34): an active listing cannot be
   withdrawn, so a listing that vanishes before its expiry was bought. Pages come back
   soonest-ending first (21 rows at most); a vanished listing counts only when a later
   uncapped page of the same card reaches past its remaining time.
   UNRELIABLE (2026-12-06): nearly every card came out at 0; full pages hide most listings,
   so vanished listings cannot be seen this way. Kept for the record; do not use its counts.
2. Our own sales per card (controller c4_work): list -> sale time, price vs our buy-now.
3. Low swings (samples_v1 since Nov 17): quote-to-quote moves of the cheapest listing, and
   the gap between the cheapest and the next cheapest listings on the same page.
Prints tables; writes nothing.
"""
import collections, json, sqlite3, statistics as st, sys
from datetime import datetime, timezone

BASE = 'C:/hustle/fc-hustle/private-captures/controller-v1'
md = sqlite3.connect(f'file:{BASE}/market-data.sqlite3?mode=ro', uri=True)
cd = sqlite3.connect(f'file:{BASE}/controller.sqlite?mode=ro', uri=True)


def med(v): return st.median(v) if v else None
def q(v, p): v = sorted(v); return v[min(len(v)-1, int(p*len(v)))] if v else None


# ---------- 1. market buys from vanished listings ----------
pages = collections.defaultdict(list)          # (card, at) -> rows
for d, at, mb, tid, bn, sb, cb, ex in md.execute(
        'select definition_id,at,max_buy,trade_id,buy_now,starting_bid,current_bid,expires from listings_v1'):
    pages[(d, at)].append(dict(cap=mb, tid=tid, bn=bn, sb=sb, cb=cb, ex=ex))
by_card = collections.defaultdict(list)
for (d, at), rows in pages.items():
    if rows[0]['cap'] is None:                 # uncapped pages only: same query each time
        by_card[d].append((at, rows))
market = {}
for d, seq in by_card.items():
    seq.sort()
    bought, hours, lows, vanished_rank = [], 0.0, [], []
    for (t1, p1), (t2, p2) in zip(seq, seq[1:]):
        gap = t2 - t1
        if not 60 <= gap <= 3600: continue
        hours += gap/3600
        seen2 = {r['tid'] for r in p2}
        reach = max(r['ex'] for r in p2) if len(p2) >= 21 else float('inf')
        low1 = min(r['bn'] for r in p1)
        lows.append(low1)
        ranked = sorted(p1, key=lambda r: r['bn'])
        for r in p1:
            left = r['ex'] - gap
            if r['tid'] in seen2 or left <= 30 or left > reach: continue
            bought.append(r['bn']); vanished_rank.append([x['tid'] for x in ranked].index(r['tid']))
    if hours >= 2:
        market[d] = dict(hours=hours, buys=len(bought), rate=len(bought)/hours, low=med(lows),
                         rank0=sum(1 for x in vanished_rank if x == 0), prem=med([b/l for b in bought for l in [med(lows)]]) if bought else None)

# ---------- 2. our own sales ----------
listed, sold = {}, {}
for b, r, state, at in cd.execute("select body,before_read,state,at from c4_work where json_extract(body,'$.operation') in ('list','clear_sold')"):
    b = json.loads(b)
    if b['operation'] == 'list' and state == 'CONFIRMED':
        p = b['params']; listed[p['item_id']] = (p['definition_id'], p['paid'], p['buy_now_price'], p['starting_bid'], datetime.fromisoformat(at))
    elif b['operation'] == 'clear_sold':
        for row in (json.loads(r).get('result') or {}).get('auctions') or []:
            if row.get('trade_state') == 'closed' and row.get('current_bid', 0) > 0:
                sold.setdefault(row['item']['item_id'], (row['current_bid'], datetime.fromisoformat(at)))
ours = collections.defaultdict(lambda: dict(n=0, sold=0, hours=[], at_bin=0, profit=0, open_hours=[]))
now = datetime.now(timezone.utc)
for i, (d, paid, bn, sb, at) in listed.items():
    o = ours[d]; o['n'] += 1
    if i in sold:
        price, when = sold[i]; o['sold'] += 1; o['hours'].append((when-at).total_seconds()/3600)
        o['at_bin'] += price >= bn; o['profit'] += int(.95*price)-paid
    else:
        o['open_hours'].append((now-at).total_seconds()/3600)

# ---------- 3. low swings ----------
samples = collections.defaultdict(list)
for d, at, lo, n in md.execute("select definition_id,at,min_price,n from samples_v1 where source!='final' and min_price is not null order by at"):
    samples[d].append((at, lo, n))
swing = {}
for d, s in samples.items():
    moves = [abs(b[1]-a[1])/a[1] for a, b in zip(s, s[1:]) if 0 < b[0]-a[0] <= 3600]
    lows = [x[1] for x in s]
    if len(lows) >= 20:
        swing[d] = dict(n=len(lows), low=med(lows), p10=q(lows, .1), p90=q(lows, .9),
                        move=med(moves), big=sum(m >= .15 for m in moves)/max(1, len(moves)))
# bottom of the page: cheapest vs 2nd/5th cheapest buy-now on uncapped pages
gaps = collections.defaultdict(list)
for d, seq in by_card.items():
    for at, rows in seq:
        b = sorted(r['bn'] for r in rows)
        if len(b) >= 5: gaps[d].append((b[1]/b[0]-1, b[4]/b[0]-1, b[0], b[1], b[4]))

if __name__ == '__main__':
    print('== market buys (vanished listings, Dec 5-6) and our own results, by card')
    print('%-9s %6s %5s %6s %7s %6s | %4s %4s %7s %6s %7s' % ('card', 'low', 'hrs', 'buys', 'buys/h', 'cheap%', 'ours', 'sold', 'med h', 'atBIN', 'open h'))
    rows = sorted(market.items(), key=lambda kv: -kv[1]['rate'])
    for d, m in rows:
        o = ours.get(d) or dict(n=0, sold=0, hours=[], at_bin=0, open_hours=[])
        print('%-9d %6d %5.0f %6d %7.2f %5.0f%% | %4d %4d %7s %6s %7s' % (
            d, m['low'] or 0, m['hours'], m['buys'], m['rate'], 100*m['rank0']/max(1, m['buys']),
            o['n'], o['sold'], '%.1f' % med(o['hours']) if o['hours'] else '-', o['at_bin'] if o['sold'] else '-',
            '%.0f' % med(o['open_hours']) if o['open_hours'] else '-'))
    print('\n== our sales overall: listed', sum(o['n'] for o in ours.values()), 'sold', sum(o['sold'] for o in ours.values()),
          'median hours to sell', round(med([h for o in ours.values() for h in o['hours']]), 1),
          'p90', round(q([h for o in ours.values() for h in o['hours']], .9), 1))
    print('\n== low swings (samples since Nov 17): quote-to-quote move within 1 h, share of moves >= 15%, and the page bottom')
    print('%-9s %5s %6s %6s %6s %6s %6s | %8s %8s %s' % ('card', 'quotes', 'low', 'p10', 'p90', 'move', 'big', '2nd/1st', '5th/1st', 'example (1st,2nd,5th)'))
    for d, s in sorted(swing.items(), key=lambda kv: -kv[1]['big'])[:40]:
        g = gaps.get(d) or []
        ex = max(g, key=lambda x: x[0]) if g else None
        print('%-9d %5d %6d %6d %6d %5.1f%% %5.0f%% | %7.1f%% %7.1f%% %s' % (
            d, s['n'], s['low'], s['p10'], s['p90'], 100*s['move'], 100*s['big'],
            100*med([x[0] for x in g]) if g else -1, 100*med([x[1] for x in g]) if g else -1, ex[2:] if ex else ''))
