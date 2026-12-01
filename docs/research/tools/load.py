import sys; sys.path.insert(0,'C:/hustle/fc-hustle/private-captures/controller-v1/market-research-2026-11-30')
import sqlite3,collections,statistics as st,datetime as dt,random,bisect,math
B='file:C:/hustle/fc-hustle/private-captures/controller-v1/'
m=sqlite3.connect(B+'market-data.sqlite3?mode=ro',uri=True)
TS=lambda *a:dt.datetime(*a).timestamp()
S1=TS(2026,11,30,22,6)
NOW=dt.datetime.now().timestamp()
LD=collections.defaultdict(list)
for d,at,l,n5 in m.execute('select definition_id,at,coalesce(settled_low,true_low),n5 from ladder_v1 where coalesce(settled_low,true_low) is not null order by at'): LD[d].append((at,l,n5))
A=[]
for t,i,d,s,fb,low,sb,bn,o in m.execute('select * from watched_v1 order by start_at').fetchall():
    p=m.execute('select at,expires,current_bid,bid_state,trade_state from watch_v1 where trade_id=? order by at',(t,)).fetchall()
    f=m.execute('select status,final_state,final_bid,expires_at,buy_now,current_bid,checked_at,seen_at from followed_v1 where trade_id=?',(t,)).fetchone()
    A.append(dict(t=t,d=d,s=s,fb=fb,low=low,sb=sb,bn=bn,o=o,p=p,f=f,half=1 if s<S1 else 2))
