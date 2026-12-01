"""Waits (read-only) until EA accepts an opening bid, the runtime looks unhealthy, or a given limit in hours passes.
Prints why it woke: UNBLOCKED, RUNTIME PROBLEM or LIMIT. Run in the background; its exit is the wake-up."""
import sqlite3, json, sys, time, subprocess, datetime as dt
limit = time.time()+float(sys.argv[1])*3600 if len(sys.argv) > 1 else time.time()+12*3600
start = dt.datetime.now(dt.timezone.utc).isoformat()
DB = 'file:C:/hustle/fc-hustle/private-captures/controller-v1/controller.sqlite?mode=ro'
bad = 0
while time.time() < limit:
    try:
        d = sqlite3.connect(DB, uri=True)
        for (b,) in d.execute("select body from c4_metrics where kind='BID' order by seq desc limit 5"):
            v = json.loads(b)
            if v['bid_kind'] == 'initial' and v['outcome'] == 'ACKNOWLEDGED' and v['at'] > start:
                print('UNBLOCKED', v['at']); sys.exit(0)
        d.close()
        s = json.loads(subprocess.run([sys.executable, '-m', 'fc_access.controller_v1.local_monitor', 'status'],
                                      cwd='C:/hustle/fc-hustle', capture_output=True, text=True).stdout)
        bad = bad+1 if s.get('incident') or not s.get('watcher_alive') or s['last_sample']['status'] == 'repair' else 0
        if bad >= 3: print('RUNTIME PROBLEM', s.get('incident'), s['last_sample']['diagnostic']); sys.exit(0)
    except (sqlite3.Error, ValueError, KeyError, OSError) as e:
        bad += 1
        if bad >= 6: print('RUNTIME PROBLEM', type(e).__name__); sys.exit(0)
    time.sleep(45)
print('LIMIT')
