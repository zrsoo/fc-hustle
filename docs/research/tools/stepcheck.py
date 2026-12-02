"""Step-up test check-in. Read-only."""
import sqlite3,json,collections,time,statistics as st,subprocess,sys,datetime as dt
T0='2026-11-30T23:56:00'
s=json.loads(subprocess.run([sys.executable,'-m','fc_access.controller_v1.local_monitor','status'],cwd='C:/hustle/fc-hustle',capture_output=True,text=True).stdout)
c=s['controller']; print('gen',s['launch']['generation'][:8],'watcher',s['watcher_alive'],s['last_sample']['status'],s['last_sample']['diagnostic'],'healthy',round(s['last_sample']['healthy_seconds']),'incident',s['incident'])
print('phase',c['phase'],c['lifecycle'],c['reason'],'live',c['live_auctions'],'pending',c['pending_wins'],'priced out',c['priced_out']); print('trading',s['trading']['this_run']); print('errors',c.get('errors'))
d=sqlite3.connect('file:C:/hustle/fc-hustle/private-captures/controller-v1/controller.sqlite?mode=ro',uri=True)
M=collections.defaultdict(list)
for seq,k,b in d.execute("select seq,kind,body from c4_metrics where seq>(select max(seq)-60000 from c4_metrics)"):
    v=json.loads(b)
    if v.get('at','')>=T0: M[k].append(v)
print('metrics',{k:len(v) for k,v in M.items()})
B=M['BID']; print('bids',collections.Counter((b['bid_kind'],b['outcome']) for b in B),'errors',collections.Counter((b['reason'],b['native_error']) for b in B if b['outcome']!='ACKNOWLEDGED'))
A=M['ACQUISITION']; print('rounds',len(A),collections.Counter(a['state'] for a in A),'found/eligible/selected/attempted',[sum(a[k] or 0 for a in A) for k in('found','eligible','selected','attempted')],'median s',round(st.median(a['elapsed'] for a in A),1) if A else None)
for a in A[-3:]: print('  ',a['at'][11:19],a['state'],a['found'],a['eligible'],a['selected'],a['attempted'],'miss',a['expiry_misses'],'long',a['long_skips'],'coin',a['coin_skips'],'sp',a['spendable_start'],'el',round(a['elapsed'],1))
print('skips',collections.Counter(x['reason'] for x in M['INITIAL_SKIPPED']),'decision skipped',collections.Counter((x.get('error'),x.get('bid_kind')) for x in M['DECISION_SKIPPED']),'holds',collections.Counter(x['reason'] for x in M['ACQUISITION_HOLD']),'throttled',len(M['SEARCH_THROTTLED']))
Z=M['AUCTION_CLOSED']; print('closed',len(Z))
for arm in(.5,.65,.8,.9):
    z=[x for x in Z if x.get('arm')==arm]; w=[x for x in z if x['outcome']=='WON']
    print('  arm',arm,'closed',len(z),'won',len(w),'spent',sum(x['final_price'] for x in w),'value at low after tax',round(sum(.95*x['resale_price'] for x in w)),'final/low won',[round(x['final_price']/x['resale_price'],2) for x in w],'lost median final/low',round(st.median(x['final_price']/x['resale_price'] for x in z if x['outcome']!='WON'),2) if any(x['outcome']!='WON' for x in z) else None,'lost below cap',sum(x['outcome']!='WON' and x['final_price']<=x['cap'] for x in z))
print('wins',[(x['at'][11:16],x['paid']) for x in M['WIN_VERIFIED']][-10:])
C=M['CYCLE']; print('cycles',len(C),'elapsed p50/p90/max',[round(sorted(x['elapsed'] for x in C)[min(len(C)-1,int(len(C)*f))],1) for f in(.5,.9,1)] if C else None)
b=M['BALANCE_READ']; print('balance',b[-1]['at'][11:19],b[-1]['credits'],b[-1].get('spendable')) if b else None
row=d.execute("select body from c4_policy_batches order by rowid desc limit 1").fetchone(); x=json.loads(row[0]); print('last round credits',x.get('credits'),'spendable',x.get('spendable'),x.get('reason'))
cut=(dt.datetime.now(dt.timezone.utc)-dt.timedelta(hours=1)).isoformat(); n=0
for bb,r in d.execute("select body,result from c4_commands where rowid>(select max(rowid)-2600 from c4_commands)"):
    if '"operation":"search"' in bb and r and (json.loads(r)['freshness'].get('network_at') or '')>=cut: n+=1
