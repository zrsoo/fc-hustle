from an import *
def low(d,t):
    v=[x for x in LD[d] if t-86400<=x[0]<=t]; return v[-1][1] if v else None
g=collections.defaultdict(list)
for d,s,e,fb in m.execute("select definition_id,seen_at,expires_at,final_bid from followed_v1 where source='discovery' and status='sold' and final_bid is not null and seen_at>=?",(TS(2026,11,28,18),)):
    l=low(d,s)
    if l: g[int(e//3600)].append((fb<.5*l,l,d))
for d0 in (28,29,30):
  for hh in (20,21,22,23,24):
    k=int(TS(2026,11,d0,hh if hh<24 else 0)//3600)+(24 if hh==24 else 0); v=g.get(k,[])
    print(d0,'%02d:00'%(hh%24),len(v),'%.0f%%'%(100*sum(x[0] for x in v)/len(v)) if v else '', 'med low',q([x[1] for x in v],.5))
# capacity: auctions below .5 at first read per hour, and value
S=[a for a in U if (a['p'][0][2] or 0)<.5*a['low']]; H=(NOW-S1)/3600
print('per hour',len(S)/H,'hours',H)
# answered-chain: from first read <.5: each step survival; price at which bidding stops: distribution of finals
for lo in (0,.1,.2,.3,.4): print(lo,sum(lo<=a['final']/a['low']<lo+.1 for a in S))
