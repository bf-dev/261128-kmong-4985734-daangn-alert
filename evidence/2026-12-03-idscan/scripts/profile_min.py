# For each hour boundary T in the last N hours, find an id created within ~60 s of T (secant search on createdAt).
import sys, json, time, itertools
from datetime import datetime, timezone
sys.path.insert(0,'/tmp/kmong-work/4985734-idscan/scripts'); import lanes, probe
L = sys.argv[1].split(','); rr = itertools.cycle(L)
anchors = [(1304270870, datetime(2026,12,3,7,0,1,tzinfo=timezone.utc).timestamp()),
           (1304602984, datetime.fromisoformat('2026-12-04T03:29:06+09:00').timestamp()),
           (1304605272, datetime.fromisoformat('2026-12-04T04:14:48+09:00').timestamp())]
nreq = 0
def ts_of(i):
    global nreq
    for j in range(i, i+10):
        o = probe.fetch(str(j), next(rr), minint=1.1); nreq += 1
        if o['code'] == 200: return j, datetime.fromisoformat(o['createdAt']).timestamp()
    return None
def find(T, rate_guess=5.0):
    # start from nearest anchor
    a = min(anchors, key=lambda x: abs(x[1]-T))
    i = int(a[0] + (T - a[1]) * rate_guess)
    pts = []
    for _ in range(8):
        r = ts_of(i)
        if not r: i += 50; continue
        pts.append(r); anchors.append(r)
        if abs(r[1]-T) < 4: return r
        # secant with the closest other known point
        b = min((p for p in anchors if p[0] != r[0]), key=lambda p: abs(p[1]-T))
        slope = (b[0]-r[0])/(b[1]-r[1]) if b[1] != r[1] else rate_guess
        if slope <= 0: slope = rate_guess
        i = int(r[0] + (T - r[1]) * slope)
    return pts[-1] if pts else None
end = int(sys.argv[2]); hours = int(sys.argv[3]); STEP = int(sys.argv[4])
res = []
for h in range(hours, -1, -1):
    T = end - h*STEP
    r = find(T)
    res.append({'T': datetime.fromtimestamp(T, timezone.utc).strftime('%m-%dT%H:%MZ'), 'id': r[0], 'createdAt': datetime.fromtimestamp(r[1], timezone.utc).strftime('%H:%M:%SZ'), 'ts': r[1]})
    print(json.dumps(res[-1]), flush=True)
print('requests', nreq)
for a, b in zip(res, res[1:]):
    print(f"{a['T']} -> {b['T']}  KST {(datetime.fromtimestamp(a['ts'],timezone.utc).hour+9)%24:02d}h  ids/s {(b['id']-a['id'])/(b['ts']-a['ts']):.2f}")
