"""Team Lovelace CDCL SAT solver (Amaranth).  Interface: see design.py / README.

Algorithm (mirrored exactly by tools/model.py, the golden model):
  - clause arena in block RAM, 36-bit words = two 18-bit halfwords (lanes).
      original clause at word a: [a] = {lit1, lit0}, [a+1] = {next1, next0}
      watch-list links, [a+2..] = literals 2.. two per word, last literal has
      END (bit 16).  (tools/model.py uses the order next,next,lits; the
      physical order does not change behaviour.)
      learned clause: header word at a-1 = {used flag, lbd}.
    watch pointer = a<<1 | slot; 0 = null; heads[lit] = first pointer.
  - 2-watched-literal BCP with watch lists threaded through the clauses.
  - 1UIP conflict analysis, VMTF decision queue, phase saving,
    Luby restarts, learned-clause reduction (keep used / low-LBD clauses,
    compact the arena, rebuild all watch lists, re-propagate from level 0).
  - All per-instance memories are cleared after abort (CLEAR state, idle is
    already high but load is stalled until clearing is done).
  literal = 2*var + negative.
"""

from amaranth import Elaboratable, Module, Signal, signed, Cat, Mux, Const, C
from amaranth.lib.memory import Memory


# Build parameters (tools/model.py must be run with matching values).
VB = 11          # variable index bits: max_vars = 2**VB - 1 (lead: keep >= 2047)
AW = 14          # arena word-address bits: 2**AW words of 36 bits
SW = 18          # VMTF stamp bits
LUBY_UNIT = 512
REDUCE_FIRST = 2000
REDUCE_INC = 300
KEEP_LBD = 2
EMA = True       # glucose-style EMA restarts (else Luby)
MODE = 5000      # alternate focused (EMA) / stable (Luby) phases; first switch after MODE conflicts
SORT_CAP = 256   # analyzed vars are bumped in stamp order when there are <= SORT_CAP

STATES = """CLEAR LOAD LUNIT1 LEND LDONE LK0 LK1 LK2 LK3 START0 VINIT
P0 P1 P2 PC1 PC2 SC0 SC1 SC2 F0 F1 F2 F3
CF0 AN_CL AN_L1 AN_L2 AN_L3 AN_T0 AN_T1 AN_T2 AN_R AN_FIN
MN0 MN1 MN2 MN3 MS1 MS2 MK0 MK1 MNEND MG0 MR0 MR1 MR2 MM
BU0 BU1 BU2 BU3 BU4 RN1 RN2 LN0 LN1 LN2 LN3 LN4 LN5 ASSERT
D0 DS RS0 RS1 B0 B1 B2 BEND RD0 RO0 RO1 RO2 RO3 RL0 RL1 RL2 RL3 RL4 RDONE
DONE REJECT HALT""".split()
S = {name: i for i, name in enumerate(STATES)}


