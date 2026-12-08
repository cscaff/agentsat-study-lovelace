"""Golden model of the hardware CDCL solver in solver.py.

It mirrors the hardware algorithm and data layout exactly (same arena layout,
watch-list order, VMTF order, restarts, reduce), so conflict counts can be
compared with the Amaranth simulation.  It also estimates hardware cycles.

Data layout (arena of 18-bit words):
  Addresses here are halfwords; hardware words are 36 bits = 2 halfwords
  (lane 0 = even halfword).  Clause bases are even.
  original clause at base a: [a]=next0 [a+1]=next1 [a+2..]=lits, last lit has END,
  padded to an even length.
  learned clause: [a-2]=lbd [a-1]=used flag, then the same layout
  watch pointer = a | slot (halfword of the next field); 0 = null.
  literal = 2*var + neg (var 1..nvars).

Usage: python tools/model.py file.cnf [max_conflicts]
"""
import sys

END = 1 << 16
LITMASK = 0xFFFF
USED = 1 << 6
BASE = 2


class Model:
    def __init__(self, nvars, clauses, arena_size=32768, stamp_bits=18,
                 luby_unit=128, reduce_first=2000, reduce_inc=300,
                 keep_lbd=2, minimize=1, ema=1, sortbump=1, sort_cap=256, mode=5000, walk_shift=9, walk_k=4,
                 xor=1, xor_cap=1 << 24, sym=1):
        self.sym, self.sym_n = sym, 0
        self.xor, self.xor_cap = xor, xor_cap
        self.xor_rows = 0
        self.eo_rows = 0
        self.eo_list = []
        self.walk_k = walk_k     # walk at every walk_k-th periodic reduce
        self.nred = 0
        # walk_shift > 0: probSAT walk at periodic reduces, tick budget
        # (conflicts since last walk) << walk_shift
        self.walk_shift = walk_shift
        self.last_walk_conf = 0
        self.xs = 0x12345678
        self.walks = 0
        self.wtab = [max(1, int((0.9 + b) ** -2.06 / 0.9 ** -2.06 * 65535.0)) for b in range(64)]
        # mode > 0: alternate focused (EMA restarts) / stable (Luby restarts) phases,
        # first switch after `mode` conflicts, phase lengths doubling.
        self.mode, self.stable, self.mode_len, self.next_switch = mode, 0, mode, mode
        self.minimize, self.ema, self.sortbump, self.sort_cap = minimize, ema, sortbump, sort_cap
        self.ema_fast = self.ema_slow = 0
        self.n = n = nvars
        self.A = arena_size
        self.SMAX = (1 << stamp_bits) - 1
        self.luby_unit = luby_unit
        self.reduce_inc = reduce_inc
        self.keep_lbd = keep_lbd
        self.arena = [0] * arena_size
        self.heads = [0] * (2 * n + 2)
        self.val = [0] * (n + 1)      # 0 unassigned, 1 assigned
        self.value = [0] * (n + 1)    # assigned polarity: 1 = true (lit 2v)
        self.phase = [0] * (n + 1)    # saved phase (1 = true)
        self.level = [0] * (n + 1)
        self.reason = [0] * (n + 1)
        self.seen = [0] * (n + 1)
        self.levstamp = [0] * (n + 1)
        self.trail = []
        self.qhead = 0
        self.dl = 0
        self.unsat = False
        self.reject = False
        self.cyc = 0
        self.conflicts = 0
        self.decisions = 0
        self.props = 0
        self.restarts = 0
        self.reduces = 0
        self.free = BASE
        self.emerg = 0
        self.orig = []
        self.ol_lits = 0
        for c in clauses:
            self.load_clause(c)
        self.lstart = self.free
        if (self.A >> 1) - (self.free >> 1) < (n >> 1) + 64:
            self.reject = True
        # VMTF queue 1..n, last = n (searched first)
        self.prev = [0] + [i - 1 for i in range(1, n + 1)]
        self.next = [0] + [i + 1 if i < n else 0 for i in range(1, n + 1)]
        self.stamp = list(range(n + 1))
        self.first = 1 if n else 0
        self.last = n
        self.stampctr = n
        self.search = n
        self.search_stamp = n
        self.cyc += n + 4
        # restarts
        self.lu, self.lv = 1, 1
        self.restart_limit = luby_unit
        self.since_restart = 0
        self.next_reduce = reduce_first
        self.reduce_interval = reduce_first

    # ---- helpers
    def litval(self, l):
        """1 true, -1 false, 0 unassigned"""
        v = l >> 1
        if not self.val[v]:
            return 0
        return 1 if self.value[v] != (l & 1) else -1

    def assign(self, l, lvl, reason):
        v = l >> 1
        self.val[v] = 1
        self.value[v] = 1 - (l & 1)
        self.level[v] = lvl
        self.reason[v] = reason
        self.trail.append(l)

    def load_clause(self, c):
        lits = [2 * abs(x) + (x < 0) for x in c]
        if len(lits) == 0:
            self.unsat = True
            return
        if len(lits) == 1:
            l = lits[0]
            lv = self.litval(l)
            if lv == 0:
                self.assign(l, 0, 0)
            elif lv < 0:
                self.unsat = True
            return
        a = self.free
        if a + 2 + len(lits) > self.A:
            self.reject = True
            return
        for i, l in enumerate(lits):
            self.arena[a + 2 + i] = l
        self.arena[a + 1 + len(lits)] |= END
        self.link(a, lits[0], lits[1])
        self.orig.append((a, len(lits)))
        self.ol_lits += len(lits)
        self.free = (a + 3 + len(lits)) & ~1

    def link(self, a, l0, l1):
        self.arena[a] = self.heads[l0]
        self.heads[l0] = a << 1
        self.arena[a + 1] = self.heads[l1]
        self.heads[l1] = (a << 1) | 1

    # ---- BCP
    def propagate(self):
        arena, heads = self.arena, self.heads
        val, value = self.val, self.value
        while self.qhead < len(self.trail):
            p = self.trail[self.qhead]
            fl = p ^ 1
            self.cyc += 3
            prev = 0
            cur = heads[fl]
            while cur:
                a = cur >> 1
                w = cur & 1
                nxt = arena[a + w]
                ow = arena[a + 3 - w]
                other = ow & LITMASK
                ov = other >> 1
                vo = 0 if not val[ov] else (1 if value[ov] != (other & 1) else -1)
                self.cyc += 4
                if vo == 1:
                    prev = cur
                    cur = nxt
                    continue
                found = 0
                k = 2
                if not (arena[a + 3] & END):
                    while True:
                        wk = arena[a + 2 + k]
                        l = wk & LITMASK
                        lv = l >> 1
                        self.cyc += 2
                        if not val[lv] or value[lv] != (l & 1):
                            found = k
                            break
                        if wk & END:
                            break
                        k += 1
                if found:
                    arena[a + 2 + w] = l
                    arena[a + 2 + k] = fl | (wk & END)
                    if prev == 0:
                        heads[fl] = nxt
                    else:
                        arena[(prev >> 1) + (prev & 1)] = nxt
                    arena[a + w] = heads[l]
                    heads[l] = cur
                    self.cyc += 3
                    cur = nxt
                elif vo == -1:
                    return a
                else:
                    self.assign(other, self.dl, a)
                    self.props += 1
                    self.cyc += 1
                    prev = cur
                    cur = nxt
            self.qhead += 1
        return 0

    # ---- VMTF
    def bump(self, v):
        self.cyc += 5
        if v == self.last:
            return
        p, nx = self.prev[v], self.next[v]
        if p:
            self.next[p] = nx
        else:
            self.first = nx
        self.prev[nx] = p  # nx != 0 since v != last
        self.prev[v] = self.last
        self.next[v] = 0
        self.next[self.last] = v
        self.last = v
        self.stampctr += 1
        self.stamp[v] = self.stampctr
        if self.stampctr == self.SMAX:
            self.renumber()

    def renumber(self):
        i = 0
        v = self.first
        while v:
            i += 1
            self.stamp[v] = i
            if v == self.search:
                self.search_stamp = i
            v = self.next[v]
            self.cyc += 2
        self.stampctr = i

    def backtrack(self, lvl):
        t = self.trail
        while t:
            l = t[-1]
            v = l >> 1
            if self.level[v] <= lvl:
                break
            t.pop()
            self.val[v] = 0
            self.phase[v] = 1 - (l & 1)
            if self.stamp[v] > self.search_stamp:
                self.search = v
                self.search_stamp = self.stamp[v]
            self.cyc += 2
        self.qhead = len(t)
        self.dl = lvl
        self.cyc += 3

    # ---- conflict analysis
    def analyze(self, confl):
        arena = self.arena
        an = self.free + 2         # base of new learned clause (header before)
        lp = an + 2                # literal 0 position
        nlearn = 1
        maxlvl = 0
        maxpos = 1
        lbd = 1
        stampid = self.conflicts & 0x1FF
        pathC = 0
        idx = len(self.trail) - 1
        pv = 0
        c = confl
        analyzed = []
        seen, level = self.seen, self.level
        while True:
            if c >= self.lstart:
                arena[c - 1] = 1
            k = c + 2
            self.cyc += 2
            while True:
                w = arena[k]
                q = w & LITMASK
                v = q >> 1
                self.cyc += 2
                if v != pv and not seen[v] and level[v] > 0:
                    seen[v] = 1
                    analyzed.append(v)
                    lv = level[v]
                    if lv == self.dl:
                        pathC += 1
                    else:
                        arena[lp + nlearn] = q
                        if lv > maxlvl:
                            maxlvl = lv
                            maxpos = nlearn
                        if not self.minimize and self.levstamp[lv] != stampid:
                            self.levstamp[lv] = stampid
                            lbd += 1
                        nlearn += 1
                if w & END:
                    break
                k += 1
            while True:
                p = self.trail[idx]
                idx -= 1
                self.cyc += 2
                if seen[p >> 1]:
                    break
            pv = p >> 1
            pathC -= 1
            if pathC == 0:
                break
            c = self.reason[pv]
        uip = p ^ 1
        if self.minimize:
            j, maxlvl, maxpos, lbd = 1, 0, 1, 1
            self.cyc += 1
            for i in range(1, nlearn):
                q = arena[lp + i] & LITMASK
                v = q >> 1
                r = self.reason[v]
                keep = True
                self.cyc += 2
                if r:
                    keep = False
                    self.cyc += 2
                    k = r + 2
                    while True:
                        w = arena[k]
                        x = (w & LITMASK) >> 1
                        self.cyc += 1
                        if x != v and not seen[x] and level[x] > 0:
                            keep = True
                            break
                        if w & END:
                            break
                        k += 1
                if keep:
                    lv = level[v]
                    arena[lp + j] = q
                    if lv > maxlvl:
                        maxlvl, maxpos = lv, j
                    if self.levstamp[lv] != stampid:
                        self.levstamp[lv] = stampid
                        lbd += 1
                    j += 1
            nlearn = j
        if self.sortbump and len(analyzed) <= self.sort_cap:
            na = len(analyzed)
            self.cyc += 2 * na * max(0, (na - 1).bit_length())
            analyzed.sort(key=lambda x: self.stamp[x])
        for v in analyzed:
            seen[v] = 0
            self.bump(v)
        lbd = min(lbd, 63)
        self.last_lbd = lbd
        if nlearn == 1:
            self.backtrack(0)
            self.assign(uip, 0, 0)
            self.cyc += 2
            return
        first = arena[lp + 1]
        mlit = arena[lp + maxpos]
        arena[lp] = uip
        arena[lp + 1] = mlit
        arena[lp + maxpos] = first
        arena[lp + nlearn - 1] |= END
        arena[an - 2] = lbd
        arena[an - 1] = 1
        self.link(an, uip, mlit)
        self.free = (lp + nlearn + 1) & ~1
        self.cyc += 8
        self.backtrack(maxlvl)
        self.assign(uip, maxlvl, an)

    # ---- walk (hardware algorithm; at level 0, before relinking)
    def xnext(self):
        x = self.xs
        x ^= (x << 13) & 0xFFFFFFFF
        x ^= x >> 17
        x ^= (x << 5) & 0xFFFFFFFF
        self.xs = x
        return x

    def walk(self):
        limit = (self.conflicts - self.last_walk_conf) << self.walk_shift
        self.last_walk_conf = self.conflicts
        m0 = len(self.orig)
        if (self.A >> 1) - (self.free >> 1) < ((self.ol_lits + m0) >> 1) + 4:
            return False
        self.walks += 1
        n = self.n
        # walk starts from the saved phases; assigned (level-0) vars use their value
        wv = [0] + [(self.value[v] if self.val[v] else self.phase[v]) for v in range(1, n + 1)]
        best = wv[:]
        # clause literals in their CURRENT arena order (watch moves permute them)
        clauses = [[self.arena[a + 2 + i] & LITMASK for i in range(ln)] for a, ln in self.orig]
        occ = [[] for _ in range(2 * n + 2)]
        for j, c in enumerate(clauses):
            for l in c:
                occ[l].append(j)
        tc = [sum(1 for l in c if (l & 1) != wv[l >> 1]) for c in clauses]
        unsat, wh = [], [0] * m0
        for j in range(m0):
            if tc[j] == 0:
                wh[j] = len(unsat)
                unsat.append(j)
        bestnu = len(unsat)
        ticks = 0
        while unsat and ticks < limit:
            nu = len(unsat)
            mask = nu - 1
            for sh in (1, 2, 4, 8, 16):
                mask |= mask >> sh
            while True:
                j = self.xnext() & mask
                if j < nu:
                    break
            c = clauses[unsat[j]]
            k = min(len(c), 64)
            w = []
            for i in range(k):
                t = c[i] ^ 1
                b = sum(1 for q in occ[t] if tc[q] == 1)
                ticks += len(occ[t])
                w.append(self.wtab[min(b, 63)])
            th = ((self.xnext() & 0xFFFF) * sum(w)) >> 16
            cum = 0
            for si in range(k):
                cum += w[si]
                if cum > th:
                    break
            l = c[si]
            t = l ^ 1
            if getattr(self, 'trace', None) is not None:
                self.trace.append(('flip', unsat[j] if False else None, l, th, sum(w), len(unsat)))
            wv[l >> 1] ^= 1
            for q in occ[l]:
                tc[q] += 1
                if tc[q] == 1:
                    last = unsat.pop()
                    if last != q:
                        unsat[wh[q]] = last
                        wh[last] = wh[q]
            for q in occ[t]:
                tc[q] -= 1
                if tc[q] == 0:
                    wh[q] = len(unsat)
                    unsat.append(q)
            ticks += len(occ[l]) + len(occ[t])
            if len(unsat) < bestnu:
                bestnu = len(unsat)
                best = wv[:]
        for v in range(1, n + 1):
            self.phase[v] = best[v]
        if getattr(self, 'trace', None) is not None:
            self.trace.append(('walkend', len(unsat), bestnu, ticks, self.xs, limit))
        return True

    # ---- value-symmetry breaking pre-pass (graph colouring grids; hardware algorithm)
    def sym_units(self):
        """Symmetry-breaking units for two exactly checked families, or [] (no claim).
        Common structure (pass A): every all-positive clause is a "row" of the same
        length C >= 2 with distinct variables, rows are disjoint and cover 1..n
        exactly (rows in file order, column = literal position); every other clause
        is a binary of two negative literals.  Since all non-row clauses are
        negative, any model can be reduced to exactly one true variable per row.
        Column mode (C >= 3; graph colouring): every binary has both literals in the
        same column and different rows, and its image under the cyclic column shift
        exists.  Then all columns carry the same edge set, every column permutation
        is a symmetry, and relabelling colours by first use gives a model with
        x(i, j) = false for j > i.
        Row mode (R >= 2; if column mode does not apply): the images of every binary
        under the row swap 0<->1 and under the row cycle r -> r+1 mod R exist (these
        generate all row permutations), and for every column c the binary
        (-x(0,c) v -x(1,c)) exists (with the row symmetry: at most one row per
        column).  Then the rows pick distinct columns and can be permuted so the
        columns increase, so i <= col(i) <= C-R+i: units -x(i,c) for c < i or
        c > C-R+i.
        Binaries are looked up in the watch list of their first literal; all lookups
        share one effort cap of 2^24 list steps (exceeded -> no claim)."""
        if self.unsat or self.trail:
            return []
        arena = self.arena
        n = self.n
        rowbase = {}
        colof = {}
        varat = {}
        rb = 0
        Cn = 0
        clauses = [[arena[a + 2 + i] & LITMASK for i in range(ln)] for a, ln in self.orig]
        for c in clauses:
            if c[0] & 1 == 0:                       # row clause: all positive
                for p, l in enumerate(c):
                    v = l >> 1
                    if l & 1 or v in rowbase:
                        return []
                    rowbase[v] = rb
                    colof[v] = p
                    varat[rb + p] = v
                if Cn == 0:
                    if len(c) < 2:
                        return []
                    Cn = len(c)
                elif len(c) != Cn:
                    return []
                rb += Cn
            else:
                if len(c) != 2 or not (c[1] & 1):
                    return []
        if Cn == 0 or rb != n:
            return []
        R = n // Cn
        st = {'steps': 0}

        def lookup(la, lb):
            # 1 found, 0 not found, -1 effort cap exceeded
            cur = self.heads[la]
            while cur:
                st['steps'] += 1
                if st['steps'] > (1 << 24):
                    return -1
                ca = cur >> 1
                w = cur & 1
                if (arena[ca + 3] & END) and (arena[ca + 3 - w] & LITMASK) == lb:
                    return 1
                cur = arena[ca + w]
            return 0

        bins = [c for c in clauses if c[0] & 1]
        colmode = Cn >= 3
        if colmode:
            for c in bins:
                a, b = c[0] >> 1, c[1] >> 1
                if colof[a] != colof[b] or rowbase[a] == rowbase[b]:
                    colmode = False
                    break
                c2 = colof[a] + 1
                if c2 == Cn:
                    c2 = 0
                f = lookup(2 * varat[rowbase[a] + c2] + 1, 2 * varat[rowbase[b] + c2] + 1)
                if f < 0:
                    return []
                if f == 0:
                    colmode = False
                    break
        units = []
        if colmode:
            for i in range(min(R, Cn - 1)):
                for j in range(i + 1, Cn):
                    units.append(2 * varat[i * Cn + j] + 1)
            return units
        if R < 2:
            return []

        def swap(b0):
            return Cn if b0 == 0 else (0 if b0 == Cn else b0)

        def cyc(b0):
            return 0 if b0 + Cn == n else b0 + Cn

        for c in bins:
            a, b = c[0] >> 1, c[1] >> 1
            for sig in (swap, cyc):
                f = lookup(2 * varat[sig(rowbase[a]) + colof[a]] + 1,
                           2 * varat[sig(rowbase[b]) + colof[b]] + 1)
                if f != 1:
                    return []
        for col in range(Cn):
            if lookup(2 * varat[col] + 1, 2 * varat[Cn + col] + 1) != 1:
                return []
        for i in range(R):
            for col in range(Cn):
                if col < i or col + R > Cn + i:
                    units.append(2 * varat[i * Cn + col] + 1)
        return units

    # ---- XOR detection + GF(2) elimination pre-pass (hardware algorithm)
    def xor_ge(self):
        """True iff the XOR constraints found among the stored original clauses are
        inconsistent (=> UNSAT).  Mirrors the hardware pass exactly:
        - candidate c: 2 <= len <= 5, distinct variables;
        - matches d: clauses containing c's smallest variable, same length, distinct
          variables, all in c's variable set; pattern = sign bits in c's literal order;
        - c is skipped if a match with a lower address has c's negation parity;
        - a row is emitted if all 2^(k-1) patterns of c's parity are present,
          rhs = 1 - parity (bit 0), bit v = variable v;
        - rows are eliminated in emission order by their lowest set variable bit;
          each step costs W = ceil((n+1)/32) word-ops; the pass gives up (no claim)
          after xor_cap word-ops or when the next row does not fit in the arena."""
        A_w = self.A >> 1
        free_w = self.free >> 1
        m0 = len(self.orig)
        if A_w - free_w < ((self.ol_lits + m0) >> 1) + 4:
            return False
        n = self.n
        W = (n + 1 + 31) >> 5
        mb = free_w + ((self.ol_lits + 1) >> 1) + 1
        cl = [[self.arena[a + 2 + i] & LITMASK for i in range(ln)] for a, ln in self.orig]
        byvar = {}
        for j, c in enumerate(cl):
            for l in c:
                byvar.setdefault(l >> 1, []).append(j)
        piv = {}
        st = {'prow': 0, 'ops': 0}

        def add_row(row):
            # None: continue; True: inconsistent; False: give up (no claim)
            if mb + (st['prow'] + 1) * W > A_w:
                return False
            self.xor_rows += 1
            while True:
                vb = row & ~1
                if vb == 0:
                    return True if row & 1 else None
                col = (vb & -vb).bit_length() - 1
                if col in piv:
                    st['ops'] += W
                    if st['ops'] > self.xor_cap:
                        return False
                    row ^= piv[col]
                else:
                    piv[col] = row
                    st['prow'] += 1
                    return None
        for j, c in enumerate(cl):
            k = len(c)
            vs = [l >> 1 for l in c]
            if k < 2 or k > 5 or len(set(vs)) != k:
                continue
            par = sum(l & 1 for l in c) & 1
            mask = 0
            dup = False
            for jj in byvar[min(vs)]:
                d = cl[jj]
                if len(d) != k:
                    continue
                dv = [l >> 1 for l in d]
                if len(set(dv)) != k or any(v not in vs for v in dv):
                    continue
                pat = 0
                for l in d:
                    pat |= (l & 1) << vs.index(l >> 1)
                mask |= 1 << pat
                if jj < j and (bin(pat).count('1') & 1) == par:
                    dup = True
            if dup:
                continue
            req = 0
            for pt in range(1 << k):
                if (bin(pt).count('1') & 1) == par:
                    req |= 1 << pt
            if mask & req != req:
                continue
            row = 1 - par
            for v in vs:
                row |= 1 << v
            r = add_row(row)
            if r is not None:
                return r
        # ---- exactly-one rows: all-positive clause with 2 <= k <= 64 distinct vars
        # whose every pair (a, b) has the binary (-a v -b): XOR(vars) = 1.  Pairs are
        # checked in order i < j by scanning the occurrence list of -a; each visited
        # entry costs one op (same effort cap as the elimination).
        occ = {}
        for j, c in enumerate(cl):
            for l in c:
                occ.setdefault(l, []).append(j)
        for j, c in enumerate(cl):
            k = len(c)
            if k < 2 or k > 64 or any(l & 1 for l in c):
                continue
            eo = True
            for i1 in range(k - 1):
                for i2 in range(i1 + 1, k):
                    if c[i1] == c[i2]:
                        eo = False
                        break
                    la, lb = c[i1] ^ 1, c[i2] ^ 1
                    found = False
                    for jj in occ.get(la, []):
                        st['ops'] += 1
                        if st['ops'] > self.xor_cap:
                            return False
                        d = cl[jj]
                        if len(d) == 2 and (d[1] if d[0] == la else d[0]) == lb:
                            found = True
                            break
                    if not found:
                        eo = False
                        break
                if not eo:
                    break
            if not eo:
                continue
            self.eo_rows += 1
            self.eo_list.append(j)
            row = 1
            for l in c:
                row |= 1 << (l >> 1)
            r = add_row(row)
            if r is not None:
                return r
        return False

    # ---- reduce (at level 0)
    def reduce(self, level=0):
        # level 0: keep used or low-LBD; 1: keep low-LBD; 2: drop all learned
        self.reduces += 1
        arena = self.arena
        self.heads = [0] * len(self.heads)
        self.cyc += len(self.heads)
        s = BASE
        while s < self.lstart:
            self.link(s, arena[s + 2] & LITMASK, arena[s + 3] & LITMASK)
            k = s + 3
            while not (arena[k] & END):
                k += 1
            self.cyc += (k - s) // 2 + 6
            s = (k + 2) & ~1
        d = s
        while s < self.free:
            lbd = arena[s]
            used = arena[s + 1]
            k = s + 5
            while not (arena[k] & END):
                k += 1
            ln = (k - s + 2) & ~1
            keep = (level == 0 and used) or (level < 2 and lbd <= self.keep_lbd) or level == 3
            self.cyc += ln + 2
            if keep:
                if d != s:
                    for i in range(ln):
                        arena[d + i] = arena[s + i]
                    self.cyc += ln
                if level != 3:
                    arena[d + 1] = 0
                self.link(d + 2, arena[d + 4] & LITMASK, arena[d + 5] & LITMASK)
                self.cyc += 4
                d += ln
            s += ln
        self.free = d
        self.qhead = 0

    # ---- main loop
    def solve(self, max_conflicts=10**9):
        if self.reject:
            return 'REJECT'
        if self.unsat:
            return 'UNSAT'
        if self.sym:
            for l in self.sym_units():
                self.assign(l, 0, 0)
                self.sym_n += 1
        if self.xor and self.xor_ge():
            return 'UNSAT'
        while True:
            confl = self.propagate()
            if confl:
                self.cyc += 4
                if self.dl == 0:
                    return 'UNSAT'
                self.conflicts += 1
                self.since_restart += 1
                if self.conflicts >= max_conflicts:
                    return 'UNKNOWN'
                if (self.A >> 1) - (self.free >> 1) < (self.n >> 1) + 8:
                    self.backtrack(0)
                    self.emerg = min(self.emerg + 1, 2)
                    self.reduce(self.emerg)
                    continue
                self.analyze(confl)
                self.ema_fast += ((self.last_lbd << 16) - self.ema_fast) >> 5
                self.ema_slow += ((self.last_lbd << 16) - self.ema_slow) >> 12
                continue
            # decide
            if self.mode and self.conflicts >= self.next_switch:
                self.stable ^= 1
                self.mode_len *= 2
                self.next_switch = self.conflicts + self.mode_len
                if self.stable:
                    self.lu, self.lv, self.restart_limit = 1, 1, self.luby_unit
                self.since_restart = 0
                self.cyc += 1
                continue
            use_ema = (not self.stable) if self.mode else self.ema
            if (self.since_restart >= 50 and self.ema_fast > self.ema_slow + (self.ema_slow >> 2)
                    if use_ema else self.since_restart >= self.restart_limit):
                self.since_restart = 0
                self.restarts += 1
                u, v = self.lu, self.lv
                if (u & -u) == v:
                    u, v = u + 1, 1
                else:
                    v = 2 * v
                self.lu, self.lv = u, v
                self.restart_limit = v * self.luby_unit
                self.backtrack(0)
                if self.conflicts >= self.next_reduce:
                    self.reduce_interval += self.reduce_inc
                    self.next_reduce = self.conflicts + self.reduce_interval
                    self.emerg = 0
                    self.reduce()
                    self.nred += 1
                    if self.walk_shift and self.nred % self.walk_k == 0 and self.walk():
                        self.reduce(3)     # the walk clobbers the watches: relink everything
                continue
            v = self.search
            while v and self.val[v]:
                v = self.prev[v]
                self.cyc += 2
            self.cyc += 3
            if not v:
                return 'SAT'
            self.search = v
            self.search_stamp = self.stamp[v]
            self.dl += 1
            self.decisions += 1
            self.assign(2 * v + (1 - self.phase[v]), self.dl, 0)

    def model(self):
        return [v if self.value[v] else -v for v in range(1, self.n + 1)]


