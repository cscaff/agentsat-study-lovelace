"""Fuzz the golden model against pysat on random small CNFs."""
import random, sys
from pysat.solvers import Solver
sys.path.insert(0, __file__.rsplit('/', 1)[0])
from model import Model, check
rng = random.Random(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
N = int(sys.argv[2]) if len(sys.argv) > 2 else 2000
cnt = {'SAT': 0, 'UNSAT': 0}
for it in range(N):
    n = rng.randint(1, 40)
    m = int(n * rng.uniform(2, 6)) + rng.randint(0, 3)
    cls = []
    for _ in range(m):
        k = rng.choice([1, 2, 3, 3, 3, 4, 5]) if rng.random() < 0.3 else 3
        if rng.random() < 0.01: k = 0
        cls.append([rng.randint(1, n) * rng.choice([1, -1]) for _ in range(k)])
    with Solver(name='minisat22', bootstrap_with=[c for c in cls]) as s:
        ref = 'SAT' if s.solve() else 'UNSAT'
    if any(len(c) == 0 for c in cls): ref = 'UNSAT'
    kw = dict(arena_size=rng.choice([256, 512, 4096]), luby_unit=rng.choice([2, 8, 128]),
              reduce_first=rng.choice([5, 50, 2000]), reduce_inc=rng.choice([1, 30]), stamp_bits=rng.choice([7, 18]))
    md = Model(n, cls, **kw)
    r = md.solve()
    if r == 'REJECT': continue
    cnt[r] += 1
    assert r == ref, (it, r, ref, n, cls, kw)
    if r == 'SAT': assert check(cls, md.model()), (it, cls)
print('ok', cnt)