print('searches last hour',n,'maintenance',[ (w['at'][11:16],w['wins_before'],w['wins_after'],w['writes'],w['error']) for w in M['MAINTENANCE_PASS'][-4:]],'unknown',collections.Counter(x.get('error') for x in M['MAINTENANCE_UNKNOWN']))
print('work unresolved',d.execute("select json_extract(body,'$.operation'),state,count(*) from c4_work where state!='CONFIRMED' and at>=? group by 1,2",(T0,)).fetchall())

# cycle 1: opening bids by time left when they landed (denied share), all and within rounds with both groups
_d0=[]
for i,k,b in d.execute("select id,kind,body from c4_attempts where rowid>(select max(rowid)-400 from c4_attempts)"):
    m=next((v for v in B if v.get('command_id')==i),None)
    if not m or k!='initial' or not m.get('returned_at') or m['outcome'] not in('ACKNOWLEDGED','DENIED'): continue
    p=json.loads(b)['params']; t=dt.datetime.fromisoformat(m['returned_at']); l=(dt.datetime.fromisoformat(p['deadline'])-t).total_seconds()
    if m['at']<'2026-12-01T00:28:20': continue  # cycle 1 starts at the 02:28 launch (randomised order)
    _d0.append((l,m['outcome']=='DENIED',p['batch_id']))
g=lambda l:'A<60' if l<60 else 'B<180' if l<180 else 'C<600' if l<600 else 'D'
cc=collections.defaultdict(lambda:[0,0])
for l,x,_ in _d0: cc[g(l)][x]+=1
print('cycle1 strata [accepted, denied]',dict(cc),'opening bids',len(_d0))
bb=collections.defaultdict(lambda:collections.defaultdict(lambda:[0,0]))
for l,x,r in _d0: bb[r][l<180][x]+=1
both=[v for v in bb.values() if len(v)==2]
print('rounds with both near and late',len(both),'near [acc,den]',[sum(v[True][j] for v in both) for j in(0,1)],'late',[sum(v[False][j] for v in both) for j in(0,1)])

# Profit. Realized: cards EA's own sale rows show as sold, after 5% tax, minus what we paid.
# Unrealized: cards still held, conservative (0.95 * newest seen low of the card, not our asking price)
# and, for reference, at our asking price. Won but not yet listed cards are included.
sys.path.insert(0,'C:/hustle/fc-hustle')
from fc_access.controller_v1.local_monitor import trading
BASE='C:/hustle/fc-hustle/private-captures/controller-v1'
t=trading(BASE,T0)
md=sqlite3.connect('file:'+BASE+'/market-data.sqlite3?mode=ro',uri=True)
WALKS=json.load(open('C:/hustle/fc-hustle/private-captures/controller-v1/late-watch-2026-12-01/lows.json')) if __import__('os').path.exists('C:/hustle/fc-hustle/private-captures/controller-v1/late-watch-2026-12-01/lows.json') else {}
def low(defn):
    # The two searches of one quote: the second is capped at the first one's low, so it shows the true
    # cheapest unless it came back full (21 rows); then it can be up to ~18% above (p90).
    r=md.execute("select min_price,at,n from samples_v1 where definition_id=? and source!='final' and min_price is not null order by at desc limit 2",(defn,)).fetchall()  # 'final' rows are prices of auctions we lost, not listings
    walked=WALKS.get(str(defn))
    # A walked true low of the last hour outranks a looser quote, and the lower of the two is kept.
    if walked and (not r or walked[1]>=r[0][1]):return walked[0],walked[1]
    if walked and time.time()-walked[1]<3*3600:  # a looser quote never outranks a walk of the last 3 h
        q=min(x[0] for x in r[:2]) if len(r)==2 and r[0][1]-r[1][1]<6 else r[0][0]
        return (walked[0],walked[1]) if walked[0]<=q else (q,r[0][1])
    if not r:return None,None
    if len(r)==2 and r[0][1]-r[1][1]<6:return min(r[0][0],r[1][0]),r[0][1]
    return r[0][0],r[0][1]
listed={}; sold=set()
for b,r,state,at in d.execute("select body,before_read,state,at from c4_work where state='CONFIRMED'"):
    b=json.loads(b)
    if b['operation']=='list': listed[b['params']['item_id']]=(b['params']['definition_id'],b['params']['paid'],b['params']['buy_now_price'],at)
    if b['operation']=='clear_sold':
        for row in (json.loads(r).get('result') or {}).get('auctions') or []:
            if row.get('trade_state')=='closed' and row.get('current_bid',0)>0: sold.add(row['item']['item_id'])
