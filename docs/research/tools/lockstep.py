"""Do the ~4k cards move together every day? (2026-12-06). Read-only.
Group = cards whose Dec 5-6 median low is within 10% of 4,050. For each day: each group card's
median low (samples_v1 quotes; ladders' real low for Nov 22-30 as a check), the group's spread
(card median / group median, min..max), and cards that stray more than 10% from the group that day.
"""
import collections, sqlite3, statistics as st
from datetime import datetime, timezone, timedelta, date

BASE = 'C:/hustle/fc-hustle/private-captures/controller-v1'
md = sqlite3.connect(f'file:{BASE}/market-data.sqlite3?mode=ro', uri=True)
ld = sqlite3.connect(f'file:{BASE}/ladder-repair/ladder-repaired.sqlite3?mode=ro', uri=True)
RO = timedelta(hours=2)
def day(t): return (datetime.fromtimestamp(t, timezone.utc)+RO).date()

def daily(rows, need):
    x = collections.defaultdict(lambda: collections.defaultdict(list))
    for d, at, lo in rows: x[d][day(at)].append(lo)
    return {d: {k: st.median(v) for k, v in dd.items() if len(v) >= need} for d, dd in x.items()}

S = daily(md.execute("select definition_id,at,min_price from samples_v1 where source!='final' and min_price>0"), 4)
R = daily(ld.execute("select definition_id,at,settled_low from ladder where settled_low>0 and status!='low_only'"), 3)
recent = {d: st.median([v for k, v in dd.items() if k >= date(2026, 12, 5)]) for d, dd in S.items() if any(k >= date(2026, 12, 5) for k in dd)}
G = sorted(d for d, m in recent.items() if abs(m/4050-1) <= .10)
others = [d for d in recent if d not in G]

def show(name, D):
    print('== %s: group of %d cards' % (name, len(G)))
    days = sorted({k for d in G for k in D.get(d, {})})
    for k in days:
        v = {d: D[d][k] for d in G if k in D.get(d, {})}
        if len(v) < 5: continue
        g = st.median(v.values()); r = sorted(x/g for x in v.values())
        stray = ['%d:%+.0f%%' % (d, 100*(x/g-1)) for d, x in v.items() if abs(x/g-1) > .10]
        o = [D[d][k] for d in others if k in D.get(d, {})]
        print('%s  group median %6d  n=%2d  cards within %3.0f%%..%+3.0f%% (middle 80%%: %+.0f%%..%+.0f%%)  strays: %s' % (
            k.strftime('%d %b'), g, len(v), 100*(r[0]-1), 100*(r[-1]-1), 100*(r[len(r)//10]-1), 100*(r[-1-len(r)//10]-1), ' '.join(stray) or '-'))

if __name__ == '__main__':
    print('group:', G)
    show('quote lows (samples_v1)', S)
    show('real lows (ladders)', R)
    print('== cards outside the group, Dec 5-6 median low:', sorted((int(m), d) for d, m in recent.items() if d in others))
