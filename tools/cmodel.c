/* Fast C port of tools/model.py (same algorithm, same conflict counts).
 * Build: gcc -O2 -o /tmp/cmodel tools/cmodel.c
 * Usage: cmodel file.cnf max_conflicts [arena_halfwords stamp_bits luby_unit reduce_first reduce_inc keep_lbd]
 * Prints: name,result,conflicts,decisions,est_cycles,cyc_per_conflict,restarts,reduces,seconds
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <math.h>

#define END (1u << 16)
#define LITMASK 0xFFFFu
#define BASE 2

typedef unsigned int u32;
typedef long long i64;

static int emarestart, sortbump;
static i64 sum_na;
static i64 ema_fast, ema_slow, last_lbd;
static int mode, stable; static i64 next_switch, mode_len;
static int minimize, target, phase_init, best_trail;
static unsigned char *tgt;
static int n, A, SMAX, luby_unit, reduce_inc, keep_lbd;
static u32 *arena, *heads;
static unsigned char *val, *value, *phase, *seen;
static int *level, *reason, *levstamp, *prv, *nxt, *stamp, *trail, *analyzed;
static int tlen, qhead, dl, unsat_f, reject_f, freep, lstart, emerg;
static int first, last, search, search_stamp, stampctr;
static i64 cyc, conflicts, decisions, restarts, reduces;
static int nheads;

static inline int litval(int l) {
    int v = l >> 1;
    if (!val[v]) return 0;
    return value[v] != (l & 1) ? 1 : -1;
}
static inline void assign(int l, int lvl, int r) {
    int v = l >> 1;
    val[v] = 1; value[v] = 1 - (l & 1); level[v] = lvl; reason[v] = r; trail[tlen++] = l;
}
static inline void link_(int a, int l0, int l1) {
    arena[a] = heads[l0]; heads[l0] = a << 1;
    arena[a + 1] = heads[l1]; heads[l1] = (a << 1) | 1;
}
static void load_clause(int *lits, int len) {
    if (len == 0) { unsat_f = 1; return; }
    if (len == 1) {
        int lv = litval(lits[0]);
        if (lv == 0) assign(lits[0], 0, 0); else if (lv < 0) unsat_f = 1;
        return;
    }
    int a = freep;
    if (a + 2 + len > A) { reject_f = 1; return; }
    for (int i = 0; i < len; i++) arena[a + 2 + i] = lits[i];
    arena[a + 1 + len] |= END;
    link_(a, lits[0], lits[1]);
    freep = (a + 3 + len) & ~1;
}

static int propagate(void) {
    while (qhead < tlen) {
        int p = trail[qhead], fl = p ^ 1;
        cyc += 5;
        u32 prev = 0, cur = heads[fl];
        while (cur) {
            int a = cur >> 1, w = cur & 1;
            u32 nx = arena[a + w];
            int other = arena[a + 3 - w] & LITMASK;
            int vo = litval(other);
            cyc += 2;
            if (vo == 1) { prev = cur; cur = nx; continue; }
            int found = 0, k = 2, l = 0; u32 wk = 0;
            if (!(arena[a + 3] & END)) {
                cyc += 1;
                for (;;) {
                    wk = arena[a + 2 + k]; l = wk & LITMASK;
                    cyc += 1;
                    if (litval(l) != -1) { found = k; break; }
                    if (wk & END) break;
                    k++;
                }
            }
            if (found) {
                arena[a + 2 + w] = l;
                arena[a + 2 + k] = fl | (wk & END);
                if (prev == 0) heads[fl] = nx; else arena[(prev >> 1) + (prev & 1)] = nx;
                arena[a + w] = heads[l]; heads[l] = cur;
                cyc += 5;   /* move + re-entry via the next-pointer read */
                cur = nx;
            } else if (vo == -1) {
                return a;
            } else {
                assign(other, dl, a); cyc += 1;
                prev = cur; cur = nx;
            }
        }
        qhead++;
    }
    return 0;
}

static void renumber(void) {
    int i = 0, v = first;
    while (v) { i++; stamp[v] = i; if (v == search) search_stamp = i; v = nxt[v]; cyc += 2; }
    stampctr = i;
}
static int tier2, b3;
static void vivify(void);
static int redpol, rshift = 2, rmin = 50;
static int vsids; static double *act, vinc = 1.0, vdecay = 0.95; static int *heap, *hpos, hsize;
static void hup(int i) { int v = heap[i]; while (i > 0) { int p = (i - 1) / 2; if (act[heap[p]] >= act[v]) break; heap[i] = heap[p]; hpos[heap[i]] = i; i = p; } heap[i] = v; hpos[v] = i; }
static void hdown(int i) { int v = heap[i]; for (;;) { int c = 2 * i + 1; if (c >= hsize) break; if (c + 1 < hsize && act[heap[c + 1]] > act[heap[c]]) c++; if (act[heap[c]] <= act[v]) break; heap[i] = heap[c]; hpos[heap[i]] = i; i = c; } heap[i] = v; hpos[v] = i; }
static void hins(int v) { if (hpos[v] >= 0) return; heap[hsize] = v; hpos[v] = hsize++; hup(hsize - 1); }
static int hpop(void) { int v = heap[0]; hpos[v] = -1; hsize--; if (hsize) { heap[0] = heap[hsize]; hpos[heap[0]] = 0; hdown(0); } return v; }
static void vbump(int v) { act[v] += vinc; if (act[v] > 1e100) { for (int i = 1; i <= n; i++) act[i] *= 1e-100; vinc *= 1e-100; } if (hpos[v] >= 0) hup(hpos[v]); }
static void bump(int v) {
    if (vsids) vbump(v);
    cyc += 2;
    if (v == last) return;
    cyc += 3;
    int p = prv[v], nx = nxt[v];
    if (p) nxt[p] = nx; else first = nx;
    prv[nx] = p;
    prv[v] = last; nxt[v] = 0; nxt[last] = v; last = v;
    stampctr++; stamp[v] = stampctr;
    if (stampctr == SMAX) renumber();
}
static void backtrack(int lvl) {
    while (tlen) {
        int l = trail[tlen - 1], v = l >> 1;
        if (level[v] <= lvl) break;
        tlen--; val[v] = 0; phase[v] = 1 - (l & 1);
        if (vsids) hins(v);
        if (stamp[v] > search_stamp) { search = v; search_stamp = stamp[v]; }
        cyc += 3;
    }
    qhead = tlen; dl = lvl; cyc += 4;
}

