"""Row mode of the symmetry pre-pass in the RTL: random interchangeable-item
instances (SAT/UNSAT, R > C, near misses) through the Entry shell; results and
conflict counts must equal the golden model, and results must equal pysat."""
import random
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from simutil import run, solve, model_for
from model import check
from pysat.solvers import Solver as PS
import fuzz_rowsym_gen as fx

KW = dict(vb=7, aw=10)


def run_batch(seed, count, **kw):
    rng = random.Random(seed)
    insts = [fx.gen(rng)[:2] for _ in range(count)]

    async def body(ctx, dut, res):
        for i, (n, cls) in enumerate(insts):
            res[i] = await solve(ctx, dut, n, cls, max_cycles=2 * 10**6)
    res = run(body, **kw)
    claims = 0
    for i, (n, cls) in enumerate(insts):
        with PS(name='minisat22', bootstrap_with=cls) as s:
            ref = 'SAT' if s.solve() else 'UNSAT'
        md = model_for(n, cls, **kw)
        mr = md.solve()
        assert res[i]['result'] == mr, (i, res[i], mr)
        if mr == 'REJECT':
            continue
        assert mr == ref, (i, mr, ref)
        assert res[i]['conflicts'] == md.conflicts
        if mr == 'SAT':
            assert check(cls, res[i]['model'])
        claims += md.sym_n > 0
    return claims


def test_rowsym_random():
    assert run_batch(5, 12, **KW) > 0
