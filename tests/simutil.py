"""Simulation helpers: run CNF instances through the real Entry shell."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))

from amaranth.sim import Simulator

from design import Entry, R_CTRL, R_STATUS, R_RESULT, R_NVARS, R_NCLAUSES, R_NLITS, R_LOAD, R_MODEL, R_INFO
from solver import Solver
from model import Model

START, ABORT = 1, 2


def solver_cls(**kw):
    vb = kw.get("vb", 6)
    aw = kw.get("aw", 9)

    class S(Solver):
        max_vars = 2 ** vb - 1
        max_clauses = kw.get("adepth", 2 ** aw)
        max_lits = 2 * kw.get("adepth", 2 ** aw) - 4

        def __init__(self):
            super().__init__(**kw)
    return S


def model_for(nv, clauses, **kw):
    return Model(nv, clauses, arena_size=2 * kw.get("adepth", 2 ** kw.get("aw", 9)), stamp_bits=kw.get("sw", 18),
                 luby_unit=kw.get("luby_unit", 512), reduce_first=kw.get("reduce_first", 2000),
                 reduce_inc=kw.get("reduce_inc", 300), keep_lbd=kw.get("keep_lbd", 2),
                 sort_cap=kw.get("sort_cap", 256), ema=kw.get("ema", 1),
                 mode=kw.get("mode", 5000), walk_shift=kw.get("walk_shift", 9), walk_k=kw.get("walk_k", 4))


async def wb(ctx, dut, adr, we=False, data=0, maxwait=20000):
    ctx.set(dut.wb_adr, adr)
    ctx.set(dut.wb_we, int(we))
    ctx.set(dut.wb_dat_w, data & 0xFFFFFFFF)
    ctx.set(dut.wb_sel, 0xF)
    ctx.set(dut.wb_cyc, 1)
    ctx.set(dut.wb_stb, 1)
    for _ in range(maxwait):
        await ctx.tick()
        if ctx.get(dut.wb_ack):
            break
    else:
        raise AssertionError(f"no ack for address {adr}")
    value = ctx.get(dut.wb_dat_r)
    await ctx.tick()
    ctx.set(dut.wb_cyc, 0)
    ctx.set(dut.wb_stb, 0)
    return value


def s32(x):
    return x - (1 << 32) if x & (1 << 31) else x


async def abort(ctx, dut):
    await wb(ctx, dut, R_CTRL, True, ABORT)
    for _ in range(2000):
        if await wb(ctx, dut, R_STATUS) == 0:
            return
    raise AssertionError("not idle after abort")


async def solve(ctx, dut, nv, clauses, max_cycles=10**7, abort_after=None):
    """Load and solve; returns dict(result, model, cycles, conflicts) or None if aborted."""
    await abort(ctx, dut)
    nl = sum(len(c) for c in clauses)
    await wb(ctx, dut, R_NVARS, True, nv)
    await wb(ctx, dut, R_NCLAUSES, True, len(clauses))
    await wb(ctx, dut, R_NLITS, True, nl)
    for c in clauses:
        for x in c:
            await wb(ctx, dut, R_LOAD, True, x)
        await wb(ctx, dut, R_LOAD, True, 0)
    await wb(ctx, dut, R_CTRL, True, START)
    S = dut.solver_cls
    if nv > S.max_vars or len(clauses) > S.max_clauses or nl > S.max_lits:
        assert await wb(ctx, dut, R_STATUS) == 4
        return dict(result="REJECT", cycles=0)
    cyc = 0
    sv = dut.solver
    while True:
        await ctx.tick()
        cyc += 1
        if ctx.get(sv.done) or ctx.get(sv.rejected):
            break
        if abort_after is not None and cyc >= abort_after:
            return None
        if cyc > max_cycles:
            raise AssertionError("solve timeout")
    for _ in range(3):
        await ctx.tick()
    st = await wb(ctx, dut, R_STATUS)
    if st == 4:
        return dict(result="REJECT", cycles=cyc)
    assert st == 2, st
    r = await wb(ctx, dut, R_RESULT)
    info = await wb(ctx, dut, R_INFO)
    out = dict(result={0: "UNKNOWN", 1: "SAT", 2: "UNSAT"}[r], cycles=cyc, conflicts=info)
    if r == 1:
        mdl = []
        for i in range(nv):
            mdl.append(s32(await wb(ctx, dut, 256 + (i % 256))))
        out["model"] = mdl
    return out


def run(body_fn, **kw):
    dut = Entry(solver_cls=solver_cls(**kw))
    res = {}

    async def body(ctx):
        await body_fn(ctx, dut, res)
    sim = Simulator(dut)
    sim.add_clock(1e-8)
    sim.add_testbench(body)
    sim.run()
    return res
