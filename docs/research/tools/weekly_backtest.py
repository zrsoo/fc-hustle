"""Backtest: buy on the weekend, hold, sell late in the week (2026-12-06). Read-only.
Prices: samples_v1 quote lows (cheapest listing seen), Romania time. Cycles with data:
  C1 buy Sat 21 / Sun 22 Nov -> sell Wed 25 - Fri 27 Nov
  C2 buy Sat 28 / Sun 29 Nov -> sell Wed 2 - Fri 4 Dec   (Fri 4 Dec only 00-06 and 18-24 covered)
Per card: buy price = median low in the buy window (buy-now at the low) or the bid cap
(low*0.95-200, auction win); sell = median low in the sell window, or a target listing that
sells the first time the low reaches it (else sold in the fallback window). 5% tax on sales.
"""
import collections, statistics as st, sys
from datetime import datetime, timezone, timedelta
sys.path.insert(0, 'C:/hustle/fc-hustle/docs/research/tools')
import lockstep as l

RO = timedelta(hours=2)
def T(s): return (datetime.fromisoformat(s)-RO).replace(tzinfo=timezone.utc).timestamp()
q = collections.defaultdict(list)
for d, at, lo in l.md.execute("select definition_id,at,min_price from samples_v1 where source!='final' and min_price>0"):
    q[d].append((at, lo))
for d, v in list(q.items()):
    # each quote is two searches seconds apart; the unfiltered one overstates the low: keep the lower
    v.sort(); m = []
    for t, lo in v:
        if m and t - m[-1][0] <= 10: m[-1] = (m[-1][0], min(m[-1][1], lo))
        else: m.append((t, lo))
    q[d] = m
G = set(l.G)

CYCLES = {
 'C1': dict(buy={'Sat': ('2026-11-21T00', '2026-11-22T00'), 'Sun AM': ('2026-11-22T00', '2026-11-22T12'),
                 'Sun PM': ('2026-11-22T12', '2026-11-23T00'), 'Mon AM': ('2026-11-23T00', '2026-11-23T12')},
            sell={'Wed': ('2026-11-25T00', '2026-11-26T00'), 'Thu': ('2026-11-26T00', '2026-11-27T00'),
                  'Fri AM': ('2026-11-27T00', '2026-11-27T12'), 'Fri 12-18': ('2026-11-27T12', '2026-11-27T18')}),
 'C2': dict(buy={'Sat': ('2026-11-28T00', '2026-11-29T00'), 'Sun AM': ('2026-11-29T00', '2026-11-29T12'),
                 'Sun PM': ('2026-11-29T12', '2026-11-30T00'), 'Mon AM': ('2026-11-30T00', '2026-11-30T12')},
            sell={'Wed': ('2026-12-02T00', '2026-12-03T00'), 'Thu': ('2026-12-03T00', '2026-12-04T00'),
                  'Fri AM': ('2026-12-04T00', '2026-12-04T12'), 'Fri 12-18': ('2026-12-04T12', '2026-12-04T18')}),
}

def window(d, w, need=2):
    a, b = T(w[0]), T(w[1]); x = [lo for t, lo in q[d] if a <= t < b]
    return st.median(x) if len(x) >= need else None

def target_sale(d, start, end, target, fallback):
    """Listing at `target` from `start`: sells when a quote low reaches it; else the fallback price."""
    for t, lo in q[d]:
        if start <= t < end and lo >= target: return target, True
    return fallback, False

def run(cards, buy_w, sell_w, how='bn', target=None):
    out = {}
    for c, cy in CYCLES.items():
        res = []
        for d in cards:
            b = window(d, cy['buy'][buy_w]); s = window(d, cy['sell'][sell_w])
            if not b or not s: continue
            paid = b if how == 'bn' else b*.95-200
            if target:
                sell, hit = target_sale(d, T(cy['buy'][buy_w][1]), T(cy['sell'][sell_w][1]), paid*target, s)
            else:
                sell = s
            res.append(.95*sell/paid-1)
        out[c] = (st.mean(res) if res else None, len(res))
    return out

if __name__ == '__main__':
    sets = {'all cards': list(q), '4k group': sorted(G)}
    for name, cards in sets.items():
        print('== %s: mean return per card after 5%% tax, buy-now at the low  [C1 | C2]' % name)
        print('%-8s' % 'buy\\sell' + ''.join('%22s' % s for s in CYCLES['C1']['sell']))
        for bw in CYCLES['C1']['buy']:
            cells = []
            for sw in CYCLES['C1']['sell']:
                r = run(cards, bw, sw)
                cells.append(' '.join('%+5.1f%%(%2d)' % (100*r[c][0], r[c][1]) if r[c][0] is not None else '    -    ' for c in r))
            print('%-8s' % bw + ''.join('%22s' % x for x in cells))
    print('\n== variants on all cards, buy Sun PM  [C1 | C2]')
    for lab, kw in [('buy-now, sell Fri AM', dict(buy_w='Sun PM', sell_w='Fri AM')),
                    ('bid cap, sell Fri AM', dict(buy_w='Sun PM', sell_w='Fri AM', how='cap')),
                    ('buy-now, target +15% else Fri AM', dict(buy_w='Sun PM', sell_w='Fri AM', target=1.15/.95)),
                    ('buy-now, target +10% else Fri AM', dict(buy_w='Sun PM', sell_w='Fri AM', target=1.10/.95)),
                    ('bid cap, target +15% else Fri AM', dict(buy_w='Sun PM', sell_w='Fri AM', how='cap', target=1.15/.95)),
                    ('bid cap, buy Sat, target +15% else Thu', dict(buy_w='Sat', sell_w='Thu', how='cap', target=1.15/.95)),
                    ('buy-now, buy Sat, sell Thu', dict(buy_w='Sat', sell_w='Thu')),
                    ('bid cap, buy Sat, sell Thu', dict(buy_w='Sat', sell_w='Thu', how='cap')),
                    ('bid cap, buy Sat, target +10% else Thu', dict(buy_w='Sat', sell_w='Thu', how='cap', target=1.10/.95)),
                    ('bid cap, buy Sat, target +20% else Thu', dict(buy_w='Sat', sell_w='Thu', how='cap', target=1.20/.95)),
                    ('bid cap, buy Sun PM, target +15% else Thu', dict(buy_w='Sun PM', sell_w='Thu', how='cap', target=1.15/.95))]:
        r = run(list(q), **kw)
        print('%-42s ' % lab + ' | '.join('%+5.1f%% (%d cards)' % (100*r[c][0], r[c][1]) if r[c][0] is not None else '-' for c in r))
