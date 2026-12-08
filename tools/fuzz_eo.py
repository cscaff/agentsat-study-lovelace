"""Fuzz the exactly-one rows of the GE pass against pysat.
usage: python tools/fuzz_eo.py SEED COUNT"""
import random, sys
sys.path.insert(0, __file__.rsplit('/', 1)[0])
from model import Model, check
from fuzz_eo_gen import gen
from pysat.solvers import Solver

seed, count = int(sys.argv[1]), int(sys.argv[2])
rng = random.Random(seed)
st = {'ge_unsat': 0, 'sat': 0, 'unsat': 0, 'near': 0, 'eo_rows': 0}
for it in range(count):
    n, cls, near = gen(rng)
    with Solver(name='minisat22', bootstrap_with=cls) as s:
        ref = 'SAT' if s.solve() else 'UNSAT'
    m = Model(n, cls, arena_size=8192)
    if m.reject or m.unsat:
        continue
    ge = m.xor_ge()
    st['eo_rows'] += m.eo_rows
    if near is not None:
        st['near'] += 1
        stored = [sorted(m.arena[a + 2 + i] & 0xFFFF for i in range(ln)) for a, ln in m.orig]
        for j in m.eo_list:
            assert sorted(x >> 1 for x in stored[j]) != near, ('near-miss EO row', it)
    if ge:
        st['ge_unsat'] += 1
        assert ref == 'UNSAT', (it, n, cls)
    r = Model(n, cls, arena_size=8192).solve(300000)
    if r == 'UNKNOWN':
        continue
    assert r == ref, (it, r, ref)
    st[ref.lower()] += 1
print('ok', st)
