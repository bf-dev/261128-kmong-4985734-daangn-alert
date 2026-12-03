# Follow the head: poll pending ids (head+1..head+W) round-robin, record first 200 time vs createdAt.
import sys, json, time, itertools
from datetime import datetime
sys.path.insert(0,'/tmp/kmong-work/4985734-idscan/scripts'); import lanes, probe
L = sys.argv[1].split(','); head = int(sys.argv[2]); dur = float(sys.argv[3]); W = int(sys.argv[4]) if len(sys.argv)>4 else 6
rr = itertools.cycle(L); per = 1.1/len(L)  # each lane <= ~0.9 rps
pending = {i: 0 for i in range(head+1, head+1+W)}
t0 = time.time(); out = open(sys.argv[5] if len(sys.argv)>5 else 'watch.jsonl', 'a'); n=0
while time.time() - t0 < dur:
    for i in sorted(pending):
        if time.time() - t0 >= dur: break
        o = probe.fetch(str(i), next(rr), minint=1.1); n+=1
        pending[i] += 1
        if o['code'] == 200:
            seen = time.time(); ca = datetime.fromisoformat(o['createdAt']).timestamp()
            rec = {'id': i, 'firstOk': round(seen,1), 'createdAt': o['createdAt'], 'lagSec': round(seen-ca,1), 'polls404': pending[i]-1,
                   'status': o['status'], 'cat': o['cat'], 'region': o['region'], 'title': (o['title'] or '')[:30]}
            out.write(json.dumps(rec, ensure_ascii=False)+'\n'); out.flush(); print(json.dumps(rec, ensure_ascii=False), flush=True)
            del pending[i]
            nxt = max(list(pending)+[i]) + 1; pending[nxt] = 0
        elif o['code'] != 404:
            print('odd', json.dumps(o), flush=True)
    # drop ids that stayed 404 a long time (deleted/skip) once the window moved past them
    for i in list(pending):
        if pending[i] > 60: print('gave-up', i, flush=True); del pending[i]; pending[max(pending)+1 if pending else i+1]=0
print('requests', n, 'in', round(time.time()-t0), 's; still pending', sorted(pending))
