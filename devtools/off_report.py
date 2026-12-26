"""Experiment only: what each switched-off part loses."""
import ast, collections, json, pathlib, re, sys
off = pathlib.Path("off"); parts = sys.argv[1].split(",")
def rows(p):
    t = (off / f"{p}.compare.json").read_text().strip()
    try: d = json.loads(t); d = d if isinstance(d, list) else d.get("rows", d)
    except json.JSONDecodeError: d = [json.loads(l) for l in t.splitlines() if l.strip()]
    if isinstance(d, dict): d = [dict(v, name=k) for k, v in d.items()]
    return {r.get("name") or r.get("case"): r for r in d if r.get("name") or r.get("case")}
def tests(p):
    t = (off / f"{p}.tumbler.txt").read_text(errors="replace")
    return set(re.findall(r"^(?:FAILED|ERROR) (\S+)", t, re.M)), (re.findall(r"=* ?(.*(?:passed|failed|error).* in .*)", t) or ["no summary"])[-1]
def counts(p):
    c = collections.Counter()
    for f in off.glob(f"{p}.*.counts"):
        for l in f.read_text().splitlines(): c.update(ast.literal_eval(l))
    return dict(c)
base = rows("none"); bt, bs = tests("none"); print("base", len(base), "rows, reached", sum(r["status"] == "REACHED" for r in base.values()), "| tumbler", bs, "| asked", counts("none"))
for p in parts:
    if p == "none": continue
    try:
        r = rows(p); t, s = tests(p)
        lost = [n for n in base if base[n]["status"] == "REACHED" and r.get(n, {}).get("status") != "REACHED"]
        won = [n for n in base if base[n]["status"] != "REACHED" and r.get(n, {}).get("status") == "REACHED"]
        print(f"\n== {p}: rows {len(r)}, lost {len(lost)}, won {len(won)} | tumbler {s}")
        for n in lost: print("   lost", n, "->", r.get(n, {}).get("status"))
        for n in won: print("   won ", n)
        for n in sorted(t - bt): print("   test", n)
    except Exception as e: print("==", p, "unreadable", type(e).__name__, e)
