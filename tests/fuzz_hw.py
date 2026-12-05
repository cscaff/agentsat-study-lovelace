"""Fuzz: random CNFs through the Amaranth sim (Entry shell) vs golden model + pysat.
usage: python tests/fuzz_hw.py SEED COUNT [key=val solver params]"""
import sys, random, time
sys.path.insert(0, __file__.rsplit('/', 1)[0])
from simutil import *
from model import check
from pysat.solvers import Solver as PS

seed, count = int(sys.argv[1]), int(sys.argv[2])
kw = dict(vb=6, aw=9)
for a in sys.argv[3:]:
    k, v = a.split('='); kw[k] = int(v)
rng = random.Random(seed)
insts = []
for i in range(count):
    n = rng.randint(1, 2 ** kw['vb'] - 1 if rng.random() < 0.2 else 45)
    m = int(n * rng.uniform(3.0, 5.0)) + rng.randint(0, 3)
    cls = []
    for _ in range(m):
        k = rng.choice([1, 2, 3, 3, 3, 4, 5, 7]) if rng.random() < 0.2 else 3
        if rng.random() < 0.002: k = 0
        cls.append([rng.randint(1, n) * rng.choice([1, -1]) for _ in range(k)])
    insts.append((n, cls))

async def body(ctx, dut, res):
    for i, (n, cls) in enumerate(insts):
        if i % 5 == 4:   # abort mid-solve sometimes
            await solve(ctx, dut, n, cls, abort_after=rng.randint(1, 3000))
        res[i] = await solve(ctx, dut, n, cls)

t = time.time()
res = run(body, **kw)
cnt = {}
walks = 0
for i, (n, cls) in enumerate(insts):
    r = res[i]
    md = model_for(n, cls, **kw)
    mr = md.solve()
    walks += getattr(md, 'walks', 0)
    if any(len(c) == 0 for c in cls): ref = 'UNSAT'
    else:
        with PS(name='minisat22', bootstrap_with=cls) as s: ref = 'SAT' if s.solve() else 'UNSAT'
    assert r['result'] == mr, (i, r, mr)
    if mr != 'REJECT':
        assert r['result'] == ref, (i, r, ref)
        assert r['conflicts'] == md.conflicts, (i, r['conflicts'], md.conflicts)
    if ref == 'SAT' and r['result'] == 'SAT':
        assert check(cls, r['model']), (i, 'bad model')
    cnt[r['result']] = cnt.get(r['result'], 0) + 1
print('ok', cnt, 'walks', walks, 'cycles', sum(res[i]['cycles'] for i in res), f'{time.time()-t:.0f}s')
