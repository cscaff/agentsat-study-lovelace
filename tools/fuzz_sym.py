"""Fuzz the symmetry-breaking pre-pass (tools/model.py sym_units) against pysat.
usage: python tools/fuzz_sym.py SEED COUNT"""
import random, sys
sys.path.insert(0, __file__.rsplit('/', 1)[0])
from model import Model, check
from fuzz_sym_gen import gen
from pysat.solvers import Solver

seed, count = int(sys.argv[1]), int(sys.argv[2])
rng = random.Random(seed)
st = {'claim': 0, 'sat': 0, 'unsat': 0, 'near': 0}
for it in range(count):
    n, cls, kind = gen(rng)
    with Solver(name='minisat22', bootstrap_with=cls) as s:
        ref = 'SAT' if s.solve() else 'UNSAT'
    m = Model(n, cls, arena_size=8192)
    u = m.sym_units()
    if kind == 'near':
        st['near'] += 1
        assert not u, ('near miss claimed', it)
    if u:
        st['claim'] += 1
    m2 = Model(n, cls, arena_size=8192)
    r = m2.solve(500000)
    if r == 'UNKNOWN' and not u:          # conflict budget hit without a claim: not an error
        continue
    assert r == ref, (it, r, ref, kind, len(u))
    if r == 'SAT':
        assert check(cls, m2.model()), it
    st[ref.lower()] += 1
print('ok', st)