/* ---------- experimental: recursive minimization, restart blocking, walk ---------- */
static int recmin, block, walkpct; static unsigned char *mark; static int *mstack, *toclear, ntoclear;
static double ema_trail;
static int redundant(int v0, unsigned levmask) {
    int top = 0, base = ntoclear; mstack[top++] = v0;
    while (top) {
        int v = mstack[--top], r = reason[v]; cyc += 2;
        for (int k = r + 2;; k++) {
            u32 w = arena[k]; int x = (w & LITMASK) >> 1; cyc += 1;
            if (x != v && !seen[x] && !mark[x] && level[x] > 0) {
                if (reason[x] && (levmask >> (level[x] & 31) & 1)) { mark[x] = 1; toclear[ntoclear++] = x; mstack[top++] = x; }
                else { for (int i = base; i < ntoclear; i++) mark[toclear[i]] = 0; ntoclear = base; return 0; }
            }
            if (w & END) break;
        }
    }
    return 1;
}
/* original-clause occurrence lists (built once in C; HW would rebuild per walk, charged in cycles) */
static int *cbase;
/* ---- XOR detection + GF(2) elimination pre-pass: mirrors tools/model.py xor_ge ---- */
static int xorge = 1, eo_on = 1; static i64 xor_rows, eo_rows;
static int symb = 1; static i64 sym_n;
static int sym_units(void);
static int xor_ge(void);

static int m0, *cstart, *clen, *clits, *ostart, *occl, Ltot;
static unsigned long long wrs = 88172645463325252ULL;
static unsigned wrnd(void) { wrs ^= wrs << 13; wrs ^= wrs >> 7; wrs ^= wrs << 17; return (unsigned)(wrs >> 11); }
static i64 walks, walkflips, walk_skipped, last_walk_cyc;
static void walk(i64 budget_cyc) {
    /* space check: occurrence lists + per-clause counts in the free arena (halfwords) */
    i64 need = Ltot + 2 * (i64)m0 + 2 * n + 2;
    if ((i64)A - freep < need) { walk_skipped++; return; }
    walks++;
    static int *tc, *unsat, *wh, *wval, *best; static double pb[64];
    if (!tc) { tc = malloc(4 * (m0 + 1)); unsat = malloc(4 * (m0 + 1)); wh = malloc(4 * (m0 + 1));
               wval = malloc(4 * (n + 1)); best = malloc(4 * (n + 1));
               for (int b = 0; b < 64; b++) pb[b] = pow(0.9 + b, -2.06); }
    i64 c0 = cyc;
    cyc += 2 * Ltot + m0;   /* build occurrence lists + counts */
    for (int v = 1; v <= n; v++) wval[v] = phase[v];
    int nu = 0;
    for (int j = 0; j < m0; j++) { tc[j] = 0; for (int i = 0; i < clen[j]; i++) { int l = clits[cstart[j] + i]; if ((l & 1) != wval[l >> 1]) tc[j]++; }
        if (!tc[j]) { wh[j] = nu; unsat[nu++] = j; } }
    int bestnu = nu; for (int v = 1; v <= n; v++) best[v] = wval[v];
    while (nu && cyc - c0 < budget_cyc) {
        int j = unsat[wrnd() % nu]; int k = clen[j]; double pr[64], sum = 0;
        cyc += 3;
        for (int i = 0; i < k && i < 64; i++) {
            int l = clits[cstart[j] + i], v = l >> 1, lt = 2 * v + (wval[v] ? 0 : 1), b = 0;
            for (int o = ostart[lt]; o < ostart[lt + 1]; o++) if (tc[occl[o]] == 1) b++;
            cyc += 2 + (ostart[lt + 1] - ostart[lt]);
            pr[i] = pb[b < 63 ? b : 63]; sum += pr[i];
        }
        double r = (wrnd() / (double)(1u << 21)) * sum; int sI;
        for (sI = 0; sI < k - 1; sI++) { r -= pr[sI]; if (r <= 0) break; }
        int v = clits[cstart[j] + sI] >> 1; int lt = 2 * v + (wval[v] ? 0 : 1), lf = lt ^ 1;
        wval[v] ^= 1; walkflips++;
        for (int o = ostart[lt]; o < ostart[lt + 1]; o++) { int q = occl[o]; if (--tc[q] == 0) { wh[q] = nu; unsat[nu++] = q; } }
        for (int o = ostart[lf]; o < ostart[lf + 1]; o++) { int q = occl[o]; if (tc[q]++ == 0) { int t = unsat[--nu]; unsat[wh[q]] = t; wh[t] = wh[q]; } }
        cyc += 2 * (ostart[lt + 1] - ostart[lt] + ostart[lf + 1] - ostart[lf]);
        if (nu < bestnu) { bestnu = nu; for (int x = 1; x <= n; x++) best[x] = wval[x]; cyc += n / 4; }
    }
    for (int x = 1; x <= n; x++) phase[x] = best[x];
    cyc += n;
}

