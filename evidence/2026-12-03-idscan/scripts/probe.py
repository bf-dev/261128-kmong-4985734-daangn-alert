import sys, time, json, requests
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
PROX = open('/home/nw/workspace/scripts/proxy-pool/output/proxies.txt').read().split()
LINES = {'direct': None}
for p in PROX:
    h = p.split('@')[1].split(':')[0]
    LINES[{'100.106.186.29':'ext1','100.95.175.9':'ext2','100.101.255.71':'ext6','100.75.14.80':'ext8','100.81.160.64':'x81'}.get(h,h)] = p
_s = {}
_last = {}
def sess(line):
    if line not in _s:
        s = requests.Session(); s.headers.update({"User-Agent": UA, "Accept": "*/*", "Accept-Language": "ko-KR,ko;q=0.9"})
        p = LINES[line]
        if p: s.proxies.update({"http": p, "https": p})
        _s[line] = s
    return _s[line]
def fetch(aid, line='ext1', minint=1.05, raw=False):
    w = _last.get(line, 0) + minint - time.time()
    if w > 0: time.sleep(w)
    _last[line] = time.time()
    url = f"https://www.daangn.com/kr/buy-sell/{aid}/?_data=routes%2F_buy-sell-shell.kr.buy-sell.%24buy_sell_id"
    t = time.time()
    try:
        r = sess(line).get(url, timeout=20, allow_redirects=False)
    except Exception as e:
        return {'id': aid, 'code': 'ERR', 'err': str(e)[:80], 'dt': round(time.time()-t, 2)}
    out = {'id': aid, 'code': r.status_code, 'len': len(r.content), 'dt': round(time.time()-t, 2), 'cache': r.headers.get('x-cache')}
    if r.status_code in (301, 302, 307, 308): out['loc'] = r.headers.get('location')
    if r.status_code == 200:
        try:
            d = r.json(); p = d.get('product') or {}
            out.update(title=p.get('title'), price=p.get('price'), status=p.get('status'), createdAt=p.get('createdAt'),
                       boostedAt=p.get('boostedAt'), region=(p.get('region') or {}).get('name1','') + ' ' + (p.get('region') or {}).get('name3',''),
                       cat=(p.get('category') or {}).get('name'), keys=list(d.keys())[:12])
            if raw: out['raw'] = d
        except Exception as e:
            out['parse'] = str(e)[:80]; out['head'] = r.text[:200]
    elif raw:
        out['head'] = r.text[:300]
    return out
if __name__ == '__main__':
    line = sys.argv[1]
    for a in sys.argv[2:]:
        o = fetch(a, line); o.pop('raw', None); print(json.dumps(o, ensure_ascii=False))
