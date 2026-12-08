"""Exactly-one rows of the GE pass in the RTL: random EO systems (matchings, pigeonhole, mixed with XOR, near misses) (consistent and inconsistent,
shuffled clauses, permuted literal order, duplicates, almost-XOR groups, extra
clauses) through the Entry shell; results and conflict counts must equal the
golden model, and results must equal pysat."""
import random
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
from simutil import run, solve, model_for
from model import check
from pysat.solvers import Solver as PS
import fuzz_eo_gen as fx

KW = dict(vb=7, aw=10)


def run_batch(seed, count, **kw):
    rng = random.Random(seed)
    insts = [fx.gen(rng)[:2] for _ in range(count)]

    async def body(ctx, dut, res):
        for i, (n, cls) in enumerate(insts):
            res[i] = await solve(ctx, dut, n, cls, max_cycles=2 * 10**6)
    res = run(body, **kw)
    ge = 0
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
        if mr == 'UNSAT' and md.conflicts == 0:
            ge += 1
    return ge


def test_eo_random():
    assert run_batch(5, 12, **KW) > 0