/* walk2: the hardware walk algorithm (deterministic, tick-budgeted) */
static int walk2, walkk = 1, reph, nreph, nred; static i64 last_walk_conf; static u32 xs;
static u32 xnext(void) { xs ^= xs << 13; xs ^= xs >> 17; xs ^= xs << 5; return xs; }
static int wtab[64];
static int walk_hw(void) {
    i64 limit = (conflicts - last_walk_conf) << walk2;
    last_walk_conf = conflicts;
    if ((A >> 1) - (freep >> 1) < ((Ltot + m0) >> 1) + 4) { walk_skipped++; return 0; }
    walks++;
    static int *tc, *unsat, *wh, *wv, *bestv;
    if (!tc) { tc = malloc(4 * (m0 + 1)); unsat = malloc(4 * (m0 + 1)); wh = malloc(4 * (m0 + 1));
               wv = malloc(4 * (n + 1)); bestv = malloc(4 * (n + 1)); }
    cyc += 8 * (i64)Ltot + 4 * (i64)n + 2 * m0;          /* clear/count/prefix/fill/counts + best init */
    for (int v = 1; v <= n; v++) { wv[v] = val[v] ? value[v] : phase[v]; bestv[v] = wv[v]; }
    for (int j = 0; j < m0; j++) for (int i = 0; i < clen[j]; i++) clits[cstart[j] + i] = arena[cbase[j] + 2 + i] & LITMASK;
    /* occurrence lists depend only on clause membership, not on literal order: unchanged */
    int nu = 0;
    for (int j = 0; j < m0; j++) { tc[j] = 0; for (int i = 0; i < clen[j]; i++) { int l = clits[cstart[j] + i]; if ((l & 1) != wv[l >> 1]) tc[j]++; }
        if (!tc[j]) { wh[j] = nu; unsat[nu++] = j; } }
    int bestnu = nu; i64 ticks = 0;
    while (nu && ticks < limit) {
        int mask = nu - 1; mask |= mask >> 1; mask |= mask >> 2; mask |= mask >> 4; mask |= mask >> 8; mask |= mask >> 16;
        int j;
        for (;;) { j = xnext() & mask; cyc += 1; if (j < nu) break; }
        j = unsat[j];
        int k = clen[j] < 64 ? clen[j] : 64; int w[64]; u32 sum = 0;
        cyc += 4;
        for (int i = 0; i < k; i++) {
            int l = clits[cstart[j] + i], t = l ^ 1, b = 0;
            for (int o = ostart[t]; o < ostart[t + 1]; o++) if (tc[occl[o]] == 1) b++;
            ticks += ostart[t + 1] - ostart[t];
            cyc += 4 + 2 * (ostart[t + 1] - ostart[t]);
            w[i] = wtab[b < 63 ? b : 63]; sum += w[i];
        }
        u32 th = (u32)(((unsigned long long)(xnext() & 0xFFFF) * sum) >> 16);
        cyc += 18;
        int sI = 0; u32 cum = 0;
        for (sI = 0; sI < k; sI++) { cum += w[sI]; cyc += 1; if (cum > th) break; }
        int l = clits[cstart[j] + sI], t = l ^ 1, v = l >> 1;
        wv[v] ^= 1; walkflips++;
        for (int o = ostart[l]; o < ostart[l + 1]; o++) { int q = occl[o]; cyc += 3;
            if (tc[q]++ == 0) { int last2 = unsat[nu - 1]; unsat[wh[q]] = last2; wh[last2] = wh[q]; nu--; cyc += 3; } }
        for (int o = ostart[t]; o < ostart[t + 1]; o++) { int q = occl[o]; cyc += 3;
            if (--tc[q] == 0) { unsat[nu] = q; wh[q] = nu; nu++; cyc += 2; } }
        ticks += (ostart[l + 1] - ostart[l]) + (ostart[t + 1] - ostart[t]);
        cyc += 4;
        if (nu < bestnu) { bestnu = nu; for (int x = 1; x <= n; x++) bestv[x] = wv[x]; cyc += n; }
    }
    for (int x = 1; x <= n; x++) phase[x] = bestv[x];
    cyc += n;
    return 1;
}

static void analyze(int confl) {
    int an = freep + 2, lp = an + 2, nlearn = 1, maxlvl = 0, maxpos = 1, lbd = 1;
    int stampid = conflicts & 0x1FF, pathC = 0, idx = tlen - 1, pv = 0, c = confl, p = 0, na = 0;
    for (;;) {
        if (c >= lstart) arena[c - 1] = 1;
        int k = c + 2;
        cyc += 3;
        for (;;) {
            u32 w = arena[k]; int q = w & LITMASK, v = q >> 1;
            cyc += 2;
            if (v != pv && !seen[v] && level[v] > 0) {
                seen[v] = 1; analyzed[na++] = v;
                int lv = level[v];
                if (lv == dl) pathC++;
                else {
                    arena[lp + nlearn] = q;
                    if (lv > maxlvl) { maxlvl = lv; maxpos = nlearn; }
                    if (!minimize && levstamp[lv] != stampid) { levstamp[lv] = stampid; lbd++; }
                    nlearn++;
                }
            }
            if (w & END) break;
            k++;
        }
        cyc += 2; for (;;) { p = trail[idx--]; cyc += 2; if (seen[p >> 1]) break; }
        pv = p >> 1; pathC--;
        if (pathC == 0) break;
        c = reason[pv];
    }
    int uip = p ^ 1;
    if (minimize) {
        /* local minimization: drop lit whose reason's other lits are all seen or level 0;
           recompute maxlvl/maxpos/lbd over kept lits (written compacted in place) */
        int j = 1; maxlvl = 0; maxpos = 1; lbd = 1;
        cyc += 1;
        for (int i = 1; i < nlearn; i++) {
            int q = arena[lp + i] & LITMASK, v = q >> 1, r = reason[v], keep = 1;
            cyc += 2;
            if (r && recmin) {
                unsigned levmask = 0;
                for (int t = 1; t < nlearn; t++) levmask |= 1u << (level[(arena[lp + t] & LITMASK) >> 1] & 31);
                keep = !redundant(v, levmask);
            } else if (r) {
                keep = 0;
                cyc += 2;
                for (int k = r + 2;; k++) {
                    u32 w = arena[k]; int x = (w & LITMASK) >> 1;
                    cyc += 1;
                    if (x != v && !seen[x] && level[x] > 0) { keep = 1; break; }
                    if (w & END) break;
                }
            }
            if (keep) {
                int lv = level[v];
                arena[lp + j] = q;
                if (lv > maxlvl) { maxlvl = lv; maxpos = j; }
                if (levstamp[lv] != stampid) { levstamp[lv] = stampid; lbd++; }
                j++;
            }
        }
        nlearn = j;
        for (int i = 0; i < ntoclear; i++) mark[toclear[i]] = 0;
        ntoclear = 0;
    }
    if (sortbump && na <= 256) { /* merge-sort cost estimate: 2 cycles per element per pass */
        int lg = 0; while ((1 << lg) < na) lg++;
        cyc += 2 * na * lg; sum_na += na; }
    if (sortbump && na <= 256) { /* insertion sort analyzed by stamp */
        for (int i = 1; i < na; i++) { int x = analyzed[i], j = i - 1;
            while (j >= 0 && stamp[analyzed[j]] > stamp[x]) { analyzed[j + 1] = analyzed[j]; j--; }
            analyzed[j + 1] = x; }
    }
    for (int i = 0; i < na; i++) { seen[analyzed[i]] = 0; bump(analyzed[i]); }
    if (lbd > 63) lbd = 63;
    last_lbd = lbd;
    if (nlearn == 1) { backtrack(0); assign(uip, 0, 0); cyc += 2; return; }
    u32 fst = arena[lp + 1], mlit = arena[lp + maxpos];
    arena[lp] = uip; arena[lp + 1] = mlit; arena[lp + maxpos] = fst;
    arena[lp + nlearn - 1] |= END;
    arena[an - 2] = lbd; arena[an - 1] = 1;
    link_(an, uip, mlit);
    freep = (lp + nlearn + 1) & ~1;
    cyc += 11;
    backtrack(maxlvl);
    assign(uip, maxlvl, an);
}

