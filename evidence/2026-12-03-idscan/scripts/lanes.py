import json, sys
sys.path.insert(0, '/tmp/kmong-work/4985734-idscan/scripts')
import probe
e = json.load(open('/home/nw/.config/kmong-362959-courtauction/egress.json'))
for k, v in e.items():
    if isinstance(v, str): probe.LINES[k] = v
