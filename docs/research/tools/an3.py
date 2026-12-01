from an import *
X=[a for a in A if a['o']=='closed' and a['p']]
print('seen->first read s',[round(q([a['p'][0][0]-a['f'][7] for a in X],f)) for f in(.1,.5,.9)],'left at seen',[round(q([a['f'][3]-a['f'][7] for a in X],f)) for f in(.1,.5,.9)])
for lo,hi in((0,15),(15,30),(30,60),(60,150),(150,900)):
    S=[a for a in X if a['half']==2 and lo<=a['p'][0][0]-a['f'][7]<hi]
    if S: print('gap',lo,hi,len(S),'first read/discovery',['%.2f'%q([(a['p'][0][2] or 0)/max(a['f'][5] or a['sb'] or 1,1) for a in S],f) for f in(.1,.5,.9)],'same price %.0f%%'%(100*sum(a['p'][0][2]==a['f'][5] for a in S)/len(S)),'real end minus stated',[round(q([a['p'][0][0]+a['p'][0][1]-a['f'][3] for a in S],f)) for f in(.1,.5,.9)])
print('no bid at first read',sum(not a['p'][0][2] for a in X),'fb none/0',sum(not a['fb'] for a in X))
print('expired',[ (a['low'],a['sb'],a['f'][:3],len(a['p'])) for a in A if a['o']=='expired'])
# unwatched by discovery bid
def low(d,t):
    v=[x for x in LD[d] if t-86400<=x[0]<=t]; return v[-1][1] if v else None
W={a['t'] for a in A}; g=collections.defaultdict(lambda:[0,0])
for d,s,e,fb,cb,sb,t in m.execute("select definition_id,seen_at,expires_at,final_bid,current_bid,starting_bid,trade_id from followed_v1 where source='discovery' and status='sold' and seen_at>=?",(S1,)):
    l=low(d,s)
    if not l: g['no low',0][0]+=1; continue
    r=(cb or sb or 0)/l; b=min((x for x in(.15,.35,.5,.7,1,9) if r<x),default=9)
    k=('watched' if t in W else 'not',b); g[k][0]+=1; g[k][1]+=fb<.5*l
for k in sorted(g): print(k,g[k],'%.0f%%'%(100*g[k][1]/g[k][0]))
# same-state view: standing price <.5, at first read vs time-left: the one-reading low ones
print('zero-event auctions half2 low finish: expires at first read',collections.Counter(int(a['p'][0][1]//5*5) for a in U if not a['ev'] and a['final']<.5*a['low']))
# gap-merging: expires<=0 active duration (processing)
z=[a['p'][-1][0]-min(x[0] for x in a['p'] if x[1]<=0) for a in U if any(x[1]<=0 and x[4]=='active' for x in a['p'])]
print('processing wait after 0',[round(q(z,f)) for f in(.5,.9)])
# concurrency of cheap cards: price ladder: first bid that reaches/last price vs known 'ask' jumps
J=[(p/a['low']) for a,f,p,e,nx in standing(U) if e and e[1]<.5*a['low'] and e[2]-e[1]>.2*a['low']]
print('jump landing <.6/.6-.8/.8+',sum(x<.6 for x in J),sum(.6<=x<.8 for x in J),sum(x>=.8 for x in J)); 
nj=[nx for a,f,p,e,nx in standing(U) if e and e[1]<.5*a['low'] and e[2]-e[1]>.2*a['low']]
print('jumps left unanswered',sum(x is None for x in nj),len(nj))
# time without jump: auctions below .5 at first read: share ever jumped
S=[a for a in U if (a['p'][0][2] or 0)<.5*a['low']]
print('first<.5 n',len(S),'ended <.5',sum(a['final']<.5*a['low'] for a in S),'ended >=.85',sum(a['final']>=.85*a['low'] for a in S),'bids seen/auction median',q([len(a['ev']) for a in S],.5))