/* ---- vivification of learned clauses (idea A) ----
   At level 0 after a periodic reduce: for up to vivn learned clauses with lbd <= 6
   (round-robin over the learned region), assign the negations of the literals one
   by one at a temporary level and propagate. On conflict after i literals, or when a
   later literal becomes true, the clause shrinks to that prefix (+ the true literal).
   The shortened copy is appended to the arena and the old one is marked for deletion. */
static int vivn; static int viv_ptr; static i64 viv_tried, viv_short, viv_lits_saved;
static void vivify(void) {
    if (propagate()) return;              /* level-0 conflict: main loop reports UNSAT */
    int done = 0, s = viv_ptr;
    if (s < lstart || s >= freep) s = lstart;
    int wrapped = 0;
    while (done < vivn) {
        if (s >= freep) { if (wrapped) break; s = lstart; wrapped = 1; continue; }
        int lbd = arena[s], a = s + 2, k = a + 2;
        while (!(arena[k] & END)) k++;
        int len = k - a - 1, next = (k + 2) & ~1;
        cyc += 2;
        if (lbd > 6 || lbd == 63) { s = next; continue; }
        done++; viv_tried++;
        int lits[64], nl = 0, sat = 0;
        for (int i = 0; i < len && nl < 64; i++) {
            int l = arena[a + 2 + i] & LITMASK, v = litval(l);
            if (v > 0) { sat = 1; break; }
            lits[nl++] = l;
        }
        cyc += len;
        if (sat || nl < len) { s = next; continue; }   /* satisfied at level 0 or too long: skip */
        int newlen = len, jl = -1;
        for (int i = 0; i < len; i++) {
            int l = lits[i], v = litval(l);
            if (v > 0) { newlen = i; jl = l; break; }       /* implied true by earlier negations */
            if (v < 0) continue;                             /* implied false: keep scanning */
            dl++; assign(l ^ 1, dl, 0); cyc += 2;
            if (propagate()) { newlen = i + 1; break; }
        }
        backtrack(0);
        int nlen = newlen + (jl >= 0 ? 1 : 0);
        if (nlen < len && nlen >= 2 && newlen >= 2) {
            /* append shortened copy: lits[0..newlen-1] (+ jl) */
            int an = freep + 2, need = (an + 2 + nlen + 1) & ~1;
            if ((A >> 1) - (need >> 1) >= (n >> 1) + 8) {
                for (int i = 0; i < newlen; i++) arena[an + 2 + i] = lits[i];
                if (jl >= 0) arena[an + 2 + newlen] = jl;
                arena[an + 1 + nlen] |= END;
                arena[an - 2] = nlen < lbd ? nlen : lbd; arena[an - 1] = 1;
                link_(an, arena[an + 2] & LITMASK, arena[an + 3] & LITMASK);
                freep = need;
                arena[s] = 63; arena[s + 1] = 0;           /* old clause: delete at next reduce */
                viv_short++; viv_lits_saved += len - nlen;
                cyc += 2 * nlen + 12;
            }
        } else if (newlen == 1 && jl < 0) {
            assign(lits[0], 0, 0);                         /* learned unit */
            viv_short++;
        }
        s = next;
    }
    viv_ptr = s;
}

