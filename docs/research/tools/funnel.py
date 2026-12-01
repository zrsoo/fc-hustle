"""Where the live test's time, bids and coins went since 02:09. Read-only."""
import sqlite3,json,collections,datetime as dt
B='file:C:/hustle/fc-hustle/private-captures/controller-v1/'
d=sqlite3.connect(B+'controller.sqlite?mode=ro',uri=True)
P=lambda s:dt.datetime.fromisoformat(s.replace('Z','+00:00'))
T0=P('2026-12-01T00:08:40Z'); now=dt.datetime.now(dt.timezone.utc)
M=[(k,json.loads(b)) for k,b in d.execute("select kind,body from c4_metrics where seq>(select max(seq)-20000 from c4_metrics) order by seq")]
M=[(k,v) for k,v in M if v.get('at') and P(v['at'])>=T0]
tot=(now-T0).total_seconds()
# time budget: gap between consecutive metrics attributed to the state that ends it
acc=collections.Counter(); prev=T0
for k,v in M:
    t=P(v['at']); g=min((t-prev).total_seconds(),120); prev=t
    s={'ACQUISITION_HOLD':'hold (denial/coins)','BALANCE_READ':'hold (denial/coins)','ACQUISITION':'acquiring','CYCLE':'fighting','HOLD':'fighting','MAINTENANCE_PASS':'maintenance'}.get(k,'other'); acc[s]+=g
print('time min',{k:round(v/60) for k,v in acc.items()},'total',round(tot/60),'uncounted (restarts) ',round((tot-sum(acc.values()))/60))
I=[v for k,v in M if k=='BID' and v['bid_kind']=='initial']; print('opening bids',len(I),collections.Counter(v['outcome'] for v in I))
A=[v for k,v in M if k=='ACQUISITION']; print('rounds',len(A),'attempted',sum(a['attempted'] or 0 for a in A))
# war effort: requests per auction we took part in
Z=[v for k,v in M if k=='AUCTION_CLOSED']; R=collections.Counter(v['target']['trade_id'] for k,v in M if k=='BID' and v['bid_kind']=='rebid')
print('closed',len(Z),'rebids per closed auction',[R[z['target']['trade_id']] for z in Z][:40])
for z in Z: pass
print('finals/low of losses by arm',{a:sorted(round(z['final_price']/z['resale_price'],2) for z in Z if z.get('arm')==a and z['outcome']!='WON') for a in(.5,.65,.8)})
print('our last bid/low where we were priced out',sorted(round((z['our_last_bid'] or 0)/z['resale_price'],2) for z in Z)[:40])
