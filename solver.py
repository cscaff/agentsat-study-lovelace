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

from amaranth import Elaboratable, Module, Signal, signed, Cat, Mux, Const, C, Array
from amaranth.lib.memory import Memory


# Build parameters (tools/model.py must be run with matching values).
VB = 11          # variable index bits: max_vars = 2**VB - 1 (lead: keep >= 2047)
AW = 15          # arena word-address bits (24K option: AW=15, ADEPTH=24576 -> +16 BRAM)
ADEPTH = 24576   # arena depth in 36-bit words (48 BRAM); need not be a power of 2
SW = 18          # VMTF stamp bits
LUBY_UNIT = 512
REDUCE_FIRST = 2000
REDUCE_INC = 300
KEEP_LBD = 2
EMA = True       # glucose-style EMA restarts (else Luby)
WALK_SHIFT = 9   # probSAT walk budget: (conflicts since last walk) << 9 ticks; 0 = off
WALK_K = 4       # walk at every WALK_K-th periodic reduce (power of 2)
SYM = True       # value-symmetry breaking pre-pass for colouring grids (adds units)
XOR = True       # XOR detection + Gaussian elimination pre-pass (UNSAT proofs only)
MODE = 5000      # alternate focused (EMA) / stable (Luby) phases; first switch after MODE conflicts
SORT_CAP = 256   # analyzed vars are bumped in stamp order when there are <= SORT_CAP

STATES = """CLEAR LOAD LUNIT1 LEND LDONE LK0 LK1 LK2 LK3 START0 VINIT
P0 P1 P2 P3 PCA PCB PCC SC0 SC1 SC2 F0 F1 F2 F3
CF0 AN_CL AN_L1 AN_L2 AN_L3 AN_T0 AN_T1 AN_T2 AN_R AN_FIN
MN0 MN1 MN2 MN3 MN3B MS1 MS2 MK0 MK1 MNEND MG0 MR0 MR1 MR2 MM
BU0 BU1 BU2 BU3 BU4 RN1 RN2 LN0 LN1 LN2 LN3 LN4 LN5 ASSERT
D0 DS RS0 RS1 B0 B1 B2 BEND RD0 RO0 RO1 RO2 RO3 RL0 RL1 RL2 RL3 RL4 RDONE
WK0 WCL WPX0 WPX1 IT_RD IT_LAT IT_LIT C_B F_B T_B T_END T_END2 IT_ADV
BI0 BI1 FS0 FS1 FS1B FS2R FS2 FS3 FS4 FS5 FS5B FS6 FS7 FMUL FPK0 FPK1
FL0 FL1 FR0 FR1 FR2 FO0 FO0B FO1 FO2 FI3 FI4 FD3 FD4 FB WE0 WE1
XW0 XP0 XC0 XC1 XC2 XC3 XCS XC4 XL0 XL1 XL2 XO0 XO1 XO2 XO3 XO4 XO5 XO6 XLN
SY0 SA0 SA1 SA2 SA3 SAE SB0 SB1 SB2 SB3 SB4 SB5 SB6 SB7 SB8 SB9 SU0 SU1
RM0 RB0 RB1 RB2 RB3 RB4 RB5 RB6 CA0 RU0 RU1
XR0 XR1 XE0 XE1 XE2 XE3 XX0 XX1 XX2 XZ0 XZ1 XEND
EB0 EB1 EB2 EP0 EP1 EP2 EP3 EP4 EP5 EP6 EP7 EZ0 EQ0 EQ1 EQ2
DONE REJECT HALT""".split()
S = {name: i for i, name in enumerate(STATES)}
assert len(S) == len(STATES), "duplicate state names"


