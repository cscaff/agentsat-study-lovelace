"""XOR/GE pre-pass in the RTL: random XOR systems (consistent and inconsistent,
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
import fuzz_xor_gen as fx

KW = dict(vb=6, aw=10)


def run_batch(seed, count, **kw):
    rng = random.Random(seed)
    insts = [fx.gen(rng) for _ in range(count)]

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


def test_xor_random():
    assert run_batch(5, 12, **KW) > 0


def test_no_state_leak_after_xor_unsat():
    """An instance proved UNSAT by the GE pass ends in DONE with the pre-pass mode
    flags set; abort must clear them so the next instance solves exactly as on a
    fresh board (same result and cycle count, walks included)."""
    from test_solver import rand_cnf
    # K5 perfect matching (odd): proved UNSAT by an exactly-one row (ends with eomode set)
    edges = [(u, v) for u in range(5) for v in range(u + 1, 5)]
    k5 = []
    for u in range(5):
        inc = [i + 1 for i, e in enumerate(edges) if u in e]
        k5.append(inc)
        k5 += [[-a, -b] for x, a in enumerate(inc) for b in inc[x + 1:]]
    unsat_xor = (10, k5)
    rng = random.Random(11)
    n, cls = 90, rand_cnf(rng, 90, 4.26)
    cls = cls + fx.xor_clauses([1, 2, 3], 1, rng) + fx.xor_clauses([4, 5], 0, rng)   # GE rows
    kw = dict(vb=7, aw=11, mode=3, luby_unit=2, reduce_first=3, reduce_inc=1, walk_k=1, walk_shift=8)

    async def fresh(ctx, dut, res):
        res['b'] = await solve(ctx, dut, n, cls, max_cycles=3 * 10**6)

    async def after(ctx, dut, res):
        res['a'] = await solve(ctx, dut, *unsat_xor)
        res['b'] = await solve(ctx, dut, n, cls, max_cycles=3 * 10**6)
    r1 = run(fresh, **kw)
    r2 = run(after, **kw)
    assert r2['a']['result'] == 'UNSAT'
    assert r1['b']['result'] == r2['b']['result']
    assert r1['b']['cycles'] == r2['b']['cycles']