/* value-symmetry breaking pre-pass: mirrors tools/model.py sym_units (see there for soundness) */
static i64 sym_steps;
static int sym_lookup(int la, int lb) {   /* 1 found, 0 not, -1 cap */
    u32 cur = heads[la];
    while (cur) {
        if (++sym_steps > (1 << 24)) return -1;
        int ca = cur >> 1, w = cur & 1;
        cyc += 3;
        if ((arena[ca + 3] & END) && (int)(arena[ca + 3 - w] & LITMASK) == lb) return 1;
        cur = arena[ca + w];
    }
    return 0;
}
static int sym_units(void) {
    if (unsat_f || tlen) return 0;
    for (int j = 0; j < m0; j++) for (int i = 0; i < clen[j]; i++) clits[cstart[j] + i] = arena[cbase[j] + 2 + i] & LITMASK;
    int *rowb = malloc(sizeof(int) * (n + 1)), *colv = malloc(sizeof(int) * (n + 1)), *vat = malloc(sizeof(int) * (n + 1));
    for (int v = 0; v <= n; v++) rowb[v] = -1;
    int rb = 0, Cn = 0, ok = 1; sym_steps = 0;
    cyc += n;
    for (int j = 0; j < m0 && ok; j++) {
        int *c = &clits[cstart[j]], k = clen[j];
        cyc += 2 * k + 2;
        if (!(c[0] & 1)) {
            for (int p = 0; p < k && ok; p++) {
                int v = c[p] >> 1;
                if ((c[p] & 1) || rowb[v] >= 0 || rb + p > n) { ok = 0; break; }
                rowb[v] = rb; colv[v] = p; vat[rb + p] = v;
            }
            if (!ok) break;
            if (Cn == 0) { if (k < 2) ok = 0; Cn = k; } else if (k != Cn) ok = 0;
            rb += Cn;
        } else if (k != 2 || !(c[1] & 1)) ok = 0;
    }
    if (ok && (Cn == 0 || rb != n)) ok = 0;
    if (!ok) goto out;
    int R = n / Cn, colmode = Cn >= 3;
    for (int j = 0; j < m0 && colmode; j++) {
        int *c = &clits[cstart[j]];
        if (!(c[0] & 1)) continue;
        int a = c[0] >> 1, b = c[1] >> 1;
        cyc += 8;
        if (colv[a] != colv[b] || rowb[a] == rowb[b]) { colmode = 0; break; }
        int c2 = colv[a] + 1; if (c2 == Cn) c2 = 0;
        int f = sym_lookup(2 * vat[rowb[a] + c2] + 1, 2 * vat[rowb[b] + c2] + 1);
        if (f < 0) goto out;
        if (f == 0) colmode = 0;
    }
    if (colmode) {
        for (int i = 0; i < R && i < Cn - 1; i++)
            for (int j = i + 1; j < Cn; j++) { assign(2 * vat[i * Cn + j] + 1, 0, 0); sym_n++; cyc += 2; }
        goto out;
    }
    if (R < 2) goto out;
    for (int j = 0; j < m0; j++) {
        int *c = &clits[cstart[j]];
        if (!(c[0] & 1)) continue;
        int a = c[0] >> 1, b = c[1] >> 1;
        for (int sg = 0; sg < 2; sg++) {
            int ra = rowb[a], rbb = rowb[b];
            if (sg == 0) { ra = ra == 0 ? Cn : (ra == Cn ? 0 : ra); rbb = rbb == 0 ? Cn : (rbb == Cn ? 0 : rbb); }
            else { ra = ra + Cn == n ? 0 : ra + Cn; rbb = rbb + Cn == n ? 0 : rbb + Cn; }
            cyc += 8;
            if (sym_lookup(2 * vat[ra + colv[a]] + 1, 2 * vat[rbb + colv[b]] + 1) != 1) goto out;
        }
    }
    for (int col = 0; col < Cn; col++) if (sym_lookup(2 * vat[col] + 1, 2 * vat[Cn + col] + 1) != 1) goto out;
    for (int i = 0; i < R; i++)
        for (int col = 0; col < Cn; col++)
            if (col < i || col + R > Cn + i) { assign(2 * vat[i * Cn + col] + 1, 0, 0); sym_n++; cyc += 2; }
out:
    free(rowb); free(colv); free(vat);
    return 0;
}

