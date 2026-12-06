"""Weekly shape of prices (2026-12-06). Read-only, samples_v1 quote lows, Romania time.
A) The ~4k group's median low per day and 6-hour block, one column per week.
B) All cards: each quote low divided by that card's median low over the 7 days centred on it
   (removes each card's level and the slow trend), then the median by weekday and 6-hour block.
"""
import bisect, collections, statistics as st, sys
from datetime import datetime, timezone, timedelta
sys.path.insert(0, 'C:/hustle/fc-hustle/docs/research/tools')
import lockstep as l

RO = timedelta(hours=2)
G = set(l.G)
q = collections.defaultdict(list)
for d, at, lo in l.md.execute("select definition_id,at,min_price from samples_v1 where source!='final' and min_price>0"):
    q[d].append((at, lo))
DAYS = 'Mon Tue Wed Thu Fri Sat Sun'.split()

# A) group table
A = collections.defaultdict(list)
for d in G:
    for at, lo in q[d]:
        t = datetime.fromtimestamp(at, timezone.utc)+RO
        week = (t - timedelta(days=t.weekday())).date()
        A[(week, t.weekday(), t.hour//6)].append(lo)
weeks = sorted({k[0] for k in A})
print('A) 4k group, median quote low (Romania time); weeks start Monday')
print('%-12s' % '' + ''.join('%12s' % w.strftime('wk %d %b') for w in weeks))
for wd in range(7):
    for b in range(4):
        cells = [A.get((w, wd, b)) for w in weeks]
        print('%-12s' % ('%s %02d-%02d' % (DAYS[wd], 6*b, 6*b+6)) + ''.join('%12s' % (int(st.median(c)) if c and len(c) >= 3 else '-') for c in cells))

# B) all cards, relative to the centred 7-day median
B = collections.defaultdict(list)
for d, v in q.items():
    v.sort(); ts = [a for a, _ in v]
    for at, lo in v:
        i, j = bisect.bisect_left(ts, at-3.5*86400), bisect.bisect_right(ts, at+3.5*86400)
        if j-i < 20: continue
        t = datetime.fromtimestamp(at, timezone.utc)+RO
        B[(t.weekday(), t.hour//6)].append(lo/st.median(x for _, x in v[i:j]))
print('\nB) all cards: quote low / that card\'s 7-day median, by weekday and block (median, quotes)')
for wd in range(7):
    print('%s  ' % DAYS[wd] + '  '.join('%02d-%02d %s' % (6*b, 6*b+6, '%.2f (%4d)' % (st.median(B[(wd, b)]), len(B[(wd, b)])) if len(B[(wd, b)]) >= 30 else '   -       ') for b in range(4)))
