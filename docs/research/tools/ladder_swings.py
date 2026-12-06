"""Price swings from the bulk of the data (2026-12-06). Read-only.
Ladders (ladder-repaired.sqlite3, Nov 22-30, 6.9k): each one reads the first search page (page_low)
and then walks max_buy down to the real cheapest listing (settled_low). Followed auctions
(market-data followed_v1, Nov 22-Dec 6): 83k sold, with the price each one sold for.
1. How far the first page's low sits above the real low.
2. Real-low swings: between ladders of one card under 1 h apart, within a day, day to day.
3. Do cards move together: correlation of each card's daily median with the group's.
4. Sale prices vs the real low of the same card within 30 min: buy-now sales vs auction wins.
"""
import bisect, collections, sqlite3, statistics as st
from datetime import datetime, timezone, timedelta

BASE = 'C:/hustle/fc-hustle/private-captures/controller-v1'
ld = sqlite3.connect(f'file:{BASE}/ladder-repair/ladder-repaired.sqlite3?mode=ro', uri=True)
md = sqlite3.connect(f'file:{BASE}/market-data.sqlite3?mode=ro', uri=True)
RO = timedelta(hours=2)
def q(v, p): v = sorted(v); return v[min(len(v)-1, int(p*len(v)))] if v else None
def ro(t): return datetime.fromtimestamp(t, timezone.utc)+RO

L = collections.defaultdict(list)
for d, at, pl, sl, stt in ld.execute("select definition_id,at,page_low,settled_low,status from ladder where settled_low>0"):
    L[d].append((at, sl, pl, stt))
for v in L.values(): v.sort()

def main():
    ratio = [pl/sl for v in L.values() for _, sl, pl, s in v if pl and s != 'low_only']
    print('1. first page low / real low over %d ladders: median %.2f, p75 %.2f, p90 %.2f; first page was the real low in %.0f%%' % (
        len(ratio), q(ratio, .5), q(ratio, .75), q(ratio, .9), 100*sum(r <= 1.0 for r in ratio)/len(ratio)))

    moves, within, gaps = [], [], []
    daily = collections.defaultdict(dict)
    for d, v in L.items():
        for (a1, l1, *_), (a2, l2, *_) in zip(v, v[1:]):
            if a2-a1 <= 7200: moves.append(abs(l2-l1)/l1)
        days = collections.defaultdict(list)
        for at, sl, *_ in v: days[ro(at).date()].append(sl)
        for day, xs in days.items():
            if len(xs) >= 4:
                m = st.median(xs); daily[d][day] = m
                within += [x/m for x in xs]
    print('2. real low, next ladder of the same card within 2 h (they run ~1-2 h apart): median move %.1f%%, p75 %.1f%%, p90 %.1f%% (%d pairs)' % (
        100*q(moves, .5), 100*q(moves, .75), 100*q(moves, .9), len(moves)))
    print('   real low / that day\'s median: p10 %.2f  p25 %.2f  p75 %.2f  p90 %.2f' % (q(within, .1), q(within, .25), q(within, .75), q(within, .9)))

    # 3. lockstep: each card's daily median vs the median of all cards' day-over-day changes
    chg = collections.defaultdict(list)
    for d, dm in daily.items():
        ds = sorted(dm)
        for a, b in zip(ds, ds[1:]):
            if (b-a).days == 1: chg[b].append((d, dm[b]/dm[a]-1))
    print('3. day-over-day change of each card\'s median real low (all cards): day: median [p10..p90] n')
    for day in sorted(chg):
        x = [c for _, c in chg[day]]
        if len(x) >= 5: print('   %s: %+5.1f%% [%+.0f%%..%+.0f%%] n=%d' % (day, 100*q(x, .5), 100*q(x, .1), 100*q(x, .9), len(x)))

    # 4. sale prices vs the real low at the time
    bn_r, bid_r, ex = [], [], None
    for d, sb, bn, fb, seen, exp in md.execute("select definition_id,starting_bid,buy_now,final_bid,seen_at,expires_at from followed_v1 where final_state='closed' and final_bid>0"):
        v = L.get(d)
        if not v: continue
        i = bisect.bisect_left(v, (exp,))
        near = [v[j] for j in (i-1, i) if 0 <= j < len(v) and abs(v[j][0]-exp) <= 1800]
        if not near: continue
        low = min(near, key=lambda x: abs(x[0]-exp))[1]
        r = fb/low
        (bn_r if fb >= bn else bid_r).append(r)
        if fb < bn and 3500 <= low <= 4500 and r < .6 and ex is None: ex = (d, ro(exp), fb, low, bn)
    print('4. sales with a real low within 30 min of the end: %d bought at buy-now, %d won on a bid' % (len(bn_r), len(bid_r)))
    print('   buy-now sale / real low: p10 %.2f median %.2f p90 %.2f' % (q(bn_r, .1), q(bn_r, .5), q(bn_r, .9)))
    print('   bid win  / real low:    p10 %.2f p25 %.2f median %.2f p75 %.2f p90 %.2f; under 0.7: %.0f%%' % (
        q(bid_r, .1), q(bid_r, .25), q(bid_r, .5), q(bid_r, .75), q(bid_r, .9), 100*sum(r < .7 for r in bid_r)/len(bid_r)))
    if ex: print('   example: card %d, auction ended %s, won at %d; real low then %d; its buy-now was %d' % (ex[0], ex[1].strftime('%d %b %H:%M'), ex[2], ex[3], ex[4]))

if __name__ == '__main__':
    main()