held=[(i,)+v for i,v in listed.items() if i not in sold and v[3]>=T0]
for x in M['WIN_VERIFIED']:
    i=x['target']['item_id']
    if i not in listed and i not in sold: held.append((i,x['target']['definition_id'],x['paid'],None,x['at']))
cons=0; oldest=0
for i,defn,paid,bn,at in held:
    l,when=low(defn)
    if l: cons+=int(.95*l)-paid; oldest=max(oldest,time.time()-when)
    else: cons-=paid
print('PROFIT since 02:09: realized %+d on %d sold | unrealized conservative %+d on %d cards held (paid %d, newest lows up to %.0f min old), at asking price %+d'%(
    t['realized_profit'],t['sold'],cons,len(held),sum(h[2] for h in held),oldest/60,t['unrealized_at_buy_now']))


# P&L reset (user, 2026-12-02 23:20 Romania): a new count from P0. Only cards bought (won) after P0
# count in it; cards bought before stay in the old count and are shown apart until sold.
P0='2026-12-02T21:20:00'
sold_price={}
for b,r,state,at in d.execute("select body,before_read,state,at from c4_work where state='CONFIRMED'"):
    b=json.loads(b)
    if b['operation']=='clear_sold':
        for row in (json.loads(r).get('result') or {}).get('auctions') or []:
            if row.get('trade_state')=='closed' and row.get('current_bid',0)>0: sold_price[row['item']['item_id']]=(row['current_bid'],at)
wins_at={x['target']['item_id']:x['at'] for x in M['WIN_VERIFIED']}
def bought_at(i,v): return wins_at.get(i) or v[3]
new_real=0;new_sold=0;new_held=[];old_held=[];old_sold=[]
for i,v in listed.items():
    defn,paid,bn,at=v
    if i in sold_price:
        p=int(.95*sold_price[i][0])-paid
        if bought_at(i,v)>=P0: new_real+=p;new_sold+=1
        elif sold_price[i][1]>=P0: old_sold.append((defn,p))
        continue
    if at<T0: continue
    (new_held if bought_at(i,v)>=P0 else old_held).append((i,defn,paid,bn))
for x in M['WIN_VERIFIED']:
    i=x['target']['item_id']
    if i not in listed and i not in sold_price and x['at']>=P0: new_held.append((i,x['target']['definition_id'],x['paid'],None))
def unreal(rows):
    c=0;a=0
    for i,defn,paid,bn in rows:
        l,_=low(defn); c+=(int(.95*l)-paid) if l else -paid; a+=(int(.95*bn)-paid) if bn else 0
    return c,a
nc,na=unreal(new_held); oc,oa=unreal(old_held)
print('P&L since reset 23:20 Dec 2: realized %+d on %d sold | unrealized conservative %+d on %d cards held (paid %d), at asking price %+d'%(
    new_real,new_sold,nc,len(new_held),sum(h[2] for h in new_held),na))
print('   before the reset: %d card(s) still held, unrealized conservative %+d, at asking price %+d; sold since the reset: %s'%(
    len(old_held),oc,oa,old_sold or 'none'))

# cycle 2: finals below half the quoted low, auctions we took part in vs the randomly skipped control group
C2='2026-12-01T02:42:00'
try:
    H=[dict(zip(('t','grp','arm','low','cap','price','status','fb','batch'),r)) for r in md.execute("select trade_id,grp,arm,low,cap,price,status,final_bid,batch_id from holdout_v1 where seen_at>=?",(dt.datetime.fromisoformat(C2+'+00:00').timestamp(),))]
except sqlite3.Error: H=[]
done=[h for h in H if h['status'] in('sold','expired')]
def shares(v): return '%d, below half %.0f%%, median %.2f'%(len(v),100*sum(x<.5 for x in v)/max(1,len(v)),st.median(v)) if v else '0'
print('cycle2 control group',collections.Counter((h['grp'],h['status']) for h in H))
for g in('holdout','coins','denied'): print('  ',g,'finals/low',shares([h['fb']/h['low'] for h in done if h['grp']==g and h['fb']]),'unsold at all',sum(h['grp']==g and h['status']=='expired' for h in done))
Zc=[z for z in M['AUCTION_CLOSED'] if z['at']>=C2]
print('   took part',len(Zc),'finals/low',shares([z['final_price']/z['resale_price'] for z in Zc if z.get('final_price')]),'; wins',sum(z['outcome']=='WON' for z in Zc))

