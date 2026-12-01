"""Ad hoc price ladder of one card through the running bot's local service.
Only search commands are ever sent; own listings are excluded; 2.5 s apart."""
import sys,time,secrets,json; sys.path.insert(0,'C:/hustle/fc-hustle')
from urllib.request import Request,build_opener,ProxyHandler
from fc_access.production_v1.contracts import Search
from fc_access.controller_v1.collector import step,below,floor_tick,rows_of
D=int(sys.argv[1]); OWN=set(sys.argv[2:])
http=build_opener(ProxyHandler({})); base='http://127.0.0.1:8784'
h=json.loads(http.open(base+'/health',timeout=10).read()); assert h['service']=='fc-controller-v1' and h['attached']
def search(mb=None):
    q=Search.pricing(D,max_buy=mb); c=dict(schema=2,id=secrets.token_hex(16),operation='search',params=q.params(),context=h['peer']['context'],fences=h['peer']['fences'])
    v=json.loads(http.open(Request(base+'/run',data=json.dumps(c).encode(),headers={'Content-Type':'application/json'}),timeout=30).read())
    assert v['result']['success'],v['result'].get('error'); time.sleep(2.5)
    return [r for r in rows_of(v,D) if r['item']['item_id'] not in OWN and r['trade_id'] not in OWN]
print('time',time.strftime('%H:%M:%S'))
p=search(); page_low=min(r['buy_now_price'] for r in p); print('first page n',len(p),'low',page_low)
low=page_low; seen={r['trade_id']:r['buy_now_price'] for r in p}
w=search(floor_tick(int(low*1.1))); seen.update((r['trade_id'],r['buy_now_price']) for r in w); low=min(low,min((r['buy_now_price'] for r in w),default=low)); print('<=+10%% n %d (21 = full) low %d'%(len(w),low))
for k in range(8):
    c=search(below(low)); print('<=',below(low),'n',len(c),sorted(r['buy_now_price'] for r in c)[:6])
    if not c: break
    low=min(r['buy_now_price'] for r in c); seen.update((r['trade_id'],r['buy_now_price']) for r in c)
print('TRUE LOW',low)

import os
_f=os.path.join(os.path.dirname(os.path.abspath(__file__)),'lows.json')
_v=json.load(open(_f)) if os.path.exists(_f) else {}
_v[str(D)]=[low,time.time()]; json.dump(_v,open(_f,'w'))
