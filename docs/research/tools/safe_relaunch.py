"""Stop the bot only when nothing live needs it. Usage: safe_relaunch.py <minutes to wait> [known stuck pending wins, default 0] ; exits 1 and changes nothing otherwise."""
import json,subprocess,sys,time
R='C:/hustle/fc-hustle'; F=R+'/private-captures/controller-v1/recipe.json'
wait=float(sys.argv[1])*60; end=time.time()+wait
stuck=int(sys.argv[2]) if len(sys.argv)>2 else 0  # pending wins verified stuck (e.g. an unmoved win), never fresh ones
def live():
    s=json.loads(subprocess.run([sys.executable,'-m','fc_access.controller_v1.local_monitor','status'],cwd=R,capture_output=True,text=True).stdout)
    c=s['controller']; return (c.get('live_auctions') or 0)-(c.get('priced_out') or 0),(c.get('pending_wins') or 0)  # past our cap: nothing to lose
r=json.load(open(F)); r['trading']=False; json.dump(r,open(F,'w'),indent=1); print('drain requested',flush=True)
clean=0
while time.time()<end:
    l,p=live(); clean=clean+1 if l==0 and p<=stuck else 0
    if clean>=2: print('nothing live: safe to stop'); sys.exit(0)
    time.sleep(10)
r['trading']=True; json.dump(r,open(F,'w'),indent=1); print('still live after',wait/60,'min: NOT stopped, drain lifted'); sys.exit(1)
