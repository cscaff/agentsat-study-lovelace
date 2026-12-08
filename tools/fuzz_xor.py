"""Fuzz the XOR/GE pre-pass (tools/model.py xor_ge) against pysat.
Every UNSAT claimed by GE must be UNSAT for pysat; full solve() must agree too.
usage: python tools/fuzz_xor.py SEED COUNT"""
import random, sys
sys.path.insert(0, __file__.rsplit('/', 1)[0])
from model import Model, check
from pysat.solvers import Solver


from fuzz_xor_gen import gen  # noqa: E402


seed, count = int(sys.argv[1]), int(sys.argv[2])
rng = random.Random(seed)
stat = {'ge_unsat': 0, 'sat': 0, 'unsat': 0}
for it in range(count):
    n, cls = gen(rng)
    with Solver(name='minisat22', bootstrap_with=cls) as s:
        ref = 'SAT' if s.solve() else 'UNSAT'
    m = Model(n, cls, arena_size=8192)
    if m.reject or m.unsat:
        continue
    ge = m.xor_ge()
    if ge:
        stat['ge_unsat'] += 1
        assert ref == 'UNSAT', (it, n, cls)
    m2 = Model(n, cls, arena_size=8192)
    r = m2.solve(200000)
    if r in ('SAT', 'UNSAT'):
        assert r == ref, (it, r, ref)
        if r == 'SAT':
            assert check(cls, m2.model())
    stat[ref.lower()] += 1
print('ok', stat)
