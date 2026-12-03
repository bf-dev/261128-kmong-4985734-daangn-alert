import sys, json, random, itertools
from collections import Counter
sys.path.insert(0,'/tmp/kmong-work/4985734-idscan/scripts'); import lanes, probe
L = sys.argv[1].split(','); rr = itertools.cycle(L)
lo, hi, n = int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]); random.seed(7)
c = Counter(); st = Counter(); lens = []
for i in random.sample(range(lo, hi), n):
    o = probe.fetch(str(i), next(rr), minint=1.1)
    c[o['code']] += 1
    if o['code'] == 200: st[o['status']] += 1; lens.append(o['len'])
    elif o['code'] not in (404,): print('odd', o)
print(json.dumps({'range': [lo, hi], 'n': n, 'codes': dict(c), 'status': dict(st), 'avgBytes': sum(lens)//max(1,len(lens))}))