# mode switch: where the time went, and blocks by probe interval
try:
    mm=md.execute("select at,mode,cause from mode_v1 order by at").fetchall()
except sqlite3.Error: mm=[]
if mm:
    tot=collections.Counter(); ends=[x[0] for x in mm[1:]]+[time.time()]
    for (a,mo,ca),b in zip(mm,ends): tot[mo]+=b-a
    print('MODES minutes',{k:round(v/60) for k,v in tot.items()},'now',mm[-1][1:],'since',round((time.time()-mm[-1][0])/60,1),'min')
DW=[v for v in M['DENIAL_WAVE'] if v.get('interval')]
print('cycle3 blocks ended by interval',{iv:[round(v['seconds']/60,1) for v in DW if v['state']=='ENDED' and v['interval']==iv] for iv in(120,480)},'ongoing',[(v['interval'],round(v['seconds']/60,1)) for v in DW if v['state']=='ONGOING'][-1:])
print('recipe',[v for v in M['RECIPE']][-1:],'invalid',len(M['RECIPE_INVALID']),'monitor rows',len(M['MONITOR']),'errors',collections.Counter(x.get('error') for x in M['MONITOR'] if x.get('error')))
print('collected since C2: followed',md.execute("select count(*) from followed_v1 where seen_at>=?",(dt.datetime.fromisoformat(C2+'+00:00').timestamp(),)).fetchone()[0],'ladders',md.execute("select count(*) from ladder_v1 where at>=?",(dt.datetime.fromisoformat(C2+'+00:00').timestamp(),)).fetchone()[0])

# side question: finals of tonight's read-only discovery follows, matched to the baseline (ledger 05:08)
import bisect
LDm=collections.defaultdict(list)
for D,at,l in md.execute("select definition_id,at,coalesce(settled_low,true_low) from ladder_v1 where at>? and coalesce(settled_low,true_low) is not null order by at",(time.time()-2*86400,)): LDm[D].append((at,l))
def lowat(D,t):
    v=LDm.get(D,[]); i=bisect.bisect_right([x[0] for x in v],t); return v[i-1][1] if i and t-v[i-1][0]<86400 else None
res=[];allr=0
for D,s_,e_,sb,cb,fb,st_,band in md.execute("select definition_id,seen_at,expires_at,starting_bid,current_bid,final_bid,status,band from followed_v1 where source='discovery' and seen_at>=? and band='1000:11000'",(1796094360.0,)):
    allr+=1; l=lowat(D,s_); p_=cb or sb or 0
    if st_=='sold' and l and p_ and p_<.18*l and 60<=e_-s_<=340: res.append(fb/l)
print('side question: tonight discovery follows',allr,'matched & ended',len(res),'below half %.0f%%'%(100*sum(x<.5 for x in res)/len(res)) if res else '','median %.2f'%st.median(res) if res else '')

# cycle 4: what the price walk finds
WL=M['WALK_LOW']
if WL:
    g=[v['quoted']/v['walked'] for v in WL]
    print('cycle4 walks',len(WL),'cards',len({v['definition_id'] for v in WL}),'second page full',sum((v['second_page'] or 0)>=21 for v in WL),'lower by 2%+',sum(x>=1.02 for x in g),'gap median %.3f max %.3f'%(st.median(g),max(g)),'searches',sum(v['searches'] for v in WL))
else: print('cycle4 walks 0')

# cycle 5: arms 65% and 90% of the walked low, profit per closed auction (ledger), since its launch
C5='2026-12-01T06:54:30'
print('CYCLE 5 (since 08:54)')
for arm in(.65,.9):
    z=[x for x in M['AUCTION_CLOSED'] if x['at']>=C5 and x.get('arm')==arm]; w=[x for x in z if x['outcome']=='WON']
    pr=[(.95*x['resale_price']-x['final_price']) if x['outcome']=='WON' else 0 for x in z]
    print('  arm',arm,'closed',len(z),'won',len(w),'mean profit per closed %.0f'%(sum(pr)/len(pr)) if pr else '(none yet)','wins mean %.0f'%(sum(.95*x['resale_price']-x['final_price'] for x in w)/len(w)) if w else '')

# cycle 6: overlap on/off by half hour, in trading-mode time only, since its launch
C6=P6=None
try:
    L=[json.loads(x) for x in open('C:/hustle/fc-hustle/private-captures/controller-v1/local-monitor/launches.jsonl',encoding='utf-8')]
    C6=next(r['at'] for r in L if r.get('state')=='spawned' and 'cycle 6c bid throttle' in r.get('note',''))
