"""Fuzz the XOR/GE pre-pass (tools/model.py xor_ge) against pysat.
Every UNSAT claimed by GE must be UNSAT for pysat; full solve() must agree too.
usage: python tools/fuzz_xor.py SEED COUNT"""
import random, sys
sys.path.insert(0, __file__.rsplit('/', 1)[0])
from model import Model, check
from pysat.solvers import Solver


def xor_clauses(vs, rhs, rng):
    k = len(vs)
    out = []
    for m in range(1 << k):
        neg = bin(m).count('1') & 1
        if neg != 1 - rhs:      # clause with neg-parity p forbids #true == p; allowed parity = rhs
            continue
        c = [(-v if m >> i & 1 else v) for i, v in enumerate(vs)]
        rng.shuffle(c)
        out.append(c)
    return out


def gen(rng):
    n = rng.randint(4, 40)
    consistent = rng.random() < 0.5
    sol = [None] + [rng.randint(0, 1) for _ in range(n)]
    cls = []
    for _ in range(rng.randint(1, 2 * n)):
        k = rng.randint(2, 5)
        if k > n:
            continue
        vs = rng.sample(range(1, n + 1), k)
        rhs = sum(sol[v] for v in vs) & 1
        if not consistent and rng.random() < 0.2:
            rhs ^= 1
        g = xor_clauses(vs, rhs, rng)
        if rng.random() < 0.1 and len(g) > 1:
            g.pop(rng.randrange(len(g)))          # almost-XOR group
        if rng.random() < 0.1:
            g.append(list(rng.choice(g)))         # duplicate clause
        cls += g
    for _ in range(rng.randint(0, n)):            # extra random clauses
        k = rng.randint(1, 4)
        cls.append([rng.randint(1, n) * rng.choice([1, -1]) for _ in range(k)])
    rng.shuffle(cls)
    return n, cls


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