static int xor_ge(void) {
    int Aw = A >> 1, fw = freep >> 1;
    if (Aw - fw < ((Ltot + m0) >> 1) + 4) return 0;
    int W = (n + 1 + 31) >> 5;
    int mb = fw + ((Ltot + 1) >> 1) + 1;
    for (int j = 0; j < m0; j++) for (int i = 0; i < clen[j]; i++) clits[cstart[j] + i] = arena[cbase[j] + 2 + i] & LITMASK;
    cyc += 8 * (i64)Ltot + 3 * (i64)n + 2 * m0;        /* occurrence lists + pivot-table clear */
    /* clauses by variable (C-model convenience; HW uses the literal occurrence lists) */
    int *vstart = calloc(n + 2, sizeof(int)), *vl = malloc(sizeof(int) * (Ltot + 1)), *fill = calloc(n + 2, sizeof(int));
    for (int j = 0; j < m0; j++) for (int i = 0; i < clen[j]; i++) vstart[(clits[cstart[j] + i] >> 1) + 1]++;
    for (int v = 1; v <= n + 1; v++) vstart[v] += vstart[v - 1];
    for (int j = 0; j < m0; j++) for (int i = 0; i < clen[j]; i++) { int v = clits[cstart[j] + i] >> 1; vl[vstart[v] + fill[v]++] = j; }
    u32 **piv = calloc(n + 1, sizeof(u32 *));
    u32 *row = malloc(sizeof(u32) * W);
    int prow = 0, result = 0; i64 ops = 0;
    for (int j = 0; j < m0 && !result; j++) {
        int k = clen[j], *c = &clits[cstart[j]];
        cyc += 4;
        if (k < 2 || k > 5) continue;
        int vs[5], par = 0, sv = 1 << 30, distinct = 1;
        for (int i = 0; i < k; i++) { vs[i] = c[i] >> 1; par ^= c[i] & 1; if (vs[i] < sv) sv = vs[i]; }
        for (int a = 0; a < k; a++) for (int b = a + 1; b < k; b++) if (vs[a] == vs[b]) distinct = 0;
        if (!distinct) continue;
        u32 mask = 0; int dup = 0;
        for (int o = vstart[sv]; o < vstart[sv + 1]; o++) {
            int jj = vl[o], *d = &clits[cstart[jj]];
            cyc += 5;
            if (clen[jj] != k) continue;
            int pat = 0, ok = 1, used = 0;
            for (int i = 0; i < k && ok; i++) {
                int v = d[i] >> 1, pos = -1;
                for (int q = 0; q < k; q++) if (vs[q] == v) pos = q;
                if (pos < 0 || (used >> pos & 1)) ok = 0; else { used |= 1 << pos; pat |= (d[i] & 1) << pos; }
            }
            if (!ok) continue;
            mask |= 1u << pat;
            if (jj < j && (__builtin_popcount(pat) & 1) == par) dup = 1;
        }
        if (dup) continue;
        u32 req = 0;
        for (int pt = 0; pt < (1 << k); pt++) if ((__builtin_popcount(pt) & 1) == par) req |= 1u << pt;
        if ((mask & req) != req) continue;
        if (mb + (prow + 1) * W > Aw) goto done;
        xor_rows++;
        memset(row, 0, sizeof(u32) * W);
        row[0] = 1 - par;
        for (int i = 0; i < k; i++) row[vs[i] >> 5] |= 1u << (vs[i] & 31);
        cyc += W;
        for (;;) {
            int col = -1;
            for (int w = 0; w < W && col < 0; w++) { u32 x = row[w] & (w ? ~0u : ~1u); cyc += 2; if (x) col = w * 32 + __builtin_ctz(x); }
            if (col < 0) { if (row[0] & 1) result = 1; break; }
            if (piv[col]) {
                ops += W; if (ops > (1 << 24)) goto done;
                for (int w = 0; w < W; w++) row[w] ^= piv[col][w];
                cyc += 3 * W + 2;
            } else {
                piv[col] = malloc(sizeof(u32) * W); memcpy(piv[col], row, sizeof(u32) * W);
                prow++; cyc += 2; break;
            }
        }
    }
    /* exactly-one rows (mirrors model.py): all-positive clause, 2 <= k <= 64, every
       pair has the binary (-a v -b) found in the occurrence list of -a; 1 op per entry */
    if (!result && eo_on) {
        int *ls = calloc(2 * n + 3, sizeof(int)), *ll = malloc(sizeof(int) * (Ltot + 1)), *lf = calloc(2 * n + 3, sizeof(int));
        for (int j = 0; j < m0; j++) for (int i = 0; i < clen[j]; i++) ls[clits[cstart[j] + i] + 1]++;
        for (int l = 1; l <= 2 * n + 2; l++) ls[l] += ls[l - 1];
        for (int j = 0; j < m0; j++) for (int i = 0; i < clen[j]; i++) { int l = clits[cstart[j] + i]; ll[ls[l] + lf[l]++] = j; }
        for (int j = 0; j < m0 && !result; j++) {
            int k = clen[j], *c = &clits[cstart[j]], eo = 1;
            cyc += 2 + k;
            if (k < 2 || k > 64) continue;
            for (int i = 0; i < k; i++) if (c[i] & 1) eo = 0;
            if (!eo) continue;
            for (int i1 = 0; i1 < k - 1 && eo; i1++)
                for (int i2 = i1 + 1; i2 < k && eo; i2++) {
                    if (c[i1] == c[i2]) { eo = 0; break; }
                    int la = c[i1] ^ 1, lb = c[i2] ^ 1, found = 0;
                    cyc += 4;
                    for (int o = ls[la]; o < ls[la + 1]; o++) {
                        if (++ops > (1 << 24)) { free(ls); free(ll); free(lf); goto done; }
                        int *d = &clits[cstart[ll[o]]];
                        cyc += 3;
                        if (clen[ll[o]] == 2 && (d[0] == la ? d[1] : d[0]) == lb) { found = 1; break; }
                    }
                    if (!found) eo = 0;
                }
            if (!eo) continue;
            if (mb + (prow + 1) * W > Aw) break;
            xor_rows++; eo_rows++;
            memset(row, 0, sizeof(u32) * W);
            row[0] = 1;
            for (int i = 0; i < k; i++) row[(c[i] >> 1) >> 5] |= 1u << ((c[i] >> 1) & 31);
            cyc += W + 3 * k;
            for (;;) {
                int col = -1;
                for (int w = 0; w < W && col < 0; w++) { u32 x = row[w] & (w ? ~0u : ~1u); cyc += 2; if (x) col = w * 32 + __builtin_ctz(x); }
                if (col < 0) { if (row[0] & 1) result = 1; break; }
                if (piv[col]) {
                    ops += W; if (ops > (1 << 24)) { free(ls); free(ll); free(lf); goto done; }
                    for (int w = 0; w < W; w++) row[w] ^= piv[col][w];
                    cyc += 3 * W + 2;
                } else {
                    piv[col] = malloc(sizeof(u32) * W); memcpy(piv[col], row, sizeof(u32) * W);
                    prow++; cyc += 2; break;
                }
            }
        }
        free(ls); free(ll); free(lf);
    }
done:
    for (int v = 0; v <= n; v++) free(piv[v]);
    free(piv); free(row); free(vstart); free(vl); free(fill);
    return result;
}

static void reduce(int lvl) {
    viv_ptr = 0;   /* compaction moves clauses: restart the vivification scan */
    reduces++;
    memset(heads, 0, sizeof(u32) * nheads);
    cyc += nheads;
    int s = BASE;
    while (s < lstart) {
        link_(s, arena[s + 2] & LITMASK, arena[s + 3] & LITMASK);
        int k = s + 3;
        while (!(arena[k] & END)) k++;
        cyc += (k - s) / 2 + 6;
        s = (k + 2) & ~1;
    }
    int d = s;
    /* REDPOL: 1 = keep the better half by LBD (glucose-like), 2 = same OR used */
    int T = 64, quota = 0;
    if (redpol && lvl == 0) {
        int hist[64] = {0}, tot = 0, ss = s;
        while (ss < freep) { int l2 = arena[ss], k2 = ss + 5; while (!(arena[k2] & END)) k2++; hist[l2 & 63]++; tot++; ss += (k2 - ss + 2) & ~1; }
        int half = tot / 2, cum = 0;
        for (T = 0; T < 64; T++) { if (cum + hist[T] >= half) { quota = half - cum; break; } cum += hist[T]; }
    }
    while (s < freep) {
        int lbd = arena[s], used = arena[s + 1], k = s + 5;
        while (!(arena[k] & END)) k++;
        int ln = (k - s + 2) & ~1;
        int keep = (lvl == 0 && used) || (lvl < 2 && lbd <= keep_lbd) || lvl == 3;
        if (tier2 && lvl == 0) keep = (lbd <= keep_lbd) || (used && lbd <= 6);
        if (redpol && lvl == 0) {
            int good = lbd < T || (lbd == T && quota-- > 0);
            keep = (lbd <= keep_lbd) || good || (redpol == 2 && used);
        }
        cyc += ln + 2;
        if (keep) {
            if (d != s) { memmove(&arena[d], &arena[s], ln * sizeof(u32)); cyc += ln; }
            if (lvl != 3) arena[d + 1] = 0;
            link_(d + 2, arena[d + 4] & LITMASK, arena[d + 5] & LITMASK);
            cyc += 4;
            d += ln;
        }
        s += ln;
    }
    freep = d; qhead = 0;
}

