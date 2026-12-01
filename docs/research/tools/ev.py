from load import *
def q(v,f): v=sorted(v); return v[min(len(v)-1,int(f*len(v)))] if v else float('nan')
for a in A:
    p=a['p']; a['ok']=False
    if a['o']!='closed' or len(p)<2: continue
    end=p[-1][0]
    a['mg']=max([y[0]-x[0] for x,y in zip(p,p[1:]) if y[0]>=end-60] or [0])
    a['ok']=a['mg']<=15
    a['final']=p[-1][2] or 0
    # bid events: (time read, prev bid, new bid, prev end est, new end est, prev read time, prev expires)
    ev=[]
    for x,y in zip(p,p[1:]):
        if y[2]!=x[2] and (y[2] or 0)>(x[2] or 0): ev.append((y[0],x[2] or 0,y[2],x[0]+x[1],y[0]+y[1],x[0],x[1],y[1]))
    a['ev']=ev
C=[a for a in A if a['ok']]