def read_cnf(path):
    nv = 0
    clauses = []
    cur = []
    with open(path) as f:
        for line in f:
            if line.startswith('c') or line.startswith('%'):
                continue
            if line.startswith('p'):
                nv = int(line.split()[2])
                continue
            for t in line.split():
                x = int(t)
                if x == 0:
                    clauses.append(cur)
                    cur = []
                else:
                    cur.append(x)
    return nv, clauses


def check(clauses, model):
    s = set(model)
    return all(any(l in s for l in c) for c in clauses)


if __name__ == '__main__':
    import time
    path = sys.argv[1]
    cap = int(sys.argv[2]) if len(sys.argv) > 2 else 10**9
    kw = {}
    for a in sys.argv[3:]:
        k, v = a.split('=')
        kw[k] = int(v)
    nv, cl = read_cnf(path)
    t = time.time()
    m = Model(nv, cl, **kw)
    r = m.solve(cap)
    if r == 'SAT':
        assert check(cl, m.model()), 'BAD MODEL'
    name = path.split('/')[-1].replace('.cnf', '')
    print(f"{name},{r},{m.conflicts},{m.decisions},{m.cyc},{m.cyc // max(1, m.conflicts)},"
          f"{m.restarts},{m.reduces},{time.time() - t:.1f}", flush=True)