int main(int argc, char **argv) {
    const char *path = argv[1];
    i64 cap = argc > 2 ? atoll(argv[2]) : 1000000000LL;
    A = argc > 3 ? atoi(argv[3]) : 32768;
    int sb = argc > 4 ? atoi(argv[4]) : 18;
    luby_unit = argc > 5 ? atoi(argv[5]) : 128;
    int reduce_first = argc > 6 ? atoi(argv[6]) : 2000;
    reduce_inc = argc > 7 ? atoi(argv[7]) : 300;
    keep_lbd = argc > 8 ? atoi(argv[8]) : 2;
    if (getenv("KEEPLBD")) keep_lbd = atoi(getenv("KEEPLBD"));
    vivn = getenv("VIVN") ? atoi(getenv("VIVN")) : 0;
    if (getenv("SYMB")) symb = atoi(getenv("SYMB"));
    if (getenv("EO")) eo_on = atoi(getenv("EO"));
    if (getenv("XORGE")) xorge = atoi(getenv("XORGE"));
    tier2 = getenv("TIER2") ? atoi(getenv("TIER2")) : 0;
    b3 = getenv("B3") ? atoi(getenv("B3")) : 0;
    SMAX = (1 << sb) - 1;
    target = getenv("TARGET") ? atoi(getenv("TARGET")) : 0;
    phase_init = getenv("PHASE") ? atoi(getenv("PHASE")) : 0;
    emarestart = getenv("EMA") ? atoi(getenv("EMA")) : 0;
    sortbump = getenv("SORTBUMP") ? atoi(getenv("SORTBUMP")) : 0;
    mode = getenv("MODE") ? atoi(getenv("MODE")) : 0; mode_len = mode; next_switch = mode;
    minimize = getenv("MINIMIZE") ? atoi(getenv("MINIMIZE")) : 0;
    i64 maxcyc = getenv("MAXCYC") ? atoll(getenv("MAXCYC")) : (i64)18e9;
    FILE *f = fopen(path, "r");
    if (!f) { perror(path); return 1; }
    char line[1 << 16];
    int ncl = 0, cap_l = 1024, len = 0;
    int *lits = malloc(sizeof(int) * cap_l);
    int inited = 0;
    clock_t t0 = clock();
    while (fgets(line, sizeof line, f)) {
        if (line[0] == 'c' || line[0] == '%') continue;
        if (line[0] == 'p') {
            sscanf(line, "p cnf %d %d", &n, &ncl);
            nheads = 2 * n + 2;
            arena = calloc(A + 8, sizeof(u32)); heads = calloc(nheads, sizeof(u32));
            val = calloc(n + 1, 1); value = calloc(n + 1, 1); phase = calloc(n + 1, 1); seen = calloc(n + 1, 1);
            level = calloc(n + 1, sizeof(int)); reason = calloc(n + 1, sizeof(int));
            levstamp = calloc(n + 1, sizeof(int)); prv = calloc(n + 1, sizeof(int));
            nxt = calloc(n + 1, sizeof(int)); stamp = calloc(n + 1, sizeof(int));
            trail = calloc(n + 1, sizeof(int)); analyzed = calloc(n + 1, sizeof(int));
            freep = BASE; inited = 1;
            continue;
        }
        if (!inited) continue;
        char *s = line, *e;
        for (;;) {
            long x = strtol(s, &e, 10);
            if (e == s) break;
            s = e;
            if (x == 0) {
                if (len >= 2 && freep + 2 + len <= A) { cbase = realloc(cbase, 4 * (m0 + 1)); cbase[m0] = freep; cstart = realloc(cstart, 4 * (m0 + 1)); clen = realloc(clen, 4 * (m0 + 1));
                    clits = realloc(clits, 4 * (Ltot + len)); cstart[m0] = Ltot; clen[m0] = len;
                    for (int i = 0; i < len; i++) clits[Ltot + i] = lits[i]; Ltot += len; m0++; }
                load_clause(lits, len); len = 0; }
            else {
                if (len == cap_l) { cap_l *= 2; lits = realloc(lits, sizeof(int) * cap_l); }
                lits[len++] = 2 * (int)labs(x) + (x < 0);
            }
        }
    }
    lstart = freep;
    ostart = calloc(2 * n + 3, 4); occl = malloc(4 * (Ltot + 1));
    for (int i = 0; i < Ltot; i++) ostart[clits[i] + 1]++;
    for (int i = 1; i < 2 * n + 3; i++) ostart[i] += ostart[i - 1];
    { int *fill = calloc(2 * n + 2, 4); for (int j = 0; j < m0; j++) for (int i = 0; i < clen[j]; i++) { int l = clits[cstart[j] + i]; occl[ostart[l] + fill[l]++] = j; } free(fill); }
    const char *name = strrchr(path, '/'); name = name ? name + 1 : path;
    const char *res;
    if ((A >> 1) - (freep >> 1) < (n >> 1) + 64) reject_f = 1;
    if (getenv("RSHIFT")) rshift = atoi(getenv("RSHIFT"));
    if (getenv("RMIN")) rmin = atoi(getenv("RMIN"));
    recmin = getenv("RECMIN") ? atoi(getenv("RECMIN")) : 0;
    block = getenv("BLOCK") ? atoi(getenv("BLOCK")) : 0;
    walk2 = getenv("WALK2") ? atoi(getenv("WALK2")) : 0;
    xs = 0x12345678u ^ (getenv("SEED") ? (u32)atoi(getenv("SEED")) * 2654435761u : 0);
    walkk = getenv("WALKK") ? atoi(getenv("WALKK")) : 1;
    reph = getenv("REPH") ? atoi(getenv("REPH")) : 0;
    if (reph) target = 9;   /* track best-trail phases only (not used for decisions) */
    for (int b = 0; b < 64; b++) { double x = pow(0.9 + b, -2.06) / pow(0.9, -2.06) * 65535.0; wtab[b] = x < 1 ? 1 : (int)x; }
    walkpct = getenv("WALK") ? atoi(getenv("WALK")) : 0;
    mark = calloc(n + 1, 1); mstack = malloc(4 * (n + 1)); toclear = malloc(4 * (n + 1));
    redpol = getenv("REDPOL") ? atoi(getenv("REDPOL")) : 0;
    vsids = getenv("VSIDS") ? atoi(getenv("VSIDS")) : 0;
    if (getenv("VDECAY")) vdecay = atoi(getenv("VDECAY")) / 100.0;
    act = calloc(n + 1, sizeof(double)); heap = calloc(n + 1, sizeof(int)); hpos = malloc((n + 1) * sizeof(int));
    for (int i = 0; i <= n; i++) hpos[i] = -1;
    if (vsids) for (int i = n; i >= 1; i--) hins(i);
    tgt = calloc(n + 1, 1);
    for (int i = 1; i <= n; i++) { phase[i] = phase_init; tgt[i] = phase_init; }
    for (int i = 1; i <= n; i++) { prv[i] = i - 1; nxt[i] = i < n ? i + 1 : 0; stamp[i] = i; }
    first = n ? 1 : 0; last = n; stampctr = n; search = n; search_stamp = n; cyc += n + 4;
    i64 lu = 1, lv = 1, rlimit = luby_unit, since = 0, next_reduce = reduce_first, red_int = reduce_first;
    if (!reject_f && !unsat_f && symb) sym_units();
    if (reject_f) res = "REJECT";
    else if (unsat_f) res = "UNSAT";
    else if (xorge && xor_ge()) res = "UNSAT";
    else for (;;) {
        int confl = propagate();
        if (confl) {
            cyc += 4;
            if (dl == 0) { res = "UNSAT"; break; }
            conflicts++; since++;
            if (block) {
                if (conflicts > 10000 && tlen > 1.4 * ema_trail) since = 0;
                ema_trail += (tlen - ema_trail) / 4096.0;
            }
            if (target && (target == 9 || !mode || stable) && tlen > best_trail) {
                best_trail = tlen;
                for (int i = 0; i < tlen; i++) tgt[trail[i] >> 1] = 1 - (trail[i] & 1);
                cyc += tlen;
            }
            if (conflicts >= cap || cyc > maxcyc) { res = "UNKNOWN"; break; }
            if ((A >> 1) - (freep >> 1) < (n >> 1) + 8) {
                backtrack(0); emerg = emerg + 1 > 2 ? 2 : emerg + 1; reduce(emerg); continue;
            }
            analyze(confl);
            if (vsids) vinc /= vdecay;
            ema_fast += ((last_lbd << 16) - ema_fast) >> 5;
            ema_slow += ((last_lbd << 16) - ema_slow) >> 12;
            continue;
        }
        if (mode && conflicts >= next_switch) {
            stable = !stable; mode_len *= 2; next_switch = conflicts + mode_len;
            if (stable) { for (int i = 1; i <= n; i++) tgt[i] = phase[i]; cyc += n; best_trail = 0; lu = 1; lv = 1; rlimit = luby_unit; }
            since = 0;
        }
        int use_ema = mode ? !stable : emarestart;
        if (use_ema ? (since >= rmin && ema_fast > ema_slow + (ema_slow >> rshift)) : since >= rlimit) {
            since = 0; restarts++;
            if ((lu & -lu) == lv) { lu++; lv = 1; } else lv *= 2;
            rlimit = lv * luby_unit;
            backtrack(0);
            if (target == 1) best_trail = 0;
            if (conflicts >= next_reduce) { red_int += reduce_inc; next_reduce = conflicts + red_int * ((b3 && (i64)lstart * 4 > (i64)A * 3) ? 2 : 1); emerg = 0; reduce(0);
                if (walk2) {
                    nred++;
                    char act = 'W';
                    if (reph == 1) { static const char *cyc6 = "OWIWBW"; act = cyc6[nreph++ % 6]; }
                    else if (reph == 2) { if (nred % walkk == 0) act = (nreph++ & 1) ? 'B' : 'W'; else act = '-'; }
                    if (act == 'W') { if (nred % walkk == 0 && walk_hw()) reduce(3); }
                    else if (act == 'O') { for (int x = 1; x <= n; x++) phase[x] = 0; cyc += n; }
                    else if (act == 'I') { for (int x = 1; x <= n; x++) phase[x] = 1; cyc += n; }
                    else if (act == 'B') { for (int x = 1; x <= n; x++) phase[x] = tgt[x]; cyc += n; best_trail = 0; }
                }
                if (walkpct) { walk((cyc - last_walk_cyc) * walkpct / 100); last_walk_cyc = cyc; }
                if (vivn) vivify(); }
            continue;
        }
        int v;
        if (vsids == 1 || (vsids == 2 && stable)) {
            v = 0;
            while (hsize) { int x = hpop(); cyc += 12; if (!val[x]) { v = x; break; } }
            if (v) hins(v);  /* keep in heap: removed again when popped while assigned */
            if (!v) { v = search; while (v && val[v]) v = prv[v]; }
        } else {
        v = search;
        while (v && val[v]) { v = prv[v]; cyc += 2; }
        }
        cyc += 3;
        if (!v) { res = "SAT"; break; }
        search = v; search_stamp = stamp[v];
        dl++; decisions++;
        assign(2 * v + (1 - ((target && target != 9 && (!mode || stable)) ? tgt[v] : phase[v])), dl, 0);
    }
    if (vivn) fprintf(stderr, "viv tried %lld shortened %lld lits_saved %lld\n", viv_tried, viv_short, viv_lits_saved);
    if (walkpct || walk2) fprintf(stderr, "walks %lld skipped %lld flips %lld\n", walks, walk_skipped, walkflips);
    if (sortbump) fprintf(stderr, "avg_na %.1f\n", (double)sum_na / (conflicts ? conflicts : 1));
    printf("%.*s,%s,%lld,%lld,%lld,%lld,%lld,%lld,%.1f\n", (int)(strlen(name) - 4), name, res, conflicts,
           decisions, cyc, conflicts ? cyc / conflicts : 0, restarts, reduces,
           (double)(clock() - t0) / CLOCKS_PER_SEC);
    return 0;
}
