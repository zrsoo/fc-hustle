"""Card patterns, part 2 (2026-12-06). Read-only.
a) Auction sell-through per card (followed_v1, Nov 22 - Dec 3): auctions followed to their end,
   share that closed with a bid, final price / page low.
b) Low swings split: day-to-day trend of each card's daily median low vs the swings within a day
   (each quote's low / that card's median low of the same day), and the hour-of-day profile.
c) Depth at the bottom (listings_v1, Dec 5-6): listings within +5% / +10% of the cheapest on an
   uncapped page, and how far the low moves when the cheapest listing is gone.
d) Our sales per card again, restricted to cards still on the transfer list for 'open' age.
"""
import collections, json, sqlite3, statistics as st
from datetime import datetime, timezone, timedelta

BASE = 'C:/hustle/fc-hustle/private-captures/controller-v1'
md = sqlite3.connect(f'file:{BASE}/market-data.sqlite3?mode=ro', uri=True)
cd = sqlite3.connect(f'file:{BASE}/controller.sqlite?mode=ro', uri=True)
RO = timedelta(hours=2)
def med(v): return st.median(v) if v else None
def q(v, p): v = sorted(v); return v[min(len(v)-1, int(p*len(v)))] if v else None

# a) auction sell-through
au = collections.defaultdict(lambda: dict(n=0, closed=0, ratios=[]))
for d, st_, fs, fb, low in md.execute("select definition_id,status,final_state,final_bid,page_low from followed_v1 where final_state is not null"):
    a = au[d]; a['n'] += 1
    if fs == 'closed' and fb:
        a['closed'] += 1
        if low: a['ratios'].append(fb/low)

# b) swings: daily trend vs intraday
s = collections.defaultdict(list)
for d, at, lo in md.execute("select definition_id,at,min_price from samples_v1 where source!='final' and min_price is not null"):
    s[d].append((datetime.fromtimestamp(at, timezone.utc)+RO, lo))
intraday, trend, hours = {}, {}, collections.defaultdict(list)
for d, v in s.items():
    days = collections.defaultdict(list)
    for t, lo in v: days[t.date()].append((t, lo))
    rel, dm = [], []
    for day, xs in sorted(days.items()):
        if len(xs) < 6: continue
        m = med([lo for _, lo in xs]); dm.append((day, m))
        for t, lo in xs:
            rel.append(lo/m); hours[t.hour].append(lo/m)
    if len(rel) >= 30:
        intraday[d] = (q(rel, .1), q(rel, .9), len(rel))
    if len(dm) >= 4:
        trend[d] = dm

# c) depth at the bottom
depth = collections.defaultdict(list)
pages = collections.defaultdict(list)
for d, at, mb, bn in md.execute('select definition_id,at,max_buy,buy_now from listings_v1'):
    if mb is None: pages[(d, at)].append(bn)
for (d, at), b in pages.items():
    b = sorted(x for x in b if x)
    if len(b) < 5: continue
    depth[d].append((sum(x <= b[0]*1.05 for x in b), sum(x <= b[0]*1.10 for x in b), b[1]/b[0]-1, b[0]))

# d) our sales
listed, sold = {}, {}
for b, r, state, at in cd.execute("select body,before_read,state,at from c4_work where json_extract(body,'$.operation') in ('list','clear_sold')"):
    b = json.loads(b)
    if b['operation'] == 'list' and state == 'CONFIRMED':
        p = b['params']; listed[p['item_id']] = (p['definition_id'], p['paid'], p['buy_now_price'], datetime.fromisoformat(at))
    elif b['operation'] == 'clear_sold':
        for row in (json.loads(r).get('result') or {}).get('auctions') or []:
            if row.get('trade_state') == 'closed' and row.get('current_bid', 0) > 0:
                sold.setdefault(row['item']['item_id'], (row['current_bid'], datetime.fromisoformat(at)))
tl = cd.execute("SELECT result FROM c4_commands WHERE state='DONE' AND rowid>(SELECT max(rowid)-3000 FROM c4_commands) AND json_extract(body,'$.operation')='transfer_list' ORDER BY rowid DESC LIMIT 1").fetchone()
on = {r['item']['item_id'] for r in json.loads(tl[0])['result']['auctions']}
ours = collections.defaultdict(lambda: dict(n=0, sold=0, h=[], open=[], bin=[], profit=0))
now = datetime.now(timezone.utc)
for i, (d, paid, bn, at) in listed.items():
    o = ours[d]
    if i in sold:
        o['n'] += 1; o['sold'] += 1; o['h'].append((sold[i][1]-at).total_seconds()/3600); o['profit'] += int(.95*sold[i][0])-paid
    elif i in on:
        o['n'] += 1; o['open'].append((now-at).total_seconds()/3600)
allh = [h for o in ours.values() for h in o['h']]

if __name__ == '__main__':
    print('== OUR SALES by card (sold cards, and cards still listed now)')
    print('overall: %d sold, median %.1f h from listing to sale, p75 %.1f h, p90 %.1f h; %d still listed' % (
        len(allh), med(allh), q(allh, .75), q(allh, .9), sum(len(o['open']) for o in ours.values())))
    print('%-9s %4s %4s %7s %7s %7s %8s | %6s %7s %7s | %6s %6s %6s' % ('card', 'n', 'sold', 'med h', 'max h', 'open h', 'profit',
          'auct', 'closed', 'fin/low', 'in5%', 'in10%', '2nd/1st'))
    for d, o in sorted(ours.items(), key=lambda kv: (-kv[1]['sold'], med(kv[1]['h']) or 99)):
        if not o['n']: continue
        a = au.get(d); dp = depth.get(d) or []
        print('%-9d %4d %4d %7s %7s %7s %8d | %6s %6s %7s | %6s %6s %6s' % (d, o['n'], o['sold'],
              '%.1f' % med(o['h']) if o['h'] else '-', '%.0f' % max(o['h']) if o['h'] else '-',
              ','.join('%.0f' % x for x in sorted(o['open'])) if o['open'] else '-', o['profit'],
              a['n'] if a else '-', '%.0f%%' % (100*a['closed']/a['n']) if a else '-', '%.2f' % med(a['ratios']) if a and a['ratios'] else '-',
              '%.1f' % med([x[0] for x in dp]) if dp else '-', '%.1f' % med([x[1] for x in dp]) if dp else '-',
              '%.1f%%' % (100*med([x[2] for x in dp])) if dp else '-'))
    print('\n== LOW SWINGS within a day (quote low / same-day median low), p10..p90, cards with most quotes')
    for d, (lo, hi, n) in sorted(intraday.items(), key=lambda kv: -kv[1][2])[:25]:
        tr = trend.get(d) or []
        print('%-9d quotes %4d  within-day %3.0f%%..%3.0f%%  daily medians: %s' % (d, n, 100*lo, 100*hi,
              ' '.join('%s:%d' % (day.strftime('%d'), m) for day, m in tr[-10:])))
    print('\n== HOUR OF DAY (Romania): median of quote low / same-day median, all cards')
    for h in range(24):
        v = hours.get(h) or []
        if v: print('%02d  %.3f  (%d quotes, p10 %.2f p90 %.2f)' % (h, med(v), len(v), q(v, .1), q(v, .9)))
    allr = [r for a in au.values() for r in a['ratios']]
    print('\n== AUCTIONS followed: %d, closed with a bid %.0f%%, final/low median %.2f' % (
        sum(a['n'] for a in au.values()), 100*sum(a['closed'] for a in au.values())/max(1, sum(a['n'] for a in au.values())), med(allr)))