class Solver(Elaboratable):
    max_vars = 2 ** VB - 1
    max_clauses = 2 ** AW
    max_lits = 2 ** (AW + 1) - 4

    def __init__(self, vb=VB, aw=AW, sw=SW, luby_unit=LUBY_UNIT,
                 reduce_first=REDUCE_FIRST, reduce_inc=REDUCE_INC, keep_lbd=KEEP_LBD, ema=EMA, sort_cap=SORT_CAP,
                 mode=MODE):
        self.ema = ema
        self.mode = mode
        self.sort_cap = sort_cap
        self.vb, self.aw, self.sw = vb, aw, sw
        self.luby_unit, self.reduce_first, self.reduce_inc = luby_unit, reduce_first, reduce_inc
        self.keep_lbd = keep_lbd
        # From the shell.
        self.start = Signal()
        self.abort = Signal()
        self.nvars = Signal(32)
        self.nclauses = Signal(32)
        self.nlits = Signal(32)
        self.load_valid = Signal()
        self.load_data = Signal(signed(32))
        self.model_addr = Signal(32)
        # To the shell.
        self.idle = Signal()
        self.load_ready = Signal()
        self.done = Signal()
        self.rejected = Signal()
        self.result = Signal(2)
        self.info = Signal(32)
        self.model_val = Signal()
        # debug / statistics
        self.conflicts = Signal(32)
        self.state = Signal(range(len(STATES)))

    def elaborate(self, platform):
        m = Module()
        VB, AW, SW = self.vb, self.aw, self.sw
        SORT_CAP = self.sort_cap
        SCB = (SORT_CAP - 1).bit_length()
        V = 2 ** VB
        A = 2 ** AW
        LW = VB + 1
        PW = AW + 1
        SMAX = 2 ** SW - 1
        END = 1 << 16

        def mem(name, width, depth):
            mm = Memory(shape=width, depth=depth, init=[])
            m.submodules[name] = mm
            return mm, mm.read_port(), mm.write_port()

        arena = Memory(shape=36, depth=A, init=[])
        m.submodules.arena = arena
        ar = arena.read_port()
        aw_ = arena.write_port(granularity=18)
        _, hr, hw = mem("heads", PW, 2 * V)
        _, vr, vw = mem("vinfo", VB + 4, V)      # {seen, lvl, phase, val, asg}
        _, rr, rw = mem("reason", AW, V)
        _, lr, lw = mem("levstamp", 9, V)      # LBD level stamps (conflicts mod 512)
        _, tr, tw = mem("trail", LW, V)
        _, pr, pw = mem("vprev", VB, V)
        _, nr, nw = mem("vnext", VB, V)
        _, str_, stw = mem("stamp", SW, V)
        _, anr, anw = mem("analyzed", VB, V)
        _, sbr, sbw = mem("sortbuf", SW + VB, 2 * SORT_CAP)   # {stamp, var}, two halves

        st = self.state
        m.d.comb += self.idle.eq(0)

        # ---------------------------------------------------------------- regs
        n = Signal(VB)
        free = Signal(AW + 1)
        lstart = Signal(AW + 1)
        tlen = Signal(VB)
        qhead = Signal(VB)
        dl = Signal(VB)
        unsat_f = Signal()
        reject_f = Signal()
        start_pend = Signal()
        res = Signal(2)
        cl_i = Signal(VB + 2)

        ld_cnt = Signal(AW + 2)
        ld_l0 = Signal(LW)
        ld_l1 = Signal(LW)
        ld_last = Signal(LW)
        ld_ovf = Signal()

        lk_a = Signal(AW)
        lk_l0 = Signal(LW)
        lk_l1 = Signal(LW)
        lk_ret = Signal.like(st)

        cur = Signal(PW)
        prev = Signal(PW)
        nxt = Signal(PW)
        fl = Signal(LW)
        oth = Signal(LW)
        oth_false = Signal()
        hk = Signal(AW + 1)       # halfword address while scanning
        lk = Signal(LW)
        lk_end = Signal()
        hl = Signal(PW)
        confl = Signal(AW)

        conflicts = self.conflicts
        since = Signal(32)
        rlimit = Signal(32)
        lu = Signal(20)
        lv = Signal(20)
        next_reduce = Signal(32)
        red_int = Signal(32)

        an_base = Signal(AW)
        nlearn = Signal(VB + 1)
        maxlvl = Signal(VB)
        maxpos = Signal(VB + 1)
        lbd = Signal(6)
        pathc = Signal(VB + 1)
        idx = Signal(VB)
        pv = Signal(VB)
        c = Signal(AW)
        q = Signal(LW)
        qend = Signal()
        newlow = Signal()
        lvl_l = Signal(VB)
        firstlit = Signal(LW)
        maxlit = Signal(LW)
        lastlit = Signal(LW)
        acnt = Signal(VB + 1)
        uip = Signal(LW)
        p_lit = Signal(LW)
        assert_reason = Signal(AW)

        first = Signal(VB)
        last = Signal(VB)
        search = Signal(VB)
        search_stamp = Signal(SW)
        stampctr = Signal(SW)
        bj = Signal(VB + 1)
        bv = Signal(VB)
        vi_i = Signal(VB + 1)
        rn_i = Signal(SW)
        dv = Signal(VB)

        bt_target = Signal(VB)
        bt_ret = Signal.like(st)
        bt_lit = Signal(LW)

        rs = Signal(AW + 1)
        rd = Signal(AW + 1)
        rwd = Signal(AW + 1)
        keep = Signal()
        r_l0 = Signal(LW)
        r_l1 = Signal(LW)
        r_e1 = Signal()
        r_lbd = Signal(6)
        stable = Signal()
        mode_len = Signal(32)
        next_switch = Signal(32)
        mr = Signal(AW)
        # precomputed arena read addresses (registers only feed ar.addr: keeps
        # adders out of the BRAM-data -> BRAM-address paths)
        cw1 = Signal(AW)
        hkw2 = Signal(AW)
        nhk_r = Signal(AW + 1)
        hq_r = Signal(AW + 1)
        msw = Signal(AW)
        rs2 = Signal(AW + 1)
        rwd1 = Signal(AW + 1)
        ema_fast = Signal(signed(26))
        ema_slow = Signal(signed(26))
        mi = Signal(VB + 1)
        mj = Signal(VB + 1)
        mq = Signal(LW)
        mqlvl = Signal(VB)
        xl = Signal(LW)
        xend = Signal()
        sorted_ = Signal()
        sw_w = Signal(VB + 1)     # merge run width
        s_src = Signal()          # half holding the current runs
        s_lo = Signal(VB + 1)
        s_ia = Signal(VB + 1)
        s_ea = Signal(VB + 1)
        s_ib = Signal(VB + 1)
        s_eb = Signal(VB + 1)
        s_o = Signal(VB + 1)
        s_ha = Signal(SW + VB)
        s_hb = Signal(SW + VB)
        s_rfa = Signal()
        s_rfb = Signal()
        rlevel = Signal(2)
        emerg = Signal(2)

        self.dbg = dict(s_ia=s_ia, s_ib=s_ib, s_ea=s_ea, s_eb=s_eb, s_o=s_o, sw_w=sw_w, s_lo=s_lo, s_ha=s_ha, s_hb=s_hb, sbra=sbr.addr, sbrd=sbr.data, bv=bv, s_src=s_src, sorted_=sorted_, mq=mq, mi=mi, mj=mj, hk=hk, xl=xl, dl=dl, tlen=tlen, free=free, lbd=lbd, nlearn=nlearn, acnt=acnt,
                        maxlvl=maxlvl, uip=uip, since=since, ema_fast=ema_fast, ema_slow=ema_slow)

        # ------------------------------------------------------------ helpers
        def var(lit):
            return lit[1:]

        def go(name):
            m.d.sync += st.eq(S[name])

        def go_sig(sig):
            m.d.sync += st.eq(sig)

        def aw_half(h, x):
            x18 = Signal(18)
            m.d.comb += [x18.eq(x), aw_.addr.eq(h >> 1), aw_.data.eq(Cat(x18, x18)),
                         aw_.en.eq(Mux(h[0], 0b10, 0b01))]

        def aw_word(a, lo, hi):
            lo18, hi18 = Signal(18), Signal(18)
            m.d.comb += [lo18.eq(lo), hi18.eq(hi), aw_.addr.eq(a),
                         aw_.data.eq(Cat(lo18, hi18)), aw_.en.eq(0b11)]

        def aw_full(a, d):
            m.d.comb += [aw_.addr.eq(a), aw_.data.eq(d), aw_.en.eq(0b11)]

        def vi_write(v, asg, val, ph, lvl):
            m.d.comb += [vw.addr.eq(v), vw.data.eq(Cat(asg, val, ph, lvl)), vw.en.eq(1)]

        def wr(port, addr, data):
            m.d.comb += [port.addr.eq(addr), port.data.eq(data), port.en.eq(1)]

        vi_asg = vr.data[0]
        vi_val = vr.data[1]
        vi_ph = vr.data[2]
        vi_lvl = vr.data[3:3 + VB]
        vi_seen = vr.data[3 + VB]
        SEEN = 1 << (3 + VB)

        def lit_false(lit):   # uses vr.data: literal is false
            return vi_asg & (vi_val == lit[0])

        def lit_true(lit):
            return vi_asg & (vi_val != lit[0])

        def assign(lit, lvl, reason):
            vi_write(var(lit), 1, ~lit[0], ~lit[0], lvl)
            wr(rw, var(lit), reason)
            wr(tw, tlen, lit)
            m.d.sync += tlen.eq(tlen + 1)

        def link(a, l0, l1, ret):
            m.d.sync += [lk_a.eq(a), lk_l0.eq(l0), lk_l1.eq(l1), lk_ret.eq(S[ret])]
            go("LK0")

        def advance(ptr, addr=True):
            # move to watch pointer ptr: start reading its literal word now
            if addr == "hr":
                m.d.comb += ar_dsel.eq(2)
            elif addr:
                m.d.comb += ar_reg.eq(ptr[1:])
            m.d.sync += [cur.eq(ptr), cw1.eq(ptr[1:] + 1)]
            go("PC1")   # PC1 handles the end of the list (cur == 0)

        def backtrack(target, ret):
            m.d.sync += [bt_target.eq(target), bt_ret.eq(S[ret])]
            go("B0")

        def levstamp_check():
            with m.If(newlow & (lr.data != conflicts[:9])):
                wr(lw, lvl_l, conflicts[:9])
                with m.If(lbd != 63):
                    m.d.sync += lbd.eq(lbd + 1)

        def u8(x):
            t = Signal(SCB)
            m.d.comb += t.eq(x)
            return t

        def lpos(base, k):
            # halfword address of literal k of the clause at word base:
            # word base = lits 0,1; word base+1 = next pointers; then lits 2..
            r = Signal(AW + 3)
            m.d.comb += r.eq(Mux(k < 2, Cat(k[0], base), Cat(C(0, 1), base) + 2 + k))
            return r

        def nxt_hk(h, base):
            r = Signal(AW + 1)
            m.d.comb += r.eq(Mux(h == Cat(C(1, 1), base), h + 3, h + 1))
            return r

        cur_w = cur[1:]
        cur_s = cur[0]
        # arena read address: register-derived part (ar_reg) and BRAM-data
        # sources kept apart so synthesis cannot put adders after BRAM outputs
        ar_reg = Signal(AW)
        ar_dsel = Signal(2)
        m.d.comb += ar.addr.eq(Mux(ar_dsel[1], Mux(ar_dsel[0], rr.data, hr.data[1:]),
                                   Mux(ar_dsel[0], Mux(cur[0], ar.data[18:], ar.data[:18])[1:PW],
                                       ar_reg)))
        lane_lo = ar.data[:18]
        lane_hi = ar.data[18:]

        # ------------------------------------------------------------ outputs
        m.d.comb += [
            self.result.eq(res),
            self.info.eq(conflicts),
            self.model_val.eq(vr.data[1]),
        ]

        with m.If(self.start):
            m.d.sync += start_pend.eq(1)

        with m.Switch(st):
            # ======================================================== clear
            with m.Case(S["CLEAR"]):
                m.d.comb += self.idle.eq(1)
                wr(hw, cl_i, 0)
                wr(vw, cl_i[:VB], 0)
                wr(lw, cl_i[:VB], 0)
                m.d.sync += cl_i.eq(cl_i + 1)
                with m.If(cl_i == 2 * V - 1):
                    go("LOAD")
                m.d.sync += [free.eq(1), tlen.eq(0), unsat_f.eq(0), reject_f.eq(0),
                             ld_cnt.eq(0), ld_ovf.eq(0), res.eq(0)]

            # ======================================================== load
            with m.Case(S["LOAD"]):
                m.d.comb += [self.idle.eq(1), self.load_ready.eq(1)]
                d = self.load_data
                mag = Signal(32)
                m.d.comb += mag.eq(Mux(d < 0, -d, d))
                lit = Signal(LW)
                m.d.comb += lit.eq(Cat(d < 0, mag[:VB]))
                h = Signal(AW + 3)
                m.d.comb += h.eq(lpos(free, ld_cnt))
                # unit-clause check reads vinfo of the first literal
                m.d.comb += vr.addr.eq(var(ld_l0))
                with m.If(self.load_valid):
                    with m.If(d != 0):
                        with m.If(h < 2 * A):
                            aw_half(h, lit)
                        with m.Else():
                            m.d.sync += ld_ovf.eq(1)
                        with m.If(ld_cnt == 0):
                            m.d.sync += ld_l0.eq(lit)
                        with m.If(ld_cnt == 1):
                            m.d.sync += ld_l1.eq(lit)
                        m.d.sync += [ld_last.eq(lit), ld_cnt.eq(ld_cnt + 1)]
                    with m.Else():
                        with m.If(ld_cnt == 0):
                            m.d.sync += unsat_f.eq(1)
                        with m.Elif(ld_cnt == 1):
                            m.d.sync += ld_cnt.eq(0)
                            go("LUNIT1")
                        with m.Elif(ld_ovf):
                            m.d.sync += [reject_f.eq(1), ld_cnt.eq(0), ld_ovf.eq(0)]
                        with m.Else():
                            go("LEND")
                with m.Elif(start_pend):
                    m.d.sync += start_pend.eq(0)
                    go("START0")

            with m.Case(S["LUNIT1"]):
                with m.If(~vi_asg):
                    assign(ld_l0, 0, 0)
                with m.Elif(vi_val == ld_l0[0]):
                    m.d.sync += unsat_f.eq(1)
                go("LOAD")

            with m.Case(S["LEND"]):
                aw_half(lpos(free, ld_cnt - 1), ld_last | END)
                link(free, ld_l0, ld_l1, "LDONE")

            with m.Case(S["LDONE"]):
                m.d.sync += [free.eq(free + 1 + ((ld_cnt + 1) >> 1)), ld_cnt.eq(0)]
                go("LOAD")

            # ======================================================== link
            with m.Case(S["LK0"]):
                m.d.comb += hr.addr.eq(lk_l0)
                go("LK1")
            with m.Case(S["LK1"]):
                aw_half(Cat(C(0, 1), lk_a + 1), hr.data)
                wr(hw, lk_l0, Cat(C(0, 1), lk_a))
                go("LK2")
            with m.Case(S["LK2"]):
                m.d.comb += hr.addr.eq(lk_l1)
                go("LK3")
            with m.Case(S["LK3"]):
                aw_half(Cat(C(1, 1), lk_a + 1), hr.data)
                wr(hw, lk_l1, Cat(C(1, 1), lk_a))
                go_sig(lk_ret)

            # ======================================================== start
            with m.Case(S["START0"]):
                m.d.sync += [
                    lstart.eq(free), vi_i.eq(1),
                    n.eq(self.nvars[:VB]),
                    conflicts.eq(0), since.eq(0), emerg.eq(0), ema_fast.eq(0), ema_slow.eq(0),
                    stable.eq(0), mode_len.eq(self.mode), next_switch.eq(self.mode), lu.eq(1), lv.eq(1),
                    rlimit.eq(self.luby_unit), next_reduce.eq(self.reduce_first),
                    red_int.eq(self.reduce_first),
                ]
                with m.If(reject_f | ((A - free) < (self.nvars[:VB] >> 1) + 64)):
                    go("REJECT")
                with m.Elif(unsat_f):
                    m.d.sync += res.eq(2)
                    go("DONE")
                with m.Else():
                    go("VINIT")

            with m.Case(S["VINIT"]):
                with m.If(vi_i > n):
                    m.d.sync += [first.eq(Mux(n == 0, 0, 1)), last.eq(n), search.eq(n),
                                 search_stamp.eq(n), stampctr.eq(n), qhead.eq(0), dl.eq(0)]
                    go("P0")
                with m.Else():
                    wr(pw, vi_i, vi_i - 1)
                    wr(nw, vi_i, Mux(vi_i == n, 0, vi_i + 1))
                    wr(stw, vi_i, vi_i)
                    m.d.sync += vi_i.eq(vi_i + 1)

            # ======================================================== BCP
            with m.Case(S["P0"]):
                m.d.comb += tr.addr.eq(qhead)
                with m.If(qhead == tlen):
                    go("D0")
                with m.Else():
                    go("P1")
            with m.Case(S["P1"]):
                m.d.comb += hr.addr.eq(tr.data ^ 1)
                m.d.sync += [fl.eq(tr.data ^ 1), prev.eq(0)]
                go("P2")
            with m.Case(S["P2"]):
                advance(hr.data, "hr")
            with m.Case(S["PC1"]):
                o = Mux(cur_s, lane_lo, lane_hi)
                m.d.comb += [vr.addr.eq(var(o[:LW])), ar_reg.eq(cw1),
                             tr.addr.eq(qhead + 1)]
                m.d.sync += [oth.eq(o[:LW]), lk_end.eq(lane_hi[16])]  # lk_end: len==2
                with m.If(cur == 0):
                    m.d.sync += qhead.eq(qhead + 1)
                    go("P0")
                with m.Else():
                    go("PC2")
            with m.Case(S["PC2"]):
                nv = Mux(cur_s, lane_hi, lane_lo)[:PW]
                m.d.sync += [nxt.eq(nv), oth_false.eq(lit_false(oth))]
                m.d.sync += [hk.eq(Cat(C(0, 1), cur_w) + 4), hkw2.eq(cur_w + 3)]
                # speculatively read the next watch's literal word (timing:
                # the arena address must not depend on vinfo data)
                m.d.comb += ar_dsel.eq(1)
                with m.If(lit_true(oth)):
                    m.d.sync += prev.eq(cur)
                    advance(nv, False)
                with m.Elif(lk_end):   # binary clause: no replacement possible
                    with m.If(lit_false(oth)):
                        m.d.sync += confl.eq(cur_w)
                        go("CF0")
                    with m.Else():
                        assign(oth, dl, cur_w)
                        m.d.sync += prev.eq(cur)
                        advance(nv, False)
                with m.Else():
                    go("SC0")
            with m.Case(S["SC0"]):
                m.d.comb += ar_reg.eq(hk[1:])
                go("SC1")
            with m.Case(S["SC1"]):
                x = Mux(hk[0], lane_hi, lane_lo)
                m.d.comb += [vr.addr.eq(var(x[:LW])), ar_reg.eq(hk[1:])]   # hk even here
                m.d.sync += [lk.eq(x[:LW]), lk_end.eq(x[16])]
                go("SC2")
            with m.Case(S["SC2"]):
                # pipelined scan: evaluate lk (vinfo now valid) while the arena
                # word holding the next literal (hk+1) arrives.
                hk1 = Signal(AW + 1)
                m.d.comb += hk1.eq(hk + 1)
                x = Mux(hk1[0], lane_hi, lane_lo)
                m.d.comb += [vr.addr.eq(var(x[:LW])),
                             ar_reg.eq(Mux(lk_end, nxt[1:], hkw2))]
                with m.If(~lit_false(lk)):
                    go("F0")
                with m.Elif(lk_end):
                    with m.If(oth_false):
                        m.d.sync += confl.eq(cur_w)
                        go("CF0")
                    with m.Else():
                        assign(oth, dl, cur_w)
                        m.d.sync += prev.eq(cur)
                        advance(nxt, False)
                with m.Else():
                    m.d.sync += [lk.eq(x[:LW]), lk_end.eq(x[16]), hk.eq(hk1), hkw2.eq((hk + 3) >> 1)]
            with m.Case(S["F0"]):
                aw_half(Cat(cur_s, cur_w), lk)
                m.d.comb += hr.addr.eq(lk)
                go("F1")
            with m.Case(S["F1"]):
                m.d.sync += hl.eq(hr.data)
                aw_half(hk, fl | Mux(lk_end, END, 0))
                go("F2")
            with m.Case(S["F2"]):
                aw_half(cur + 2, hl)
                wr(hw, lk, cur)
                go("F3")
            with m.Case(S["F3"]):
                with m.If(prev == 0):
                    wr(hw, fl, nxt)
                with m.Else():
                    aw_half(prev + 2, nxt)
                advance(nxt)

            # ======================================================== decide
            with m.Case(S["D0"]):
                m.d.comb += [vr.addr.eq(search), pr.addr.eq(search), str_.addr.eq(search)]
                m.d.sync += dv.eq(search)
                ema_r = (since >= 50) & (ema_fast > ema_slow + (ema_slow >> 2))
                luby_r = since >= rlimit
                if self.mode:
                    do_restart = Mux(stable, luby_r, ema_r)
                    switch = conflicts >= next_switch
                else:
                    do_restart = ema_r if self.ema else luby_r
                    switch = C(0, 1)
                with m.If(switch):
                    m.d.sync += [stable.eq(~stable), mode_len.eq(mode_len << 1),
                                 next_switch.eq(conflicts + (mode_len << 1)), since.eq(0)]
                    with m.If(~stable):
                        m.d.sync += [lu.eq(1), lv.eq(1), rlimit.eq(self.luby_unit)]
                    go("D0")
                with m.Elif(do_restart):
                    go("RS0")
                with m.Elif(search == 0):
                    m.d.sync += res.eq(1)
                    go("DONE")
                with m.Else():
                    go("DS")
            with m.Case(S["DS"]):
                m.d.comb += [vr.addr.eq(pr.data), pr.addr.eq(pr.data), str_.addr.eq(pr.data)]
                with m.If(vi_asg):
                    m.d.sync += dv.eq(pr.data)
                    with m.If(pr.data == 0):
                        m.d.sync += res.eq(1)
                        go("DONE")
                with m.Else():
                    m.d.sync += [search.eq(dv), search_stamp.eq(str_.data), dl.eq(dl + 1)]
                    vi_write(dv, 1, vi_ph, vi_ph, dl + 1)
                    wr(tw, tlen, Cat(~vi_ph, dv))
                    wr(rw, dv, 0)
                    m.d.sync += tlen.eq(tlen + 1)
                    go("P0")

            # ======================================================== restart
            with m.Case(S["RS0"]):
                m.d.sync += since.eq(0)
                with m.If((lu & -lu) == lv):
                    m.d.sync += [lu.eq(lu + 1), lv.eq(1), rlimit.eq(self.luby_unit)]
                with m.Else():
                    m.d.sync += [lv.eq(lv << 1), rlimit.eq(rlimit << 1)]
                backtrack(0, "RS1")
            with m.Case(S["RS1"]):
                with m.If(conflicts >= next_reduce):
                    m.d.sync += [red_int.eq(red_int + self.reduce_inc), rlevel.eq(0), emerg.eq(0),
                                 next_reduce.eq(conflicts + red_int + self.reduce_inc),
                                 cl_i.eq(0)]
                    go("RD0")
                with m.Else():
                    go("P0")

            # ======================================================== backtrack
            with m.Case(S["B0"]):
                m.d.comb += tr.addr.eq(tlen - 1)
                with m.If(tlen == 0):
                    go("BEND")
                with m.Else():
                    go("B1")
            with m.Case(S["B1"]):
                m.d.comb += [vr.addr.eq(var(tr.data)), str_.addr.eq(var(tr.data))]
                m.d.sync += bt_lit.eq(tr.data)
                go("B2")
            with m.Case(S["B2"]):
                with m.If(vi_lvl <= bt_target):
                    go("BEND")
                with m.Else():
                    vi_write(var(bt_lit), 0, vi_val, ~bt_lit[0], vi_lvl)
                    m.d.sync += tlen.eq(tlen - 1)
                    with m.If(str_.data > search_stamp):
                        m.d.sync += [search.eq(var(bt_lit)), search_stamp.eq(str_.data)]
                    go("B0")
            with m.Case(S["BEND"]):
                m.d.sync += [qhead.eq(tlen), dl.eq(bt_target)]
                go_sig(bt_ret)

            # ======================================================== conflict
            with m.Case(S["CF0"]):
                with m.If(dl == 0):
                    m.d.sync += res.eq(2)
                    go("DONE")
                with m.Else():
                    m.d.sync += [conflicts.eq(conflicts + 1), since.eq(since + 1)]
                    with m.If((A - free) < (n >> 1) + 8):
                        m.d.sync += [cl_i.eq(0), rlevel.eq(Mux(emerg == 2, 2, emerg + 1)),
                                     emerg.eq(Mux(emerg == 2, 2, emerg + 1))]
                        backtrack(0, "RD0")
                    with m.Else():
                        m.d.sync += [an_base.eq(free + 1), nlearn.eq(1), maxlvl.eq(0),
                                     maxpos.eq(1), lbd.eq(1), pathc.eq(0), idx.eq(tlen - 1),
                                     pv.eq(0), c.eq(confl), acnt.eq(0), newlow.eq(0)]
                        go("AN_CL")
            with m.Case(S["AN_CL"]):
                with m.If(c >= lstart):
                    aw_word(c - 1, 0, 1)
                    m.d.comb += aw_.en.eq(0b10)
                m.d.comb += ar_reg.eq(c)
                m.d.sync += [hk.eq(Cat(C(0, 1), c)), nhk_r.eq(Cat(C(1, 1), c))]
                go("AN_L1")
            with m.Case(S["AN_L1"]):
                x = Mux(hk[0], lane_hi, lane_lo)
                m.d.comb += [vr.addr.eq(var(x[:LW])), str_.addr.eq(var(x[:LW]))]
                m.d.sync += [q.eq(x[:LW]), qend.eq(x[16])]
                go("AN_L2")
            with m.Case(S["AN_L2"]):
                v = var(q)
                m.d.comb += [lr.addr.eq(vi_lvl), ar_reg.eq(nhk_r[1:])]
                m.d.sync += [lvl_l.eq(vi_lvl), newlow.eq(0), hk.eq(nhk_r), nhk_r.eq(nxt_hk(nhk_r, c))]
                with m.If((v != pv) & ~vi_seen & (vi_lvl != 0)):
                    wr(vw, v, vr.data | SEEN)
                    wr(anw, acnt, v)
                    with m.If(acnt < SORT_CAP):
                        wr(sbw, acnt, Cat(v, str_.data))
                    m.d.sync += acnt.eq(acnt + 1)
                    with m.If(vi_lvl == dl):
                        m.d.sync += pathc.eq(pathc + 1)
                    with m.Else():
                        aw_half(lpos(an_base, nlearn), q)
                        m.d.sync += nlearn.eq(nlearn + 1)
                with m.If(qend):
                    go("AN_L3")
                with m.Else():
                    go("AN_L1")
            with m.Case(S["AN_L3"]):
                go("AN_T0")
            with m.Case(S["AN_T0"]):
                m.d.comb += tr.addr.eq(idx)
                go("AN_T1")
            with m.Case(S["AN_T1"]):
                m.d.comb += vr.addr.eq(var(tr.data))
                m.d.sync += p_lit.eq(tr.data)
                go("AN_T2")
            with m.Case(S["AN_T2"]):
                m.d.comb += [rr.addr.eq(var(p_lit)), tr.addr.eq(idx - 1)]
                m.d.sync += idx.eq(idx - 1)
                with m.If(vi_seen):
                    m.d.sync += [pv.eq(var(p_lit)), pathc.eq(pathc - 1)]
                    with m.If(pathc == 1):
                        go("AN_FIN")
                    with m.Else():
                        go("AN_R")
                with m.Else():
                    go("AN_T1")
            with m.Case(S["AN_R"]):
                m.d.sync += c.eq(rr.data)
                go("AN_CL")
            with m.Case(S["AN_FIN"]):
                m.d.sync += [uip.eq(p_lit ^ 1), bj.eq(0), mi.eq(1), mj.eq(1), maxlvl.eq(0),
                             hq_r.eq(Cat(C(1, 1), an_base)),
                             maxpos.eq(1), lbd.eq(1)]
                go("MN1")

            # ================================================ minimization
            # drop learned literal q if every other literal of reason(q) is
            # seen or at level 0; recompute maxlvl/maxpos/lbd on kept ones.
            hq = hq_r      # = lpos(an_base, mi)
            with m.Case(S["MN1"]):
                m.d.comb += ar_reg.eq(hq[1:])
                with m.If(mi == nlearn):
                    go("MNEND")
                with m.Else():
                    go("MN2")
            with m.Case(S["MN2"]):
                x = Mux(hq[0], lane_hi, lane_lo)
                m.d.comb += [vr.addr.eq(var(x[:LW])), rr.addr.eq(var(x[:LW]))]
                m.d.sync += mq.eq(x[:LW])
                go("MN3")
            with m.Case(S["MN3"]):
                m.d.sync += [mqlvl.eq(vi_lvl), hk.eq(Cat(C(0, 1), rr.data)), mr.eq(rr.data)]
                m.d.comb += ar_dsel.eq(3)
                with m.If(rr.data == 0):
                    go("MK0")
                with m.Else():
                    go("MS1")
            with m.Case(S["MS1"]):
                x = Mux(hk[0], lane_hi, lane_lo)
                m.d.comb += [vr.addr.eq(var(x[:LW])),
                             ar_reg.eq(mr)]          # hk == 2*mr: next lit is lane 1
                m.d.sync += [xl.eq(x[:LW]), xend.eq(x[16]), msw.eq(mr + 2)]
                go("MS2")
            with m.Case(S["MS2"]):
                hk1 = nxt_hk(hk, mr)
                x = Mux(hk1[0], lane_hi, lane_lo)
                m.d.comb += [vr.addr.eq(var(x[:LW])),
                             ar_reg.eq(msw)]
                with m.If((var(xl) != var(mq)) & ~vi_seen & (vi_lvl != 0)):
                    go("MK0")
                with m.Elif(xend):
                    m.d.sync += [mi.eq(mi + 1), hq_r.eq(lpos(an_base, mi + 1))]
                    go("MN1")
                with m.Else():
                    m.d.sync += [xl.eq(x[:LW]), xend.eq(x[16]), hk.eq(hk1),
                                 msw.eq(nxt_hk(nxt_hk(hk1, mr), mr)[1:])]
            with m.Case(S["MK0"]):
                aw_half(lpos(an_base, mj), mq)
                m.d.comb += lr.addr.eq(mqlvl)
                m.d.sync += lastlit.eq(mq)
                with m.If(mj == 1):
                    m.d.sync += firstlit.eq(mq)
                with m.If(mqlvl > maxlvl):
                    m.d.sync += [maxlvl.eq(mqlvl), maxpos.eq(mj), maxlit.eq(mq)]
                go("MK1")
            with m.Case(S["MK1"]):
                with m.If(lr.data != conflicts[:9]):
                    wr(lw, mqlvl, conflicts[:9])
                    with m.If(lbd != 63):
                        m.d.sync += lbd.eq(lbd + 1)
                m.d.sync += [mi.eq(mi + 1), mj.eq(mj + 1), hq_r.eq(lpos(an_base, mi + 1))]
                go("MN1")
            with m.Case(S["MNEND"]):
                m.d.sync += [nlearn.eq(mj), sw_w.eq(1), s_src.eq(0), s_lo.eq(0),
                             sorted_.eq(acnt <= SORT_CAP)]
                with m.If(acnt <= SORT_CAP):
                    go("MR0")
                with m.Else():
                    go("BU0")

            # ================================================ merge sort
            # bottom-up merge sort of sortbuf[0..acnt) by stamp, ping-pong
            # between the two halves; 1 element per cycle.
            with m.Case(S["MR0"]):
                with m.If(sw_w >= acnt):
                    go("BU0")
                with m.Elif(s_lo >= acnt):
                    m.d.sync += [s_src.eq(~s_src), sw_w.eq(sw_w << 1), s_lo.eq(0)]
                with m.Else():
                    ea = Mux(s_lo + sw_w < acnt, s_lo + sw_w, acnt)
                    eb = Mux(s_lo + (sw_w << 1) < acnt, s_lo + (sw_w << 1), acnt)
                    m.d.sync += [s_ia.eq(s_lo), s_ea.eq(ea), s_ib.eq(ea), s_eb.eq(eb),
                                 s_o.eq(s_lo), s_rfa.eq(1), s_rfb.eq(0)]
                    m.d.comb += sbr.addr.eq(Cat(u8(s_lo), s_src))
                    go("MR1")
            with m.Case(S["MR1"]):
                m.d.comb += sbr.addr.eq(Cat(u8(s_ib), s_src))
                m.d.sync += [s_rfa.eq(0), s_rfb.eq(1)]
                m.d.sync += s_ha.eq(sbr.data)
                go("MM")
            with m.Case(S["MM"]):
                ha = Mux(s_rfa, sbr.data, s_ha)
                hb = Mux(s_rfb, sbr.data, s_hb)
                m.d.sync += [s_ha.eq(ha), s_hb.eq(hb), s_rfa.eq(0), s_rfb.eq(0)]
                aval = s_ia < s_ea
                bval = s_ib < s_eb
                take_a = aval & (~bval | (ha[VB:] < hb[VB:]))
                with m.If(~aval & ~bval):
                    m.d.sync += s_lo.eq(s_lo + (sw_w << 1))
                    go("MR0")
                with m.Elif(take_a):
                    wr(sbw, Cat(u8(s_o), ~s_src), ha)
                    m.d.comb += sbr.addr.eq(Cat(u8((s_ia + 1)), s_src))
                    m.d.sync += [s_ia.eq(s_ia + 1), s_o.eq(s_o + 1), s_rfa.eq(1)]
                with m.Else():
                    wr(sbw, Cat(u8(s_o), ~s_src), hb)
                    m.d.comb += sbr.addr.eq(Cat(u8((s_ib + 1)), s_src))
                    m.d.sync += [s_ib.eq(s_ib + 1), s_o.eq(s_o + 1), s_rfb.eq(1)]

            # ======================================================== bump
            with m.Case(S["BU0"]):
                m.d.comb += [anr.addr.eq(bj), sbr.addr.eq(Cat(u8(bj), s_src))]
                with m.If(bj == acnt):
                    go("LN0")
                with m.Else():
                    go("BU1")
            with m.Case(S["BU1"]):
                bvar = Mux(sorted_, sbr.data[:VB], anr.data)
                m.d.comb += [pr.addr.eq(bvar), nr.addr.eq(bvar), vr.addr.eq(bvar)]
                m.d.sync += bv.eq(bvar)
                go("BU2")
            with m.Case(S["BU2"]):
                wr(vw, bv, vr.data & ~SEEN)      # clear seen
                with m.If(bv == last):
                    m.d.sync += bj.eq(bj + 1)
                    go("BU0")
                with m.Else():
                    with m.If(pr.data != 0):
                        wr(nw, pr.data, nr.data)
                    with m.Else():
                        m.d.sync += first.eq(nr.data)
                    wr(pw, nr.data, pr.data)
                    go("BU3")
            with m.Case(S["BU3"]):
                wr(pw, bv, last)
                wr(nw, bv, 0)
                wr(stw, bv, stampctr + 1)
                go("BU4")
            with m.Case(S["BU4"]):
                wr(nw, last, bv)
                m.d.sync += [last.eq(bv), stampctr.eq(stampctr + 1), bj.eq(bj + 1)]
                with m.If(stampctr + 1 == SMAX):
                    m.d.sync += [dv.eq(first), rn_i.eq(1)]
                    go("RN1")
                with m.Else():
                    go("BU0")
            with m.Case(S["RN1"]):
                m.d.comb += nr.addr.eq(dv)
                with m.If(dv == 0):
                    m.d.sync += stampctr.eq(rn_i - 1)
                    go("BU0")
                with m.Else():
                    go("RN2")
            with m.Case(S["RN2"]):
                wr(stw, dv, rn_i)
                with m.If(dv == search):
                    m.d.sync += search_stamp.eq(rn_i)
                m.d.sync += [dv.eq(nr.data), rn_i.eq(rn_i + 1)]
                go("RN1")

            # ======================================================== learn
            with m.Case(S["LN0"]):
                lbd_sh = Signal(signed(26))
                dfast = Signal(signed(26))
                dslow = Signal(signed(26))
                m.d.comb += [lbd_sh.eq(lbd << 16), dfast.eq(lbd_sh - ema_fast),
                             dslow.eq(lbd_sh - ema_slow)]
                m.d.sync += [ema_fast.eq(ema_fast + (dfast >> 5)),
                             ema_slow.eq(ema_slow + (dslow >> 12))]
                with m.If(nlearn == 1):
                    m.d.sync += assert_reason.eq(0)
                    backtrack(0, "ASSERT")
                with m.Else():
                    aw_half(Cat(C(1, 1), an_base), maxlit)
                    go("LN1")
            with m.Case(S["LN1"]):
                aw_half(lpos(an_base, maxpos), firstlit)
                go("LN2")
            with m.Case(S["LN2"]):
                fv = Mux(maxpos == nlearn - 1, firstlit, lastlit)
                aw_half(lpos(an_base, nlearn - 1), fv | END)
                go("LN3")
            with m.Case(S["LN3"]):
                aw_half(Cat(C(0, 1), an_base), uip)
                go("LN4")
            with m.Case(S["LN4"]):
                aw_word(an_base - 1, lbd, 1)
                link(an_base, uip, maxlit, "LN5")
            with m.Case(S["LN5"]):
                m.d.sync += [free.eq(an_base + 1 + ((nlearn + 1) >> 1)),
                             assert_reason.eq(an_base)]
                backtrack(maxlvl, "ASSERT")
            with m.Case(S["ASSERT"]):
                assign(uip, dl, assert_reason)
                go("P0")

            # ======================================================== reduce
            with m.Case(S["RD0"]):
                wr(hw, cl_i, 0)
                m.d.sync += cl_i.eq(cl_i + 1)
                with m.If(cl_i == Cat(C(1, 1), n)):
                    m.d.sync += rs.eq(1)
                    go("RO0")
            with m.Case(S["RO0"]):
                m.d.comb += ar_reg.eq(rs)
                with m.If(rs == lstart):
                    m.d.sync += rd.eq(lstart)
                    go("RL0")
                with m.Else():
                    go("RO1")
            with m.Case(S["RO1"]):
                m.d.sync += [r_e1.eq(lane_hi[16]), rs2.eq(rs + 2)]
                link(rs, lane_lo[:LW], lane_hi[:LW], "RO2")
            with m.Case(S["RO2"]):
                m.d.comb += ar_reg.eq(rs2)
                m.d.sync += [rwd.eq(rs2), rwd1.eq(rs2 + 1)]
                with m.If(r_e1):
                    m.d.sync += rs.eq(rs2)
                    go("RO0")
                with m.Else():
                    go("RO3")
            with m.Case(S["RO3"]):
                m.d.comb += ar_reg.eq(rwd1)
                m.d.sync += [rwd.eq(rwd1), rwd1.eq(rwd1 + 1)]
                with m.If(lane_lo[16] | lane_hi[16]):
                    m.d.sync += rs.eq(rwd1)
                    go("RO0")
            with m.Case(S["RL0"]):
                m.d.comb += ar_reg.eq(rs)
                m.d.sync += [rs2.eq(rs + 1), rwd1.eq(rs + 3)]
                with m.If(rs == free):
                    go("RDONE")
                with m.Else():
                    go("RL1")
            with m.Case(S["RL1"]):
                m.d.sync += [r_lbd.eq(lane_lo[:6]),
                             keep.eq(((rlevel == 0) & lane_hi[0]) |
                                     ((rlevel != 2) & (lane_lo[:6] <= self.keep_lbd))),
                             rwd.eq(rs2)]
                m.d.comb += ar_reg.eq(rs2)      # rs + 1
                go("RL2")
            with m.Case(S["RL2"]):
                with m.If(keep):
                    aw_full(rd + (rwd - rs), ar.data)
                with m.If(rwd == rs + 1):
                    # first literal word; the next-pointer word follows it
                    m.d.sync += [r_l0.eq(lane_lo[:LW]), r_l1.eq(lane_hi[:LW])]
                    m.d.comb += ar_reg.eq(rwd1)     # rs + 3
                    with m.If(lane_hi[16]):
                        m.d.sync += rwd.eq(rs + 2)
                        go("RL3")
                    with m.Else():
                        m.d.sync += [rwd.eq(rwd1), rwd1.eq(rwd1 + 1)]
                with m.Else():
                    m.d.comb += ar_reg.eq(rwd1)     # rwd + 1
                    with m.If(lane_lo[16] | lane_hi[16]):
                        go("RL3")
                    with m.Else():
                        m.d.sync += [rwd.eq(rwd1), rwd1.eq(rwd1 + 1)]
            with m.Case(S["RL3"]):
                with m.If(keep):
                    aw_word(rd, r_lbd, 0)
                    link(rd + 1, r_l0, r_l1, "RL4")
                with m.Else():
                    go("RL4")
            with m.Case(S["RL4"]):
                with m.If(keep):
                    m.d.sync += rd.eq(rd + (rwd - rs) + 1)
                m.d.sync += rs.eq(rwd + 1)
                go("RL0")
            with m.Case(S["RDONE"]):
                m.d.sync += [free.eq(rd), qhead.eq(0)]
                go("P0")

            # ======================================================== done
            with m.Case(S["DONE"]):
                m.d.comb += self.done.eq(1)
                go("HALT")
            with m.Case(S["REJECT"]):
                m.d.comb += self.rejected.eq(1)
                go("HALT")
            with m.Case(S["HALT"]):
                m.d.comb += vr.addr.eq(self.model_addr[:VB] + 1)

        with m.If(self.abort):
            m.d.sync += [st.eq(S["CLEAR"]), cl_i.eq(0), start_pend.eq(0), res.eq(0)]

        return m