except (OSError,StopIteration,ValueError): pass
if C6:
    import zlib as _z
    ov=lambda ts:_z.crc32(('overlap%d'%int(ts//1800)).encode())%2==0
    # the window opens when EA accepts an opening bid again (throttled time is not trading time)
    C6=min([v['at'] for v in B if v['bid_kind']=='initial' and v['outcome']=='ACKNOWLEDGED' and v['at']>C6],default=dt.datetime.now(dt.timezone.utc).isoformat())
    t6=dt.datetime.fromisoformat(C6).timestamp(); mm=[(a,mo) for a,mo,_ in md.execute("select at,mode,cause from mode_v1 order by at")]
    tr={True:0.,False:0.}; now6=time.time()
    for (a,mo),b in zip(mm,[x[0] for x in mm[1:]]+[now6]):
        if mo!='trading': continue
        x=max(a,t6)
        while x<b:
            e=min(b,(int(x//1800)+1)*1800); tr[ov(x)]+=e-x; x=e
    S6=dt.datetime.fromtimestamp(t6,dt.timezone.utc).isoformat()
    FIRST={}
    for v in B: FIRST[v['target']['trade_id']]=min(FIRST.get(v['target']['trade_id'],v['at']),v['at'])
    acc={True:0,False:0}
    for v in B:
        if v['bid_kind']=='initial' and v['outcome']=='ACKNOWLEDGED' and v['at']>=S6: acc[ov(dt.datetime.fromisoformat(v['at']).timestamp())]+=1
    cl={True:[],False:[]}
    for v in M['AUCTION_CLOSED']:
        if v['at']>=S6 and FIRST.get(v['target']['trade_id'],'')>=S6: cl[ov(dt.datetime.fromisoformat(v['at']).timestamp())].append(v)
    quick=sum(1 for v in M['ACQUISITION'] if v['at']>=S6 and v.get('quick'))
    for k,nm in((True,'on'),(False,'off')):
        n=len(cl[k]); lost=[v for v in cl[k] if v['outcome']=='LOST' and v['final_price']<v['cap']]
        print('cycle6 overlap',nm,'trading h %.2f'%(tr[k]/3600),'accepted openings',acc[k],'per trading h %.1f'%(acc[k]/max(1e-9,tr[k]/3600)),'closed',n,'lost below cap (not a tie)',len(lost),'wins',sum(v['outcome']=='WON' for v in cl[k]),'mean profit per closed %.0f'%(sum(.95*v['resale_price']-v['final_price'] for v in cl[k] if v['outcome']=='WON')/max(1,n)))
    print('cycle6 quick rounds',quick,'| skipped QUICK_LATE',sum(1 for x in M['INITIAL_SKIPPED'] if x['reason']=='QUICK_LATE' and x['at']>=S6))

# cycle 7: ways to raise a bid, auctions whose first bid is after its launch
C7=None
try:
    L7=[json.loads(x) for x in open('C:/hustle/fc-hustle/private-captures/controller-v1/local-monitor/launches.jsonl',encoding='utf-8')]
    C7=next(r['at'] for r in L7 if r.get('state')=='spawned' and 'cycle 7' in r.get('note',''))
except (OSError,StopIteration,ValueError): pass
if C7:
    F7={}; N7=collections.Counter(); D7=collections.Counter()
    for v in sorted(B,key=lambda q:q['at']):
        if v['at']<C7: continue
        F7.setdefault(v['target']['trade_id'],v['at'])
        (N7 if v['outcome']=='ACKNOWLEDGED' else D7)[v.get('style')]+=1
    for sty in('step','ladder','cap'):
        z=[v for v in M['AUCTION_CLOSED'] if v['at']>=C7 and v['target']['trade_id'] in F7 and v.get('style')==sty]
        w=[v for v in z if v['outcome']=='WON']; pr=sum(.95*v['resale_price']-v['final_price'] for v in w); nb=sum(v['bids']-v['unconfirmed'] for v in z)
        print('cycle7',sty,'closed',len(z),'won',len(w),'bids answered on them (accepted or denied)',nb,'profit at lows',round(pr),'per accepted bid %.0f'%(pr/nb) if nb else '-','per closed %.0f'%(pr/len(z)) if z else '-','paid/low',[round(v['final_price']/v['resale_price'],2) for v in w],'lost above cap',sum(v['above_cap'] for v in z if v['outcome']!='WON'),'| all accepted bids',N7[sty],'not accepted',D7[sty])
