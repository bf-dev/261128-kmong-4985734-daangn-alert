import json, sys
rows = json.load(open(sys.argv[1]))["rows"]
METRO = ["서울특별시", "부산광역시", "대구광역시", "인천광역시", "대전광역시", "울산광역시", "세종특별자치시"]
GWANGJU = {"동구", "서구", "남구", "북구", "광산구"}
def metro_rank(r):
    if r["sido"] in METRO:
        return METRO.index(r["sido"])
    if r["sido"] == "전남광주통합특별시" and r["gu"] in GWANGJU:
        return 3.5
    return None
def key(r):
    n = r["name"] or ""
    town = n.endswith(("읍", "면", "리"))
    m = metro_rank(r)
    tier = 2 if town else (0 if m is not None else 1)
    return (tier, m if m is not None else 99, r["sido"] or "", r["gu"] or "", n, r["id"])
out = [{"id": r["id"], "name": r["name"], "sido": r["sido"], "gu": r["gu"]} for r in sorted(rows, key=key) if r.get("id") and r.get("name")]
json.dump(out, open(sys.argv[2], "w"), ensure_ascii=False, indent=0)
print(len(out))
