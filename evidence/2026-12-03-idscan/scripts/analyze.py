import json, statistics as st, sys
from collections import Counter
from datetime import datetime, timezone
R=[json.loads(l) for l in open(sys.argv[1])]
span=R[-1]['id']-R[0]['id']+1
print('found', len(R), 'of id span', span, R[0]['id'], '->', R[-1]['id'], 'gap share', round(1-len(R)/span,3))
tail=R[len(R)//3:]; lags=[r['lagSec'] for r in tail]
print('first-200 lag after createdAt (last 2/3): median', st.median(lags), 'p90', sorted(lags)[int(.9*len(lags))], 'min', min(lags), 'max', max(lags))
print('404 polls before first 200 (last 2/3): mean', round(st.mean([r['polls404'] for r in tail]),2), 'max', max(r['polls404'] for r in tail))
print(Counter(r['status'] for r in R)); print(Counter(r['region'].split()[0] for r in R).most_common(17)); print(Counter(r['cat'] for r in R).most_common(6))
c0=datetime.fromisoformat(R[0]['createdAt']).timestamp(); c1=datetime.fromisoformat(R[-1]['createdAt']).timestamp()
print('ids/s', round(span/(c1-c0),3), 'window', datetime.fromtimestamp(c0,timezone.utc).strftime('%H:%M:%SZ'), '-', datetime.fromtimestamp(c1,timezone.utc).strftime('%H:%M:%SZ'))
print('createdAt inversions', sum(1 for a,b in zip(R,R[1:]) if b['createdAt']<a['createdAt']))
