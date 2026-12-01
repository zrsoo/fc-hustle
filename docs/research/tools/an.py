from ev import *
random.seed(1)
U=[a for a in C if a['half']==2]; U1=[a for a in C if a['half']==1]
def cl(S,f,n=1000):  # cluster bootstrap by card; f maps list of auctions -> number
    g=collections.defaultdict(list)
    for a in S: g[a['d']].append(a)
    k=list(g); r=[]
    for _ in range(n):
        s=[a for d in random.choices(k,k=len(k)) for a in g[d]]
        try: r.append(f(s))
        except ZeroDivisionError: pass
    return q(r,.025),q(r,.975)
bands=[(0,.15),(.15,.2),(.2,.3),(.3,.5),(.5,.7),(.7,.8),(.8,.85),(.85,.9),(.9,.95),(.95,1),(1,9)]
def standing(S):
    # every standing price state: initial + after each event; answered?
    for a in S:
        st=[(a['p'][0][2] or 0,None)]+[(e[2],e) for e in a['ev']]
        for i,(p,e) in enumerate(st): yield a,p/a['low'],p,e,(st[i+1] if i+1<len(st) else None)
def ans(S,lo,hi,first=True,sel=None):
    n=k=0
    for a,f,p,e,nx in standing(S):
        if e is None and not first: continue
        if lo<=f<hi and (sel is None or sel(e)): n+=1; k+=nx is None
    return n,k
if __name__=='__main__':
    print('cards',len({a['d'] for a in U}),'auctions',len(U))
    print('P(a bid that lands is never answered) by price/low; half2')
    for lo,hi in bands:
        n,k=ans(U,lo,hi,False)
        if n>=10:
            ci=cl(U,lambda s:(lambda r:r[1]/r[0])(ans(s,lo,hi,False)),400)
            n1,k1=ans(U1,lo,hi,False)
            print('%.2f-%.2f bids %4d unanswered %3d = %.0f%% (CI %.0f-%.0f)  half1 %d/%d'%(lo,hi,n,k,100*k/n,100*ci[0],100*ci[1],k1,n1))
    print('split by how the bid landed (time left): late <6 s vs early >=20 s left, below .5')
    tl=lambda e:e[3]-(e[4]-29.5)
    for nm,c in(('late <6',lambda e:e and tl(e)<6),('mid',lambda e:e and 6<=tl(e)<20),('fast >=20',lambda e:e and tl(e)>=20)):
        for lo,hi in((0,.2),(.2,.5),(.5,.85)):
            n,k=ans(U,lo,hi,False,c); print('  ',nm,lo,hi,n,k,'%.0f%%'%(100*k/max(n,1)))
    print('final below half: ', sum(a['final']<.5*a['low'] for a in U),len(U))
    print('time from bid to next bid (s), standing<.5:',[round(q([nx[1][0]-e[0] for a,f,p,e,nx in standing(U) if e and nx and f<.5],x),1) for x in(.1,.25,.5,.75,.9)])
    for lo,hi in((0,.2),(.2,.5),(.5,.85),(.85,1.2)):
        v=[tl(nx[1]) for a,f,p,e,nx in standing(U) if nx and lo<=f<hi]
        print('reply timing',lo,hi,len(v),'at <6 s left %.0f%%  within 6 s of the bid (>=23.5 left) %.0f%%'%(100*sum(x<6 for x in v)/len(v),100*sum(x>=23.5 for x in v)/len(v)))
    print('\nhazard: low standing price (<.5) and T s left without a bid -> P(never answered)')
    for lo,hi in((0,.2),(.2,.5),(0,.5),(.5,.85),(.85,1.2)):
        o=[]
        for T in(28,20,15,10,7,5,4,3,2,1):
            n=k=0
            for a,f,p,e,nx in standing(U):
                if not(lo<=f<hi): continue
                st=29.5 if e else a['p'][0][1]
                if st<T: continue
                t=tl(nx[1]) if nx else -1
                if t<T: n+=1; k+=nx is None
            o.append('%d:%d/%d=%.0f%%'%(T,k,n,100*k/max(n,1)))
        print(lo,hi,'  '.join(o))
    print('\nwhere the final lands, of auctions with first watched price < x')
    for x in(.15,.2,.35,.5):
        S=[a for a in U if (a['p'][0][2] or 0)<x*a['low']]
        print('first price <%.2f: n %d final/low q10/25/50/75/90'%(x,len(S)),['%.2f'%q([a['final']/a['low'] for a in S],f) for f in(.1,.25,.5,.75,.9)],'below .5: %.0f%%'%(100*sum(a['final']<.5*a['low'] for a in S)/len(S)),'no bid at all after first reading %.0f%%'%(100*sum(not a['ev'] for a in S)/len(S)),'median s watched %.0f'%q([a['p'][-1][0]-a['s'] for a in S],.5))
    print('big jumps: bids that raise by >20% of low, from below .5')
    J=[(a,f,p,e) for a,f,p,e,nx in standing(U) if e and e[1]<.5*a['low'] and e[2]-e[1]>.2*a['low']]
    B=[(a,f,p,e) for a,f,p,e,nx in standing(U) if e and e[1]<.5*a['low']]
    print(len(J),'of',len(B),'land at/low',['%.2f'%q([x[1] for x in J],f) for f in(.1,.5,.9)],'auctions',len({x[0]['t'] for x in J}))
