# Sequential id scan on ONE lane at a fixed rate; count codes over time.
import sys, json, time
from collections import Counter
sys.path.insert(0,'/tmp/kmong-work/4985734-idscan/scripts'); import lanes, probe
lane, start, dur, rps = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4])
c = Counter(); dts = []; t0 = time.time(); i = start; first429 = None; byts = 0
while time.time() - t0 < dur:
    o = probe.fetch(str(i), lane, minint=1.0/rps); i += 1
    c[o['code']] += 1; dts.append(o['dt']); byts += o.get('len', 0) or 0
    if o['code'] == 429 and first429 is None: first429 = round(time.time()-t0, 1)
el = time.time() - t0
dts.sort()
print(json.dumps({'lane': lane, 'rps_target': rps, 'achieved': round(sum(c.values())/el, 3), 'sec': round(el), 'codes': dict(c),
                  'first429_s': first429, 'lat_med': dts[len(dts)//2], 'lat_p90': dts[int(.9*len(dts))], 'kbps': round(byts*8/el/1000)}))
