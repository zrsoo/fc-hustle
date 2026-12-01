from an import *
X=[a for a in A if a['o']=='closed']
fin=lambda a:a['f'][2] or a['p'][-1][2] or 0
sh=lambda S,k=.5:sum(fin(a)<k*a['low'] for a in S)/len(S)
for h in(1,2):
    S=[a for a in X if a['half']==h]; print('half',h,'ALL closed',len(S),'below .5: %.1f%% CI'%(100*sh(S)),[round(100*x,1) for x in cl(S,sh,500)])
print('by hour (all closed):')
for hr in sorted({int((a['s']-TS(2026,11,30,20,0))//3600) for a in X}):
    S=[a for a in X if int((a['s']-TS(2026,11,30,20,0))//3600)==hr]; print('  %02d:00 n %d below .5 %.0f%% cards %d med low %d'%((20+hr)%24,len(S),100*sh(S),len({a['d'] for a in S}),q([a['low'] for a in S],.5)))
print('by low price:')
for lo,hi in((0,3000),(3000,6000),(6000,10000),(10000,20000),(20000,1e9)):
    for h in(1,2):
        S=[a for a in X if a['half']==h and lo<=a['low']<hi]
        if S: print('  ',lo,hi,'half',h,len(S),'%.0f%%'%(100*sh(S)),'median final/low %.2f'%q([fin(a)/a['low'] for a in S],.5))
# recheck low
def near(d,t,mode):
    v=LD[d]; i=bisect.bisect_right([x[0] for x in v],t)
    c=[]
    if i and mode in('before','near'): c.append((t-v[i-1][0],v[i-1][1]))
    if i<len(v) and mode in('after','near'): c.append((v[i][0]-t,v[i][1]))
    return min(c) if c else None
print('age of low used (h)',[round(q([near(a['d'],a['s'],'before')[0]/3600 for a in X if near(a['d'],a['s'],'before')],f),1) for f in(.1,.5,.9)])
for h in(1,2):
  for mode,g in(('after',7200),('near',1800),('near',3600)):
    Y=[(a,near(a['d'],a['s'],mode)) for a in X if a['half']==h]; Y=[(a,r[1]) for a,r in Y if r and r[0]<=g]
    if len(Y)<5: continue
    print('half',h,mode,g//60,'min: n',len(Y),'cards',len({a['d'] for a,_ in Y}),'new/used low q',['%.2f'%q([l/a['low'] for a,l in Y],f) for f in(.1,.25,.5,.75,.9)],'below .5 used: %.1f%% recheck: %.1f%%'%(100*sum(fin(a)<.5*a['low'] for a,_ in Y)/len(Y),100*sum(fin(a)<.5*l for a,l in Y)/len(Y)))
# does our R share and unwatched follow agree: all discovery follows in the window incl those not watched
rows=m.execute("select definition_id,seen_at,expires_at,final_bid,current_bid,buy_now,trade_id from followed_v1 where source='discovery' and status='sold' and seen_at>=?",(TS(2026,11,30,20,35),)).fetchall()
W={a['t'] for a in A}; n=[0,0];w=[0,0]
for d,s,e,fb,cb,bn,t in rows:
    r=near(d,s,'before')
    if not r or r[0]>86400 or not fb: continue
    i=t in W; n[i]+=1; w[i]+=fb<.5*r[1]
print('all discovery sold follows: not watched',n[0],'below .5 %.1f%%'%(100*w[0]/n[0]),'watched',n[1],'%.1f%%'%(100*w[1]/n[1]),'combined %.1f%%'%(100*sum(w)/sum(n)))
# unseen ones
O=[a for a in X if a['half']==2 and len(a['p'])<2]
print('one-reading half2: bid at discovery==final',sum((a['f'][5] or 0)==a['f'][2] for a in O),len(O),'; seconds discovery expiry minus first read',[round(q([a['f'][3]-a['s'] for a in O],f)) for f in(.1,.5,.9)])
print('first read price vs discovery price ratio',[round(q([(a['p'][0][2] or 0)/a['f'][5] for a in A if a['p'] and a['f'][5]],f),2) for f in(.25,.5,.75,.9)])
# winners' price / bidders model
for x,S in (('first<.5',[a for a in U if (a['p'][0][2] or 0)<.5*a['low']]),('first<.2',[a for a in U if (a['p'][0][2] or 0)<.2*a['low']])):
    for c in(.3,.4,.5):
        s=sum(a['final']<c*a['low'] for a in S)/len(S)
        out=[]
        for nb in(2,3,5):
            lo,hi=0,1
            for _ in range(60):
                g=(lo+hi)/2
                if g**nb+nb*(1-g)*g**(nb-1)<s: lo=g
                else: hi=g
            out.append('%d bidders %.0f%%'%(nb,100*g**nb))
        lo,hi=0,50
        for _ in range(80):
            L=(lo+hi)/2
            if math.exp(-L)*(1+L)>s: lo=L
            else: hi=L
        print(x,'cap',c,'n',len(S),'closed below %.0f%%'%(100*s),'implied share where the top rival also stops below:',out,'many %.0f%%'%(100*math.exp(-L)))
# repeats of the same price in same card: winners across auctions
lowwin=[a for a in U if a['final']<.5*a['low']]
c=collections.Counter(a['d'] for a in lowwin); print('cards with low finishes',len(c),c.most_common(6))
tl=lambda e:e[3]-(e[4]-29.5)
for nm,S in(('low finish',lowwin),('finish .85+',[a for a in U if a['final']>=.85*a['low']])):
    v=[tl(a['ev'][-1]) for a in S if a['ev']]; print(nm,len(S),'with a seen winning bid',len(v),'winning bid at <6 s left %.0f%%, first 6 s %.0f%%'%(100*sum(x<6 for x in v)/len(v),100*sum(x>=23.5 for x in v)/len(v)),'events per auction median',q([len(a['ev']) for a in S],.5))
# low finish final prices
print('low finish: final median',q([a['final'] for a in lowwin],.5),'low median',q([a['low'] for a in lowwin],.5),'profit at .95*low-final median',q([.95*a['low']-a['final'] for a in lowwin],.5))
# bids quiet until when: bid count while <.5
print('rise per reply in steps <.5',collections.Counter(min(5,round((e[2]-e[1])/(50 if e[1]<1000 else 100 if e[1]<10000 else 250))) for a in U for e in a['ev'] if e[1]<.5*a['low']))
# old own bids: list price reached
