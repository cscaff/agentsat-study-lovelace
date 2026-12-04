"""Simulation tests of the real solver through the Entry shell (small build params).
Checks results vs pysat, models, conflict counts vs the golden model, and
cycle-exact reproducibility after an abort mid-solve."""
import random

from simutil import run, solve, model_for
from model import check
from pysat.solvers import Solver as PS

KW = dict(vb=6, aw=10, reduce_first=20, reduce_inc=5, luby_unit=8, sw=9, mode=7)


def rand_cnf(rng, n, ratio=4.3):
    return [[rng.randint(1, n) * rng.choice([1, -1]) for _ in range(3)] for _ in range(int(n * ratio))]


def ref(cls):
    with PS(name='minisat22', bootstrap_with=cls) as s:
        return 'SAT' if s.solve() else 'UNSAT'


def test_random_vs_model_and_pysat():
    rng = random.Random(7)
    insts = [(n, rand_cnf(rng, n)) for n in (10, 20, 25, 30, 30, 35)]
    insts.append((3, [[1], [-1, 2], [-2, 3], [-3]]))          # UNSAT by units
    insts.append((2, [[1, 2], []]))                           # empty clause
    insts.append((4, [[1, 1, 2], [-2, -2], [3, -3, 4]]))      # dups, tautology

    async def body(ctx, dut, res):
        for i, (n, cls) in enumerate(insts):
            res[i] = await solve(ctx, dut, n, cls)
    res = run(body, **KW)
    for i, (n, cls) in enumerate(insts):
        r = res[i]
        want = 'UNSAT' if any(len(c) == 0 for c in cls) else ref(cls)
        assert r['result'] == want, (i, r)
        md = model_for(n, cls, **KW)
        assert md.solve() == want
        assert r['conflicts'] == md.conflicts, (i, r['conflicts'], md.conflicts)
        if want == 'SAT':
            assert check(cls, r['model'])


def test_abort_reproducible():
    rng = random.Random(3)
    n, cls = 40, rand_cnf(rng, 40)

    async def body(ctx, dut, res):
        res['a'] = await solve(ctx, dut, n, cls)
        assert await solve(ctx, dut, n, cls, abort_after=res['a']['cycles'] // 2) is None
        res['b'] = await solve(ctx, dut, n, cls)
    res = run(body, **KW)
    assert res['a']['cycles'] == res['b']['cycles']
    assert res['a']['result'] == res['b']['result'] == ref(cls)