class Solver(Elaboratable):
    max_vars = 2 ** VB - 1
    max_clauses = ADEPTH
    max_lits = 2 * ADEPTH - 4

    def __init__(self, vb=VB, aw=AW, sw=SW, luby_unit=LUBY_UNIT,
                 reduce_first=REDUCE_FIRST, reduce_inc=REDUCE_INC, keep_lbd=KEEP_LBD, ema=EMA, sort_cap=SORT_CAP,
                 mode=MODE, walk_shift=WALK_SHIFT, walk_k=WALK_K, adepth=None, xor=XOR, sym=SYM):
        self.xor = xor
        self.sym = sym
        self.walk_shift = walk_shift
        self.walk_k = walk_k
        self.adepth = adepth or (ADEPTH if aw == AW else 2 ** aw)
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
        A = self.adepth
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
        _, vr, vw = mem("vinfo", VB + 5, V)      # {best, seen, lvl, phase, val, asg}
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
        # ---- walk state
        ol_lits = Signal(AW + 2)
        ol_cls = Signal(AW + 1)
        xs = Signal(32)
        last_wc = Signal(32)
        nred = Signal(8)
        wlimit = Signal(40)
        ticks = Signal(40)
        wb = Signal(AW + 2)        # halfword base of occurrence lists
        ub = Signal(AW + 2)        # halfword base of unsat list
        wpass = Signal(2)          # 0 count, 1 fill, 2 true-counts
        it_c = Signal(AW + 1)
        it_w = Signal(AW + 1)
        it_first = Signal()
        it_lane = Signal()
        it_d = Signal(36)
        pl = Signal(LW)
        pend = Signal()
        wi = Signal(VB + 2)
        wsum = Signal(AW + 2)
        tcnt = Signal(18)
        nu = Signal(AW + 1)
        bestnu = Signal(AW + 1)
        r_used = Signal()
        fq = Signal(AW)            # clause count-word address (unsat entry)
        fw = Signal(AW + 1)
        flane = Signal()
        ffirst = Signal()
        fwd = Signal(36)
        fk = Signal(6)
        fsum = Signal(24)
        os_ = Signal(AW + 2)
        oe = Signal(AW + 2)
        oa = Signal(AW + 2)        # halfword address of current occurrence entry
        bcnt = Signal(6)
        flit = Signal(LW)
        fend = Signal()
        r16 = Signal(16)
        acc = Signal(40)
        mbit = Signal(5)
        th = Signal(24)
        cum = Signal(24)
        whq = Signal(AW + 1)
        qcnt = Signal(18)
        wdir = Signal()            # 0: occurrences of the new true literal, 1: of the new false one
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

        self.dbg = dict(nu=nu, bestnu=bestnu, ticks=ticks, xs=xs, wlimit=wlimit, ol_lits=ol_lits, ol_cls=ol_cls, fq=fq, flit=flit, th=th, fsum=fsum, s_ia=s_ia, s_ib=s_ib, s_ea=s_ea, s_eb=s_eb, s_o=s_o, sw_w=sw_w, s_lo=s_lo, s_ha=s_ha, s_hb=s_hb, sbra=sbr.addr, sbrd=sbr.data, bv=bv, s_src=s_src, sorted_=sorted_, mq=mq, mi=mi, mj=mj, hk=hk, xl=xl, dl=dl, tlen=tlen, free=free, lbd=lbd, nlearn=nlearn, acnt=acnt,
                        maxlvl=maxlvl, uip=uip, since=since, ema_fast=ema_fast, ema_slow=ema_slow)

        # ---- exactly-one rows state
        eomode = Signal()
        ec = Signal(AW + 1)
        ew = Signal(AW + 1)
        efirst = Signal()
        elane = Signal()
        ed = Signal(36)
        ek = Signal(VB + 2)
        eneg = Signal()
        enext = Signal(AW + 1)
        ei = Signal(7)
        ej = Signal(7)
        ela = Signal(LW)
        elb = Signal(LW)
        eqv = Signal(VB)
        # ---- symmetry pre-pass state
        sy_c = Signal(AW + 1)
        sy_w = Signal(AW + 1)
        sy_first = Signal()
        sy_lane = Signal()
        sy_d = Signal(36)
        sy_p = Signal(VB + 1)
        sy_l = Signal(LW)
        sy_e = Signal()
        sy_neg = Signal()
        sy_rb = Signal(VB + 2)
        sy_C = Signal(VB + 1)
        sy_a = Signal(VB)
        sy_b = Signal(VB)
        sy_rba = Signal(SW)
        sy_cola = Signal(VB)
        sy_rbb2 = Signal(SW + 1)
        sy_la = Signal(LW)
        sy_lb = Signal(LW)
        sy_ptr = Signal(PW)
        sy_steps = Signal(25)
        sy_i = Signal(VB + 1)
        sy_j = Signal(VB + 1)
        sy_base = Signal(VB + 2)
        sy_mode = Signal(2)
        sy_img = Signal()
        sy_R = Signal(VB + 1)
        sy_ri = Signal(VB + 1)
        sy_col = Signal(VB + 1)
        sy_colb = Signal(VB)
        sy_rbbr = Signal(SW)
        # ---- XOR pre-pass state
        xmode = Signal()
        xw_n = Signal(VB - 3)
        xmb = Signal(AW + 2)
        xrow = Signal(AW + 2)
        xprow = Signal(VB + 2)
        xops = Signal(26)
        xc = Signal(AW + 1)
        xc2 = Signal(AW + 1)
        xnext = Signal(AW + 1)
        xk = Signal(3)
        xlit = [Signal(LW, name=f"xl{ii}") for ii in range(5)]
        dl_ = [Signal(LW, name=f"xd{ii}") for ii in range(5)]
        dk = Signal(3)
        dq = Signal(AW)
        xpar = Signal()
        xsv = Signal(VB)
        xmask = Signal(32)
        xdup = Signal()
        xli = Signal()
        xw = Signal(VB - 3)
        xcw = Signal(VB - 3)
        xcol = Signal(VB + 2)
        xpv = Signal(AW)
        xpd = Signal(32)
        # candidate c (literals xlit[0..xk-1])
        xvalid = [Signal(name=f"xvalid{ii}") for ii in range(5)]
        for ii in range(5):
            m.d.comb += xvalid[ii].eq(xk > ii)
        xvs = [x[1:] for x in xlit]
        xdist_c = Signal()
        xdist = C(1, 1)
        for ia in range(5):
            for ib in range(ia + 1, 5):
                xdist = xdist & ~(xvalid[ib] & (xvs[ia] == xvs[ib]))
        m.d.comb += xdist_c.eq(xdist)
        xpar_c = Signal()
        m.d.comb += xpar_c.eq(Cat(*[xlit[ii][0] & xvalid[ii] for ii in range(5)]).xor())
        xsv_c = Signal(VB)
        mn = xvs[0]
        for ii in range(1, 5):
            tt = Signal(VB, name=f"xmin{ii}")
            m.d.comb += tt.eq(Mux(xvalid[ii] & (xvs[ii] < mn), xvs[ii], mn))
            mn = tt
        m.d.comb += xsv_c.eq(mn)
        reqs = []
        for kk in range(2, 6):
            for pp in (0, 1):
                rq = 0
                for pt in range(1 << kk):
                    if bin(pt).count('1') % 2 == pp:
                        rq |= 1 << pt
                reqs.append((kk, pp, rq))
        xreq_c = Signal(32)
        for kk, pp, rq in reqs:
            with m.If((xk == kk) & (xpar == pp)):
                m.d.comb += xreq_c.eq(rq)
        # match of d (literals dl_[0..dk-1]) against c
        dvs = [x[1:] for x in dl_]
        dmatch_c = Signal()
        dpat_c = Signal(5)
        dpar_c = Signal()
        xok = (dk == xk)
        for ia in range(5):
            for ib in range(ia + 1, 5):
                xok = xok & ~((dk > ib) & (dvs[ia] == dvs[ib]))
        patbits = []
        for ii in range(5):
            inset = C(0, 1)
            for qq in range(5):
                hit = xvalid[qq] & (dvs[ii] == xvs[qq])
                inset = inset | hit
            xok = xok & (~(dk > ii) | inset)
        xpat = Signal(5)
        pbits = []
        for qq in range(5):
            bq = C(0, 1)
            for ii in range(5):
                bq = bq | ((dk > ii) & xvalid[qq] & (dvs[ii] == xvs[qq]) & dl_[ii][0])
            pbits.append(bq)
        m.d.comb += [dmatch_c.eq(xok), dpat_c.eq(Cat(*pbits)), dpar_c.eq(Cat(*pbits).xor())]
        # row word xw of the candidate's row
        xrowbits_c = Signal(32)
        rb = Mux(xw == 0, ~xpar, 0)
        for ii in range(5):
            tt = Signal(32, name=f"xrb{ii}")
            m.d.comb += tt.eq(Mux(xvalid[ii] & ((xvs[ii] >> 5) == xw), C(1, 32) << xvs[ii][:5], 0))
            rb = rb | tt
        m.d.comb += xrowbits_c.eq(rb)

        def ctz32(x):
            r = Signal(5)
            for i in reversed(range(32)):
                with m.If(x[i]):
                    m.d.comb += r.eq(i)
            return r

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
        BEST = 1 << (4 + VB)
        vi_best = vr.data[4 + VB]
        # walk weight memory {lit, weight} for the selected clause (<= 64 literals)
        wmem = Memory(shape=LW + 16, depth=64, init=[], attrs={"ram_style": "distributed"})
        m.submodules.wmem = wmem
        wmr, wmw = wmem.read_port(), wmem.write_port()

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
            # move to watch pointer ptr (a register): read its next-pointer word
            if addr:
                m.d.comb += ar_reg.eq(ptr[1:] + 1)
            m.d.sync += cur.eq(ptr)
            go("PCA")   # PCA handles the end of the list (cur == 0)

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
        m.d.comb += ar.addr.eq(ar_reg)
        def xnext_of(x):
            a = Signal(32); b = Signal(32); c2 = Signal(32)
            m.d.comb += [a.eq(x ^ (x << 13)[:32]), b.eq(a ^ (a >> 17)), c2.eq(b ^ (b << 5)[:32])]
            return c2
        xn = xnext_of(xs)
        import math
        WTAB = [max(1, int((0.9 + b) ** -2.06 / 0.9 ** -2.06 * 65535.0)) for b in range(64)]
        wtab = Array([C(w, 16) for w in WTAB])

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
                             ld_cnt.eq(0), ld_ovf.eq(0), res.eq(0), ol_lits.eq(0), ol_cls.eq(0)]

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
                m.d.sync += [free.eq(free + 1 + ((ld_cnt + 1) >> 1)), ld_cnt.eq(0),
                             ol_lits.eq(ol_lits + ld_cnt), ol_cls.eq(ol_cls + 1)]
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
                    lstart.eq(free), vi_i.eq(1), xs.eq(0x12345678), last_wc.eq(0), nred.eq(0),
                    xmode.eq(0), eomode.eq(0),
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
                    m.d.sync += cl_i.eq(0)
                    if self.sym:
                        go("SY0")
                    else:
                        go("VINIT")

            with m.Case(S["VINIT"]):
                with m.If(vi_i > n):
                    m.d.sync += [first.eq(Mux(n == 0, 0, 1)), last.eq(n), search.eq(n),
                                 search_stamp.eq(n), stampctr.eq(n), qhead.eq(0), dl.eq(0)]
                    if self.xor:
                        go("XW0")
                    else:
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
                m.d.sync += cur.eq(hr.data)
                go("P3")
            with m.Case(S["P3"]):
                advance(cur)
            # BCP visit, all arena addresses from registers:
            #   PCA: next-pointer word of cur arrives -> nxt; read cur's literal word
            #   PCB: literal word arrives -> read vinfo(other); speculatively read
            #        the next-pointer word of nxt
            #   PCC: decide cur; if satisfied (or binary unit) move on to nxt whose
            #        next-pointer word is arriving now (2 cycles per visit)
            with m.Case(S["PCA"]):
                m.d.comb += ar_reg.eq(cur_w)
                m.d.sync += nxt.eq(Mux(cur_s, lane_hi, lane_lo)[:PW])
                with m.If(cur == 0):
                    m.d.sync += qhead.eq(qhead + 1)
                    go("P0")
                with m.Else():
                    go("PCB")
            with m.Case(S["PCB"]):
                o = Mux(cur_s, lane_lo, lane_hi)
                m.d.comb += [vr.addr.eq(var(o[:LW])), ar_reg.eq(nxt[1:] + 1)]
                m.d.sync += [oth.eq(o[:LW]), lk_end.eq(lane_hi[16])]  # lk_end: len==2
                go("PCC")
            with m.Case(S["PCC"]):
                nv2 = Mux(nxt[0], lane_hi, lane_lo)[:PW]
                m.d.sync += [oth_false.eq(lit_false(oth)),
                             hk.eq(Cat(C(0, 1), cur_w) + 4), hkw2.eq(cur_w + 3)]
                m.d.comb += ar_reg.eq(nxt[1:])   # speculative: lits word of nxt
                adv = Signal()
                with m.If(lit_true(oth)):
                    m.d.comb += adv.eq(1)
                with m.Elif(lk_end):   # binary clause: no replacement possible
                    with m.If(lit_false(oth)):
                        m.d.sync += confl.eq(cur_w)
                        go("CF0")
                    with m.Else():
                        assign(oth, dl, cur_w)
                        m.d.comb += adv.eq(1)
                with m.Else():
                    go("SC0")
                with m.If(adv):
                    m.d.sync += [prev.eq(cur), cur.eq(nxt), nxt.eq(nv2)]
                    with m.If(nxt == 0):
                        m.d.sync += qhead.eq(qhead + 1)
                        go("P0")
                    with m.Else():
                        go("PCB")
            with m.Case(S["SC0"]):
                m.d.comb += ar_reg.eq(hk[1:])      # word cur_w+2: literals 2,3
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
                             ar_reg.eq(Mux(lk_end, nxt[1:] + 1, hkw2))]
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
                with m.If(rr.data == 0):
                    go("MK0")
                with m.Else():
                    go("MN3B")
            with m.Case(S["MN3B"]):
                m.d.comb += ar_reg.eq(mr)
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
                m.d.sync += [r_lbd.eq(lane_lo[:6]), r_used.eq(lane_hi[0]),
                             keep.eq(((rlevel == 0) & lane_hi[0]) | (rlevel == 3) |
                                     ((rlevel[1] == 0) & (lane_lo[:6] <= self.keep_lbd))),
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
                    aw_word(rd, r_lbd, Mux(rlevel == 3, r_used, 0))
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
                if self.walk_shift:
                    with m.If(rlevel == 0):
                        m.d.sync += nred.eq(nred + 1)
                        with m.If(((nred + 1) & (self.walk_k - 1)) == 0):
                            go("WK0")
                        with m.Else():
                            go("P0")
                    with m.Else():
                        go("P0")
                else:
                    go("P0")

            # ======================================================== walk
            # probSAT on the original clauses, using the free arena for the
            # occurrence lists (entries = clause count-word address) and the
            # unsat list; heads[] holds occurrence offsets; each original
            # clause's next-pointer word holds {wh, true count}.  The walk
            # assignment is the vinfo phase bit, the best one the BEST bit.
            # Afterwards everything is relinked by a keep-all reduce (rlevel 3).
            with m.Case(S["WK0"]):
                m.d.sync += [wlimit.eq((conflicts - last_wc) << self.walk_shift),
                             last_wc.eq(conflicts), ticks.eq(0), nu.eq(0),
                             wb.eq(Cat(C(0, 1), free)), ub.eq(Cat(C(0, 1), free) + ol_lits),
                             cl_i.eq(0)]
                with m.If((A - free) < ((ol_lits + ol_cls) >> 1) + 4):
                    go("P0")
                with m.Else():
                    go("WCL")
            with m.Case(S["WCL"]):      # clear heads (literal counts)
                wr(hw, cl_i, 0)
                m.d.sync += cl_i.eq(cl_i + 1)
                with m.If(cl_i == Cat(C(1, 1), n)):
                    m.d.sync += [wpass.eq(0), it_c.eq(1), it_w.eq(1), it_first.eq(1)]
                    go("IT_RD")
            # ---- original-clause literal iterator (passes 0 count, 1 fill, 2 true counts)
            with m.Case(S["IT_RD"]):
                m.d.comb += ar_reg.eq(it_w)
                with m.If(it_c == lstart):
                    with m.If(wpass == 0):
                        m.d.sync += [wi.eq(0), wsum.eq(0)]
                        go("WPX0")
                    with m.Elif((wpass == 1) & xmode):
                        m.d.sync += cl_i.eq(0)
                        go("XP0")
                    with m.Elif(wpass == 1):
                        m.d.sync += [wpass.eq(2), it_c.eq(1), it_w.eq(1), it_first.eq(1), tcnt.eq(0)]
                    with m.Else():
                        m.d.sync += [wi.eq(1)]
                        go("BI0")
                with m.Else():
                    go("IT_LAT")
            with m.Case(S["IT_LAT"]):
                m.d.sync += [it_d.eq(ar.data), it_lane.eq(0)]
                go("IT_LIT")
            with m.Case(S["IT_LIT"]):
                x = Mux(it_lane, it_d[18:], it_d[:18])
                m.d.sync += [pl.eq(x[:LW]), pend.eq(x[16])]
                m.d.comb += [hr.addr.eq(x[:LW]), vr.addr.eq(var(x[:LW]))]
                with m.Switch(wpass):
                    with m.Case(0):
                        go("C_B")
                    with m.Case(1):
                        go("F_B")
                    with m.Default():
                        go("T_B")
            with m.Case(S["C_B"]):
                wr(hw, pl, hr.data + 1)
                go("IT_ADV")
            with m.Case(S["F_B"]):
                aw_half(wb + hr.data, it_c + 1)
                wr(hw, pl, hr.data + 1)
                go("IT_ADV")
            with m.Case(S["T_B"]):
                tcf = Signal(18)
                m.d.comb += tcf.eq(tcnt + (vi_ph != pl[0]))
                m.d.sync += tcnt.eq(tcf)
                with m.If(pend):
                    go("T_END")
                with m.Else():
                    go("IT_ADV")
            with m.Case(S["T_END"]):
                aw_word(it_c + 1, tcnt, nu)
                m.d.sync += tcnt.eq(0)
                with m.If(tcnt == 0):
                    go("T_END2")
                with m.Else():
                    go("IT_ADV")
            with m.Case(S["T_END2"]):
                aw_half(ub + nu, it_c + 1)
                m.d.sync += nu.eq(nu + 1)
                go("IT_ADV")
            with m.Case(S["IT_ADV"]):
                with m.If(pend):
                    nc = Mux(it_first, it_c + 2, it_w + 1)
                    m.d.sync += [it_c.eq(nc), it_w.eq(nc), it_first.eq(1)]
                    go("IT_RD")
                with m.Elif(it_lane == 0):
                    m.d.sync += it_lane.eq(1)
                    go("IT_LIT")
                with m.Else():
                    m.d.sync += [it_w.eq(Mux(it_first, it_c + 2, it_w + 1)), it_first.eq(0)]
                    go("IT_RD")
            # ---- exclusive prefix sum over heads[0 .. 2n+1]
            with m.Case(S["WPX0"]):
                m.d.comb += hr.addr.eq(wi)
                with m.If(wi == Cat(C(0, 1), n) + 2):
                    m.d.sync += [wpass.eq(1), it_c.eq(1), it_w.eq(1), it_first.eq(1)]
                    go("IT_RD")
                with m.Else():
                    go("WPX1")
            with m.Case(S["WPX1"]):
                wr(hw, wi, wsum)
                m.d.sync += [wsum.eq(wsum + hr.data), wi.eq(wi + 1)]
                go("WPX0")
            # ---- best := walk assignment (all vars), used at start and on improvement
            with m.Case(S["BI0"]):
                m.d.comb += vr.addr.eq(wi)
                with m.If(wi > n):
                    m.d.sync += bestnu.eq(nu)
                    go("FS0")
                with m.Else():
                    go("BI1")
            with m.Case(S["BI1"]):
                wr(vw, wi, Mux(vi_ph, vr.data | BEST, vr.data & ~BEST))
                m.d.sync += wi.eq(wi + 1)
                go("BI0")
            # ---- flip loop
            with m.Case(S["FS0"]):
                mask = Signal(AW + 1)
                nm1 = Signal(AW + 1)
                m.d.comb += nm1.eq(nu - 1)
                sm = nm1
                for sh in (1, 2, 4, 8):
                    t2 = Signal(AW + 1)
                    m.d.comb += t2.eq(sm | (sm >> sh))
                    sm = t2
                m.d.comb += mask.eq(sm)
                jj = Signal(AW + 1)
                m.d.comb += jj.eq(xn & mask)
                m.d.comb += ar_reg.eq((ub + jj) >> 1)
                with m.If((nu == 0) | (ticks >= wlimit)):
                    m.d.sync += wi.eq(1)
                    go("WE0")
                with m.Else():
                    m.d.sync += [xs.eq(xn), oa.eq(ub + jj)]
                    with m.If(jj < nu):
                        go("FS1")
            with m.Case(S["FS1"]):
                m.d.sync += [fq.eq(Mux(oa[0], lane_hi, lane_lo)[:AW]), fk.eq(0), fsum.eq(0)]
                go("FS1B")
            with m.Case(S["FS1B"]):         # read the clause's first literal word (fq - 1)
                m.d.comb += ar_reg.eq(fq - 1)
                m.d.sync += [fw.eq(fq - 1), ffirst.eq(1), flane.eq(0)]
                go("FS2R")
            with m.Case(S["FS2R"]):
                m.d.sync += fwd.eq(ar.data)
                go("FS2")
            with m.Case(S["FS2"]):
                x = Mux(flane, fwd[18:], fwd[:18])
                m.d.sync += [flit.eq(x[:LW]), fend.eq(x[16])]
                m.d.comb += hr.addr.eq((x[:LW] ^ 1) - 1)
                go("FS3")
            with m.Case(S["FS3"]):
                m.d.comb += hr.addr.eq(flit ^ 1)
                m.d.sync += [os_.eq(hr.data), oa.eq(wb + hr.data), bcnt.eq(0)]
                go("FS4")
            with m.Case(S["FS4"]):
                m.d.comb += ar_reg.eq(oa[1:])
                m.d.sync += [oe.eq(hr.data), ticks.eq(ticks + (hr.data - os_))]
                with m.If(hr.data == os_):
                    go("FS7")
                with m.Else():
                    go("FS5")
            with m.Case(S["FS5"]):          # occurrence entry (count-word address) -> register
                m.d.sync += [fq.eq(Mux(oa[0], lane_hi, lane_lo)[:AW]), os_.eq(os_ + 1), oa.eq(oa + 1)]
                go("FS5B")
            with m.Case(S["FS5B"]):
                m.d.comb += ar_reg.eq(fq)
                go("FS6")
            with m.Case(S["FS6"]):
                m.d.comb += ar_reg.eq(oa[1:])
                with m.If((lane_lo == 1) & (bcnt != 63)):
                    m.d.sync += bcnt.eq(bcnt + 1)
                with m.If(os_ == oe):
                    go("FS7")
                with m.Else():
                    go("FS5")
            with m.Case(S["FS7"]):
                wgt = wtab[bcnt]
                wr(wmw, fk, Cat(wgt, flit))
                m.d.sync += [fsum.eq(fsum + wgt), fk.eq(fk + 1)]
                with m.If(fend | (fk == 63)):
                    m.d.sync += [acc.eq(0), mbit.eq(15), r16.eq(xn[:16]), xs.eq(xn)]
                    go("FMUL")
                with m.Elif(flane == 0):
                    m.d.sync += flane.eq(1)
                    go("FS2")
                with m.Else():
                    nw2 = Mux(ffirst, fw + 2, fw + 1)
                    m.d.comb += ar_reg.eq(nw2)
                    m.d.sync += [fw.eq(nw2), ffirst.eq(0), flane.eq(0)]
                    go("FS2R")
            with m.Case(S["FMUL"]):         # th = (r16 * fsum) >> 16, shift-add (no DSP)
                accn = Signal(40)
                m.d.comb += accn.eq((acc << 1) + Mux(r16.bit_select(mbit, 1), fsum, 0))
                m.d.sync += [acc.eq(accn), mbit.eq(mbit - 1)]
                with m.If(mbit == 0):
                    m.d.sync += [th.eq(accn >> 16), fk.eq(0), cum.eq(0)]
                    go("FPK0")
            with m.Case(S["FPK0"]):
                m.d.comb += wmr.addr.eq(fk)
                go("FPK1")
            with m.Case(S["FPK1"]):
                cn = Signal(24)
                m.d.comb += [cn.eq(cum + wmr.data[:16]), wmr.addr.eq(fk + 1)]
                m.d.sync += [cum.eq(cn), fk.eq(fk + 1)]
                with m.If(cn > th):
                    m.d.sync += flit.eq(wmr.data[16:])
                    go("FL0")
            # ---- flip var(flit): flit becomes true
            with m.Case(S["FL0"]):
                m.d.comb += vr.addr.eq(var(flit))
                go("FL1")
            with m.Case(S["FL1"]):
                wr(vw, var(flit), Mux(flit[0], vr.data & ~4, vr.data | 4))
                m.d.comb += hr.addr.eq(flit - 1)
                m.d.sync += wdir.eq(0)
                go("FR0")
            with m.Case(S["FR0"]):          # range of occurrences of the literal (flit or ~flit)
                m.d.comb += hr.addr.eq(flit ^ wdir)
                m.d.sync += [os_.eq(hr.data), oa.eq(wb + hr.data)]
                go("FR1")
            with m.Case(S["FR1"]):
                m.d.comb += ar_reg.eq(oa[1:])
                m.d.sync += [oe.eq(hr.data), ticks.eq(ticks + (hr.data - os_))]
                with m.If(hr.data == os_):
                    go("FR2")
                with m.Else():
                    go("FO0")
            with m.Case(S["FR2"]):          # done with this literal's list
                with m.If(wdir == 0):
                    m.d.comb += hr.addr.eq((flit ^ 1) - 1)
                    m.d.sync += wdir.eq(1)
                    go("FR0")
                with m.Else():
                    go("FB")
            with m.Case(S["FO0"]):          # occurrence entry -> count word (via register)
                m.d.sync += [fq.eq(Mux(oa[0], lane_hi, lane_lo)[:AW]), os_.eq(os_ + 1), oa.eq(oa + 1)]
                go("FO0B")
            with m.Case(S["FO0B"]):
                m.d.comb += ar_reg.eq(fq)
                go("FO1")
            with m.Case(S["FO1"]):
                m.d.sync += [qcnt.eq(lane_lo), whq.eq(lane_hi[:AW + 1])]
                with m.If(wdir == 0):
                    aw_half(Cat(C(0, 1), fq), lane_lo + 1)
                    with m.If(lane_lo == 0):     # becomes satisfied: remove from unsat
                        go("FI3")
                    with m.Else():
                        go("FO2")
                with m.Else():
                    with m.If(lane_lo == 1):     # becomes unsatisfied: append
                        aw_word(fq, 0, nu)
                        go("FD3")
                    with m.Else():
                        aw_half(Cat(C(0, 1), fq), lane_lo - 1)
                        go("FO2")
            with m.Case(S["FO2"]):          # next occurrence
                m.d.comb += ar_reg.eq(oa[1:])
                with m.If(os_ == oe):
                    go("FR2")
                with m.Else():
                    go("FO0")
            with m.Case(S["FI3"]):
                m.d.comb += ar_reg.eq((ub + nu - 1) >> 1)
                m.d.sync += oa.eq(ub + nu - 1)       # (oa reused; restored below)
                go("FI4")
            with m.Case(S["FI4"]):
                last = Signal(AW)
                m.d.comb += last.eq(Mux(oa[0], lane_hi, lane_lo)[:AW])
                aw_half(ub + whq, last)
                m.d.sync += [nu.eq(nu - 1), qcnt.eq(last), oa.eq(wb + os_)]
                go("FD4")      # then write wh(last) = whq
            with m.Case(S["FD4"]):
                with m.If(wdir == 0):
                    aw_half(Cat(C(1, 1), qcnt[:AW]), whq)
                with m.Else():
                    pass
                go("FO2")
            with m.Case(S["FD3"]):
                aw_half(ub + nu, fq)
                m.d.sync += nu.eq(nu + 1)
                go("FO2")
            with m.Case(S["FB"]):
                with m.If(nu < bestnu):
                    m.d.sync += wi.eq(1)
                    go("BI0")
                with m.Else():
                    go("FS0")
            # ---- end: phase := best, then relink everything
            with m.Case(S["WE0"]):
                m.d.comb += vr.addr.eq(wi)
                with m.If(wi > n):
                    m.d.sync += [rlevel.eq(3), cl_i.eq(0)]
                    go("RD0")
                with m.Else():
                    go("WE1")
            with m.Case(S["WE1"]):
                wr(vw, wi, Mux(vi_best, vr.data | 4, vr.data & ~4))
                m.d.sync += wi.eq(wi + 1)
                go("WE0")

            # ======================================================== done
            # ======================================================== XOR / GE pre-pass
            # Mirrors tools/model.py xor_ge().  Runs once after VINIT, before BCP.
            # Occurrence lists come from the walk's count/fill passes (xmode=1);
            # rows (W words of 32 bits, bit v = var v, bit 0 = rhs) live in the
            # free arena from word xmb; reason[] holds the pivot row address per var.
            # The watch lists are rebuilt afterwards by a keep-all reduce (rlevel 3).
            with m.Case(S["XW0"]):
                m.d.sync += [xw_n.eq((n + 32) >> 5), xmb.eq(free + ((ol_lits + 1) >> 1) + 1),
                             wb.eq(Cat(C(0, 1), free)), ub.eq(Cat(C(0, 1), free) + ol_lits),
                             cl_i.eq(0), xops.eq(0), xprow.eq(0)]
                with m.If((A - free) < ((ol_lits + ol_cls) >> 1) + 4):
                    go("P0")
                with m.Else():
                    m.d.sync += xmode.eq(1)
                    go("WCL")
            with m.Case(S["XP0"]):          # clear the pivot table (reason memory)
                wr(rw, cl_i[:VB], 0)
                m.d.sync += cl_i.eq(cl_i + 1)
                with m.If(cl_i[:VB] == n):
                    m.d.sync += [xc.eq(1), xrow.eq(xmb)]
                    go("XC0")
            # ---- read candidate clause c at word xc (up to 5 literals)
            with m.Case(S["XC0"]):
                m.d.comb += ar_reg.eq(xc)
                with m.If(xc == lstart):
                    m.d.sync += ec.eq(1)
                    go("EB0")
                with m.Else():
                    go("XC1")
            with m.Case(S["XC1"]):
                m.d.sync += [xlit[0].eq(lane_lo[:LW]), xlit[1].eq(lane_hi[:LW]), xc2.eq(xc + 2)]
                m.d.comb += ar_reg.eq(xc + 2)
                with m.If(lane_hi[16]):
                    m.d.sync += [xk.eq(2), xnext.eq(xc + 2)]
                    go("XC4")
                with m.Else():
                    go("XC2")
            with m.Case(S["XC2"]):
                m.d.sync += [xlit[2].eq(lane_lo[:LW]), xlit[3].eq(lane_hi[:LW])]
                m.d.comb += ar_reg.eq(xc2 + 1)
                with m.If(lane_lo[16] | lane_hi[16]):
                    m.d.sync += [xk.eq(Mux(lane_lo[16], 3, 4)), xnext.eq(xc2 + 1)]
                    go("XC4")
                with m.Else():
                    go("XC3")
            with m.Case(S["XC3"]):
                m.d.sync += xlit[4].eq(lane_lo[:LW])
                m.d.comb += ar_reg.eq(xc2 + 2)      # unconditional (timing)
                with m.If(lane_lo[16]):
                    m.d.sync += [xk.eq(5), xnext.eq(xc2 + 2)]
                    go("XC4")
                with m.Elif(lane_hi[16]):
                    m.d.sync += xc.eq(xc2 + 2)          # length 6: skip
                    go("XC0")
                with m.Else():
                    m.d.sync += [rwd.eq(xc2 + 2), rwd1.eq(xc2 + 3)]
                    go("XCS")
            with m.Case(S["XCS"]):          # skip a long clause: scan for END
                m.d.comb += ar_reg.eq(rwd1)
                m.d.sync += [rwd.eq(rwd1), rwd1.eq(rwd1 + 1)]
                with m.If(lane_lo[16] | lane_hi[16]):
                    m.d.sync += xc.eq(rwd1)
                    go("XC0")
            with m.Case(S["XC4"]):          # candidate checks
                m.d.sync += [xpar.eq(xpar_c), xsv.eq(xsv_c), xmask.eq(0), xdup.eq(0), xli.eq(0)]
                with m.If(xdist_c):
                    go("XL0")
                with m.Else():
                    m.d.sync += xc.eq(xnext)
                    go("XC0")
            # ---- scan the occurrence lists of literals 2*sv and 2*sv+1
            with m.Case(S["XL0"]):
                m.d.comb += hr.addr.eq(Cat(xli, xsv) - 1)
                go("XL1")
            with m.Case(S["XL1"]):
                m.d.comb += hr.addr.eq(Cat(xli, xsv))
                m.d.sync += [os_.eq(hr.data), oa.eq(wb + hr.data)]
                go("XL2")
            with m.Case(S["XL2"]):
                m.d.comb += ar_reg.eq(oa[1:])
                m.d.sync += oe.eq(hr.data)
                with m.If(hr.data == os_):
                    go("XLN")
                with m.Else():
                    go("XO0")
            with m.Case(S["XO0"]):          # occurrence entry = count-word address d+1
                m.d.sync += dq.eq(Mux(oa[0], lane_hi, lane_lo)[:AW] - 1)
                go("XO1")
            with m.Case(S["XO1"]):
                m.d.comb += ar_reg.eq(dq)
                go("XO2")
            with m.Case(S["XO2"]):
                m.d.sync += [dl_[0].eq(lane_lo[:LW]), dl_[1].eq(lane_hi[:LW])]
                m.d.comb += ar_reg.eq(dq + 2)
                with m.If(lane_hi[16]):
                    m.d.sync += dk.eq(2)
                    go("XO5")
                with m.Else():
                    go("XO3")
            with m.Case(S["XO3"]):
                m.d.sync += [dl_[2].eq(lane_lo[:LW]), dl_[3].eq(lane_hi[:LW])]
                m.d.comb += ar_reg.eq(dq + 3)
                with m.If(lane_lo[16] | lane_hi[16]):
                    m.d.sync += dk.eq(Mux(lane_lo[16], 3, 4))
                    go("XO5")
                with m.Else():
                    go("XO4")
            with m.Case(S["XO4"]):
                m.d.sync += [dl_[4].eq(lane_lo[:LW]), dk.eq(Mux(lane_lo[16], 5, 6))]
                go("XO5")
            with m.Case(S["XO5"]):          # match d against c
                with m.If(dmatch_c):
                    m.d.sync += xmask.eq(xmask | (C(1, 32) << dpat_c))
                    with m.If((dq < xc) & (dpar_c == xpar)):
                        m.d.sync += xdup.eq(1)
                m.d.sync += [os_.eq(os_ + 1), oa.eq(oa + 1)]
                go("XO6")
            with m.Case(S["XO6"]):
                m.d.comb += ar_reg.eq(oa[1:])
                with m.If(os_ == oe):
                    go("XLN")
                with m.Else():
                    go("XO0")
            with m.Case(S["XLN"]):
                with m.If(xli == 0):
                    m.d.sync += xli.eq(1)
                    go("XL0")
                with m.Else():
                    go("XR0")
            # ---- emit row
            with m.Case(S["XR0"]):
                with m.If(xdup | ((xmask & xreq_c) != xreq_c)):
                    m.d.sync += xc.eq(xnext)
                    go("XC0")
                with m.Elif(xrow + xw_n > A):
                    go("XEND")                  # matrix does not fit: no claim
                with m.Else():
                    m.d.sync += xw.eq(0)
                    go("XR1")
            with m.Case(S["XR1"]):
                aw_full(xrow + xw, xrowbits_c)
                m.d.sync += xw.eq(xw + 1)
                with m.If(xw + 1 == xw_n):
                    m.d.sync += xcw.eq(0)
                    go("XE0")
            # ---- eliminate: lowest set variable bit
            with m.Case(S["XE0"]):
                m.d.comb += ar_reg.eq(xrow + xcw)
                go("XE1")
            with m.Case(S["XE1"]):
                xv = Signal(32)
                m.d.comb += xv.eq(ar.data[:32] & Mux(xcw == 0, 0xFFFFFFFE, 0xFFFFFFFF))
                m.d.sync += xcol.eq(Cat(ctz32(xv), xcw))
                with m.If(xv == 0):
                    with m.If(xcw + 1 == xw_n):
                        go("XZ0")               # all variable bits zero
                    with m.Else():
                        m.d.sync += xcw.eq(xcw + 1)
                        go("XE0")
                with m.Else():
                    go("XE2")
            with m.Case(S["XE2"]):
                m.d.comb += rr.addr.eq(xcol)
                go("XE3")
            with m.Case(S["XE3"]):
                with m.If(rr.data == 0):
                    wr(rw, xcol, xrow)          # new pivot
                    m.d.sync += [xrow.eq(xrow + xw_n), xprow.eq(xprow + 1)]
                    with m.If(eomode):
                        m.d.sync += [ec.eq(enext), eomode.eq(0)]
                        go("EB0")
                    with m.Else():
                        m.d.sync += xc.eq(xnext)
                        go("XC0")
                with m.Elif(xops + xw_n > (1 << 24)):
                    go("XEND")                  # effort cap: no claim
                with m.Else():
                    m.d.sync += [xpv.eq(rr.data), xops.eq(xops + xw_n), xw.eq(0)]
                    go("XX0")
            with m.Case(S["XX0"]):          # row ^= pivot row (all W words)
                m.d.comb += ar_reg.eq(xpv + xw)
                go("XX1")
            with m.Case(S["XX1"]):
                m.d.sync += xpd.eq(ar.data[:32])
                m.d.comb += ar_reg.eq(xrow + xw)
                go("XX2")
            with m.Case(S["XX2"]):
                aw_full(xrow + xw, ar.data[:32] ^ xpd)
                m.d.sync += xw.eq(xw + 1)
                with m.If(xw + 1 == xw_n):
                    go("XE0")
                with m.Else():
                    go("XX0")
            with m.Case(S["XZ0"]):          # zero row: rhs decides
                m.d.comb += ar_reg.eq(xrow)
                go("XZ1")
            with m.Case(S["XZ1"]):
                with m.If(ar.data[0]):
                    m.d.sync += res.eq(2)
                    go("DONE")
                with m.Elif(eomode):
                    m.d.sync += [ec.eq(enext), eomode.eq(0)]
                    go("EB0")
                with m.Else():
                    m.d.sync += xc.eq(xnext)
                    go("XC0")
            # ---- exactly-one rows (mirrors the EO loop of tools/model.py xor_ge):
            # all-positive clause, 2 <= k <= 64 literals (buffered in wmem), every
            # pair (a, b) must have the binary (-a v -b), searched in the occurrence
            # list of -a (1 op per entry, same cap); then row XOR(vars) = 1.
            with m.Case(S["EB0"]):
                m.d.comb += ar_reg.eq(ec)
                m.d.sync += [ew.eq(ec), efirst.eq(1), elane.eq(0), ek.eq(0), eneg.eq(0)]
                with m.If(ec == lstart):
                    go("XEND")
                with m.Else():
                    go("EB1")
            with m.Case(S["EB1"]):
                m.d.sync += ed.eq(ar.data)
                go("EB2")
            with m.Case(S["EB2"]):
                x = Mux(elane, ed[18:], ed[:18])
                enw = Signal(AW + 1)
                m.d.comb += [enw.eq(Mux(efirst, ec + 2, ew + 1)), ar_reg.eq(enw)]
                with m.If(ek < 64):
                    wr(wmw, ek[:6], Cat(C(0, 16), x[:LW]))
                with m.If(x[0]):
                    m.d.sync += eneg.eq(1)
                m.d.sync += ek.eq(ek + 1)
                with m.If(x[16]):
                    m.d.sync += [enext.eq(enw), ei.eq(0), ej.eq(1)]
                    with m.If(eneg | x[0] | (ek + 1 < 2) | (ek + 1 > 64)):
                        m.d.sync += ec.eq(enw)
                        go("EB0")
                    with m.Else():
                        go("EP0")
                with m.Elif(elane == 0):
                    m.d.sync += elane.eq(1)
                with m.Else():
                    m.d.sync += [ew.eq(enw), efirst.eq(0), elane.eq(0)]
                    go("EB1")
            with m.Case(S["EP0"]):
                m.d.comb += wmr.addr.eq(ei)
                go("EP1")
            with m.Case(S["EP1"]):
                m.d.comb += wmr.addr.eq(ej)
                m.d.sync += ela.eq(wmr.data[16:] ^ 1)
                go("EP2")
            with m.Case(S["EP2"]):
                m.d.sync += elb.eq(wmr.data[16:] ^ 1)
                m.d.comb += hr.addr.eq(ela - 1)
                with m.If((wmr.data[16:] ^ 1) == ela):          # same literal twice: not distinct
                    m.d.sync += ec.eq(enext)
                    go("EB0")
                with m.Else():
                    go("EP3")
            with m.Case(S["EP3"]):
                m.d.comb += hr.addr.eq(ela)
                m.d.sync += [os_.eq(hr.data), oa.eq(wb + hr.data)]
                go("EP4")
            with m.Case(S["EP4"]):
                m.d.comb += ar_reg.eq(oa[1:])
                m.d.sync += oe.eq(hr.data)
                with m.If(hr.data == os_):
                    m.d.sync += ec.eq(enext)
                    go("EB0")                                   # pair missing
                with m.Else():
                    go("EP5")
            with m.Case(S["EP5"]):                              # occurrence entry -> clause
                m.d.sync += [dq.eq(Mux(oa[0], lane_hi, lane_lo)[:AW] - 1), xops.eq(xops + 1)]
                with m.If(xops + 1 > (1 << 24)):
                    go("XEND")
                with m.Else():
                    go("EP6")
            with m.Case(S["EP6"]):
                m.d.comb += ar_reg.eq(dq)
                m.d.sync += [os_.eq(os_ + 1), oa.eq(oa + 1)]
                go("EP7")
            with m.Case(S["EP7"]):
                oth = Mux(lane_lo[:LW] == ela, lane_hi[:LW], lane_lo[:LW])
                m.d.comb += ar_reg.eq(oa[1:])
                with m.If(lane_hi[16] & (oth == elb)):          # found the binary
                    with m.If(ej + 1 == ek):
                        with m.If(ei + 2 == ek):
                            m.d.sync += xw.eq(0)
                            go("EZ0")                           # all pairs present: emit row
                        with m.Else():
                            m.d.sync += [ei.eq(ei + 1), ej.eq(ei + 2)]
                            go("EP0")
                    with m.Else():
                        m.d.sync += ej.eq(ej + 1)
                        go("EP0")
                with m.Elif(os_ == oe):
                    m.d.sync += ec.eq(enext)
                    go("EB0")                                   # pair missing
                with m.Else():
                    go("EP5")
            with m.Case(S["EZ0"]):                              # space, then zero the row (rhs = 1)
                with m.If(xrow + xw_n > A):
                    go("XEND")
                with m.Else():
                    aw_full(xrow + xw, Mux(xw == 0, 1, 0))
                    m.d.sync += xw.eq(xw + 1)
                    with m.If(xw + 1 == xw_n):
                        m.d.sync += [ei.eq(0), eomode.eq(1)]
                        go("EQ0")
            with m.Case(S["EQ0"]):                              # set the variable bits
                m.d.comb += wmr.addr.eq(ei)
                with m.If(ei == ek):
                    m.d.sync += xcw.eq(0)
                    go("XE0")
                with m.Else():
                    go("EQ1")
            with m.Case(S["EQ1"]):
                ev = wmr.data[17:]                              # var = lit >> 1
                m.d.sync += eqv.eq(ev)
                m.d.comb += ar_reg.eq(xrow + (ev >> 5))
                go("EQ2")
            with m.Case(S["EQ2"]):
                aw_full(xrow + (eqv >> 5), ar.data[:32] | (C(1, 32) << eqv[:5]))
                m.d.sync += ei.eq(ei + 1)
                go("EQ0")
            with m.Case(S["XEND"]):         # consistent / gave up: rebuild watches
                m.d.sync += [xmode.eq(0), eomode.eq(0), rlevel.eq(3), cl_i.eq(0)]
                go("RD0")

            # ======================================================== symmetry pre-pass
            # Value-symmetry breaking for graph-colouring grids (mirrors
            # tools/model.py sym_units, where the soundness argument is given).
            # Pass A: classify clauses; rows (all-positive, same length C >= 3,
            # disjoint, covering 1..n) fill stamp[v] = row base (r*C), vprev[v] =
            # column, vnext[r*C + c] = v; others must be negative binaries.
            # Pass B: each binary (a, b) needs same column, different rows, and the
            # binary of the same rows in column (col+1) mod C (searched in the
            # watch list).  On success units -x(i, j), j > i, are put on the trail.
            # Any failure -> VINIT with nothing added (VINIT reinitialises the
            # VMTF memories used here).
            with m.Case(S["SY0"]):
                with m.If(tlen != 0):
                    go("VINIT")
                with m.Else():
                    wr(stw, cl_i[:VB], SMAX)
                    m.d.sync += cl_i.eq(cl_i + 1)
                    with m.If(cl_i[:VB] == n):
                        m.d.sync += [sy_c.eq(1), sy_rb.eq(0), sy_C.eq(0), sy_steps.eq(0), sy_R.eq(0),
                                     sy_mode.eq(0)]
                        go("SA0")
            with m.Case(S["SA0"]):
                m.d.comb += ar_reg.eq(sy_c)
                m.d.sync += [sy_w.eq(sy_c), sy_first.eq(1), sy_lane.eq(0), sy_p.eq(0)]
                with m.If(sy_c == lstart):
                    go("SAE")
                with m.Else():
                    go("SA1")
            with m.Case(S["SA1"]):
                m.d.sync += sy_d.eq(ar.data)
                go("SA2")
            with m.Case(S["SA2"]):
                x = Mux(sy_lane, sy_d[18:], sy_d[:18])
                neg = Mux(sy_p == 0, x[0], sy_neg)
                m.d.sync += [sy_l.eq(x[:LW]), sy_e.eq(x[16]), sy_neg.eq(neg)]
                m.d.comb += str_.addr.eq(var(x[:LW]))
                with m.If(neg):
                    with m.If(~x[0] | ((sy_p == 0) & x[16]) | ((sy_p == 1) & ~x[16])):
                        go("VINIT")                     # not a negative binary
                    with m.Elif(sy_p == 1):
                        m.d.sync += sy_c.eq(Mux(sy_first, sy_c + 2, sy_w + 1))
                        go("SA0")
                    with m.Else():
                        m.d.sync += [sy_p.eq(1), sy_lane.eq(1)]
                        go("SA2")
                with m.Elif(x[0]):
                    go("VINIT")                         # mixed clause
                with m.Else():
                    go("SA3")
            with m.Case(S["SA3"]):                      # row literal sy_l at position sy_p
                v = var(sy_l)
                nw2 = Signal(AW + 1)
                m.d.comb += [nw2.eq(Mux(sy_first, sy_c + 2, sy_w + 1)),
                             ar_reg.eq(nw2)]               # unconditional (timing)
                with m.If((str_.data != SMAX) | (sy_rb + sy_p > n)):
                    go("VINIT")
                with m.Else():
                    wr(stw, v, sy_rb)
                    wr(pw, v, sy_p)
                    wr(nw, sy_rb + sy_p, v)
                    m.d.sync += sy_p.eq(sy_p + 1)
                    with m.If(sy_e):
                        ln = sy_p + 1
                        with m.If(((sy_C == 0) & (ln < 2)) | ((sy_C != 0) & (ln != sy_C))):
                            go("VINIT")
                        with m.Else():
                            m.d.sync += [sy_C.eq(ln), sy_rb.eq(sy_rb + ln), sy_R.eq(sy_R + 1),
                                         sy_c.eq(Mux(sy_first, sy_c + 2, sy_w + 1))]
                            go("SA0")
                    with m.Elif(sy_lane == 0):
                        m.d.sync += sy_lane.eq(1)
                        go("SA2")
                    with m.Else():
                        m.d.sync += [sy_w.eq(nw2), sy_first.eq(0), sy_lane.eq(0)]
                        go("SA1")
            with m.Case(S["SAE"]):
                with m.If((sy_C == 0) | (sy_rb != n)):
                    go("VINIT")
                with m.Elif(sy_C < 3):
                    go("RM0")                       # column mode needs C >= 3
                with m.Else():
                    m.d.sync += sy_c.eq(1)
                    go("SB0")
            with m.Case(S["SB0"]):
                m.d.comb += ar_reg.eq(sy_c)
                with m.If(sy_c == lstart):
                    m.d.sync += [sy_i.eq(0), sy_base.eq(0), sy_j.eq(1)]
                    go("SU0")
                with m.Else():
                    go("SB1")
            with m.Case(S["SB1"]):
                m.d.sync += [sy_a.eq(var(lane_lo[:LW])), sy_b.eq(var(lane_hi[:LW]))]
                m.d.comb += [str_.addr.eq(var(lane_lo[:LW])), pr.addr.eq(var(lane_lo[:LW]))]
                with m.If(lane_lo[0] == 0):             # row clause: skip it
                    m.d.sync += sy_c.eq(sy_c + 2 + ((sy_C - 1) >> 1))
                    go("SB0")
                with m.Else():
                    go("SB2")
            with m.Case(S["SB2"]):
                m.d.sync += [sy_rba.eq(str_.data), sy_cola.eq(pr.data)]
                m.d.comb += [str_.addr.eq(sy_b), pr.addr.eq(sy_b)]
                go("SB3")
            with m.Case(S["SB3"]):
                c2 = Signal(VB + 1)
                m.d.comb += c2.eq(Mux(sy_cola + 1 == sy_C, 0, sy_cola + 1))
                m.d.comb += nr.addr.eq(sy_rba + c2)
                m.d.sync += sy_rbb2.eq(str_.data + c2)
                with m.If((pr.data != sy_cola) | (str_.data == sy_rba)):
                    go("RM0")                       # not a colouring grid: try row mode
                with m.Else():
                    go("SB4")
            with m.Case(S["SB4"]):
                m.d.sync += sy_la.eq(Cat(C(1, 1), nr.data))
                m.d.comb += nr.addr.eq(sy_rbb2)
                go("SB5")
            with m.Case(S["SB5"]):
                m.d.sync += sy_lb.eq(Cat(C(1, 1), nr.data))
                m.d.comb += hr.addr.eq(sy_la)
                go("SB6")
            with m.Case(S["SB6"]):
                m.d.sync += sy_ptr.eq(hr.data)
                go("SB7")
            with m.Case(S["SB7"]):
                m.d.comb += ar_reg.eq(sy_ptr[1:])
                with m.If(sy_ptr == 0):                 # binary not found
                    with m.If(sy_mode == 0):
                        go("RM0")
                    with m.Else():
                        go("VINIT")
                with m.Elif(sy_steps == (1 << 24)):
                    go("VINIT")                         # effort cap: no claim
                with m.Else():
                    m.d.sync += sy_steps.eq(sy_steps + 1)
                    go("SB8")
            with m.Case(S["SB8"]):
                other = Mux(sy_ptr[0], lane_lo, lane_hi)
                m.d.comb += ar_reg.eq(sy_ptr[1:] + 1)
                with m.If(lane_hi[16] & (other[:LW] == sy_lb)):   # found
                    with m.If(sy_mode == 0):
                        m.d.sync += sy_c.eq(sy_c + 2)
                        go("SB0")
                    with m.Elif(sy_mode == 2):
                        m.d.sync += sy_col.eq(sy_col + 1)
                        go("CA0")
                    with m.Elif(sy_img == 0):
                        m.d.sync += sy_img.eq(1)
                        go("RB4")
                    with m.Else():
                        m.d.sync += sy_c.eq(sy_c + 2)
                        go("RB0")
                with m.Else():
                    go("SB9")
            with m.Case(S["SB9"]):
                m.d.sync += sy_ptr.eq(Mux(sy_ptr[0], lane_hi, lane_lo)[:PW])
                go("SB7")
            # ---- row mode (R17): rows interchangeable, at most one row per column
            with m.Case(S["RM0"]):
                m.d.sync += [sy_c.eq(1), sy_mode.eq(1)]
                with m.If(sy_R < 2):
                    go("VINIT")
                with m.Else():
                    go("RB0")
            with m.Case(S["RB0"]):
                m.d.comb += ar_reg.eq(sy_c)
                with m.If(sy_c == lstart):
                    m.d.sync += [sy_col.eq(0), sy_mode.eq(2)]
                    go("CA0")
                with m.Else():
                    go("RB1")
            with m.Case(S["RB1"]):
                m.d.sync += [sy_a.eq(var(lane_lo[:LW])), sy_b.eq(var(lane_hi[:LW]))]
                m.d.comb += [str_.addr.eq(var(lane_lo[:LW])), pr.addr.eq(var(lane_lo[:LW]))]
                with m.If(lane_lo[0] == 0):             # row clause: skip it
                    m.d.sync += sy_c.eq(sy_c + 2 + ((sy_C - 1) >> 1))
                    go("RB0")
                with m.Else():
                    go("RB2")
            with m.Case(S["RB2"]):
                m.d.sync += [sy_rba.eq(str_.data), sy_cola.eq(pr.data)]
                m.d.comb += [str_.addr.eq(sy_b), pr.addr.eq(sy_b)]
                go("RB3")
            with m.Case(S["RB3"]):
                m.d.sync += [sy_rbbr.eq(str_.data), sy_colb.eq(pr.data), sy_img.eq(0)]
                go("RB4")
            with m.Case(S["RB4"]):
                def sig(b0):
                    sw = Mux(b0 == 0, sy_C, Mux(b0 == sy_C, 0, b0))
                    cy = Mux(b0 + sy_C == n, 0, b0 + sy_C)
                    return Mux(sy_img, cy, sw)
                m.d.comb += nr.addr.eq(sig(sy_rba) + sy_cola)
                m.d.sync += sy_rbb2.eq(sig(sy_rbbr) + sy_colb)
                go("RB5")
            with m.Case(S["RB5"]):
                m.d.sync += sy_la.eq(Cat(C(1, 1), nr.data))
                m.d.comb += nr.addr.eq(sy_rbb2)
                go("RB6")
            with m.Case(S["RB6"]):
                m.d.sync += sy_lb.eq(Cat(C(1, 1), nr.data))
                m.d.comb += hr.addr.eq(sy_la)
                go("SB6")
            with m.Case(S["CA0"]):                      # column AMO: (-x(0,c) v -x(1,c))
                m.d.comb += nr.addr.eq(sy_col)
                m.d.sync += sy_rbb2.eq(sy_C + sy_col)
                with m.If(sy_col == sy_C):
                    m.d.sync += [sy_ri.eq(0), sy_col.eq(0), sy_base.eq(0)]
                    go("RU0")
                with m.Else():
                    go("RB5")
            with m.Case(S["RU0"]):                      # units -x(i,c), c < i or c > C-R+i
                m.d.comb += nr.addr.eq(sy_base + sy_col)
                with m.If(sy_ri == sy_R):
                    go("VINIT")
                with m.Else():
                    go("RU1")
            with m.Case(S["RU1"]):
                with m.If((sy_col < sy_ri) | (sy_col + sy_R > sy_C + sy_ri)):
                    assign(Cat(C(1, 1), nr.data), 0, 0)
                with m.If(sy_col + 1 == sy_C):
                    m.d.sync += [sy_col.eq(0), sy_ri.eq(sy_ri + 1), sy_base.eq(sy_base + sy_C)]
                with m.Else():
                    m.d.sync += sy_col.eq(sy_col + 1)
                go("RU0")
            with m.Case(S["SU0"]):                      # units -x(i, j), j > i
                m.d.comb += nr.addr.eq(sy_base + sy_j)
                with m.If((sy_base >= n) | (sy_i + 1 >= sy_C)):
                    go("VINIT")
                with m.Else():
                    go("SU1")
            with m.Case(S["SU1"]):
                assign(Cat(C(1, 1), nr.data), 0, 0)
                with m.If(sy_j + 1 == sy_C):
                    m.d.sync += [sy_i.eq(sy_i + 1), sy_base.eq(sy_base + sy_C), sy_j.eq(sy_i + 2)]
                with m.Else():
                    m.d.sync += sy_j.eq(sy_j + 1)
                go("SU0")

            with m.Case(S["DONE"]):
                m.d.comb += self.done.eq(1)
                go("HALT")
            with m.Case(S["REJECT"]):
                m.d.comb += self.rejected.eq(1)
                go("HALT")
            with m.Case(S["HALT"]):
                m.d.comb += vr.addr.eq(self.model_addr[:VB] + 1)

        with m.If(self.abort):
            # mode flags must not survive an abort (a pre-pass may end in DONE with them set)
            m.d.sync += [st.eq(S["CLEAR"]), cl_i.eq(0), start_pend.eq(0), res.eq(0),
                         xmode.eq(0), eomode.eq(0)]

        return m
