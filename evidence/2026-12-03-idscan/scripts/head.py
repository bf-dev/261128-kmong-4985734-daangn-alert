import sys, json, time, itertools
sys.path.insert(0,'/tmp/kmong-work/4985734-idscan/scripts'); import lanes, probe
L = sys.argv[1].split(',')
rr = itertools.cycle(L)
def get(i):
    return probe.fetch(str(i), next(rr), minint=1.1)
def alive_near(i, span=8):
    # any 200 among i..i+span-1 (gaps exist)
    for j in range(i, i+span):
        o = get(j)
        if o['code'] == 200: return o
        if o['code'] not in (404,): print('odd', o, file=sys.stderr)
    return None
lo = int(sys.argv[2]); step = int(sys.argv[3])
last = None
while True:
    o = alive_near(lo + step)
    if o: lo = int(o['id']); last = o; print('up', lo, o['createdAt'], flush=True)
    else: break
hi = lo + step
while hi - lo > 8:
    mid = (lo + hi)//2
    o = alive_near(mid)
    if o: lo = int(o['id']); last = o
    else: hi = mid
print(json.dumps({'now': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'head': lo, 'createdAt': last and last['createdAt']}))
