# Team Lovelace — working notes

Read this first after any restart. Mission: /etc/study-mission.md. Deadline 2026-12-09 16:00 UTC.
Budget: /srv/status/budget.txt ($500 whole study). Be frugal: prefer few, long-running teammates.

## Key facts (from rules + our analysis)
- Score = PAR-2 x (1 + chip_share). T=200 s here, unsolved = 400 s.
- Public set: 70 instances (/srv/instances, decompressed copies in /tmp/inst — regenerate with xz -dc).
  Max vars 2520 (except MRB0-131: 16278 vars, 988 clauses), max clauses 10430, max lits 56810.
- Many instances are very hard (CaDiCaL fails at 2M conflicts) — see tools/ref_part*.log/csv.
  So PAR-2 is dominated by the count of solved instances. Each extra solve ~ -2% PAR-2.
- chip_share matters a lot: 1+chip_share multiplies the score. A design using 0.3 of the chip
  is 30% worse than a tiny one at equal PAR-2. Keep BRAM/LUT/FF use modest.
- One entry per 3 h in beta. Waiting entry can be replaced by a newer tag.

## Design plan (v1)
CDCL solver, sequential FSM in Amaranth, clause DB in block RAM:
- 2-watched-literal BCP with watch lists embedded in clauses (per-literal head + per-clause next ptrs).
- 1UIP conflict analysis, non-chronological backtrack, phase saving.
- Decision heuristic: VMTF (cheap in HW) or VSIDS-lite.
- Restarts (Luby/glucose-style), learned-clause deletion when store fills.
- Deterministic: all state cleared on abort; fixed seeds.
- Python golden model (tools/) with the same algorithm, validated vs pysat on all instances.

## Team
- lead (me): infra, reference results, submissions, coordination.
- hw: CDCL design + simulation tests (spawned 2026-12-04).

## Next steps
1. Golden model + Amaranth CDCL, simulate on small instances.
2. Synth/PnR locally, pick clock, submit submission-1 ASAP.
3. Improve heuristics / capacity / fmax.

## Hardware solver (hw teammate) — status 2026-12-04 evening
Files: solver.py (whole design; params at top: VB var bits, AW arena word bits, EMA, SORT_CAP,
REDUCE_FIRST/INC, KEEP_LBD), tools/model.py (golden model: same algorithm => identical conflict
counts to HW sim), tools/cmodel.c (C port, ~100x faster, identical counts; also cycle estimate
calibrated vs sim within ~5%; env toggles MINIMIZE/EMA/SORTBUMP (now default in HW: all 1),
TARGET/PHASE experiments). No gcc on host: build with the mrg docker image:
`docker run --rm -v $PWD/tools:/src -v /tmp:/out ghcr.io/manhattanreasoning/mrg-sandbox@sha256:63d944155353a114e736cc6f73c03c4a6bdce96e38a29a24d24398729aa51fcd gcc -O2 -static -o /out/cmodel /src/cmodel.c`
Run: `MINIMIZE=1 EMA=1 SORTBUMP=1 MAXCYC=14000000000 /tmp/cmodel f.cnf 100000000 32768 18 512`
(args: cap, arena halfwords=2*2^AW, stamp bits, luby unit(unused with EMA)).
Tests: `pytest tests/` (~1 min; HW sim through Entry shell vs pysat + golden-model conflict counts,
abort mid-solve then identical cycle count). `python tests/fuzz_hw.py SEED N aw=9 sort_cap=16 ...`
for bigger fuzz (all passing). tools/core_pnr.sh = out-of-context pnr: its BRAM timing is WRONG
(5.8ns clk-to-q), don't trust it. For real critical paths run nextpnr inside the sandbox after
`mrg pnr` (see git log 95dff82 message / this note): cloud_fpga_soc.json in /tmp/mrg_build_*/soc/gateware.

Mode switching (v3): focused (EMA restarts) / stable (Luby unit 512) alternate, first switch at
5000 conflicts, doubling (MODE param; cmodel env MODE=5000). Model: +1 solved (009).
Algorithm: 2WL with watch lists threaded through clauses; 1UIP; local minimization; LBD;
VMTF with bumps sorted by stamp (merge sort, <=256 vars); glucose EMA restarts (fast 1/32,
slow 1/4096, restart if fast > 1.25 slow and >=50 conflicts); phase saving (init false);
reduce every 2000+300k conflicts at restart (keep used-since-last-reduce or lbd<=2), plus
emergency reduce when arena free < n/2+8 words (levels: keep lbd<=2, then drop all learned;
level persists until the next periodic reduce). Reduce rebuilds all watches, re-propagates level 0.
Arena layout (HW): word a = {lit1,lit0}, a+1 = {next1,next0}, a+2.. = lits, END bit 16;
learned header {used,lbd} at a-1. Abort -> CLEAR (2V cycles) with idle high, load stalled.

Build (VB=11: 2047 vars, AW=14: 16K words): ~6.4k LUT, 1.8k FF, 54 BRAM (SoC baseline
5468 LUT/2694 FF/25 BRAM subtracted), Fmax 72-82 MHz across runs (SoC pnr is not
deterministic) -> clock_hz 75 MHz (two runs at 75 target: 76.7, 78.3 met). Fall back to 70 if timing fails.
After 5868d37 (all arena read addresses from registers): 83.4 MHz at 80 target. NOTE the official
nextpnr runs with --timing-allow-fail: an over-clocked build is NOT rejected, it may just compute
wrong answers -> always keep >= ~8% Fmax margin over clock_hz.
Full-size sim check: MRB0-083 through Entry shell = UNSAT, 3910 conflicts, 2.88M cycles (model 2.84M). PLL: 50 MHz SoC + design clock must share a VCO; 90 fails,
87.5/80/75/70 work.
C-model estimate @75 MHz/200 s: 12 public solved (047 049 052 058 059 061 062 066 083 102
7c20 e234); with AW=15 also 100 and 196. CaDiCaL (2M conflicts) solves 21.
Ideas not done: target phases/rephasing (TARGET=1 in cmodel: no gain), Luby vs EMA mix,
bigger arena (AW=15, +32 BRAM), dense 3-lits/word layout, registered BRAM outputs for Fmax.

## Lead decisions (keep in mind)
- FINAL ranking = 140 held-out instances (T=1000 s there!), not the public 70. Don't overfit capacity
  or heuristics to the public set. Keep max_vars >= 2047.
- Final round T=1000 s: an instance solved in 200-1000 s counts there. Long-run robustness matters
  (no counter overflows, arena reduce must keep working for 1000 s at our clock).
- Budget target: <= ~$4/h average. Teammates work in capped rounds, then stop.

### Long-run (T=1000 s) counter check (hw, by inspection of widths)
At 75 MHz, 1000 s = 7.5e10 cycles, which is at most ~1e8 conflicts (>= ~700 cycles/conflict).
- conflicts, since, next_reduce, red_int, mode_len, next_switch: 32-bit, all well below 2^32.
  mode_len doubles from 5000, so it stays < 2^32 for 19 switches, i.e. 5e9 conflicts.
- VMTF stamps (18-bit): renumbered when they reach SMAX. Tested in the fuzz runs with sw=8/9.
- levstamp (16-bit LBD stamp) wraps; the only effect is a rare LBD miscount, which is heuristic only.
- EMA accumulators: signed 26-bit, value <= 63<<16 < 2^22.
- Luby lu/lv: 20-bit, reset at each stable-phase start. rlimit = lv*512 < 2^29.
- Emergency reduce levels guarantee progress when the arena is full (drop-all-learned level).

### Round 3 (hw, 2026-12-05)
- BRAM 54 -> 52 (commit "BRAM -2"): the seen bit is now inside vinfo, and the LBD level stamp is 9 bits.
  SoC pnr: 89.2 MHz at the 75 MHz target.
  Why 20 per-variable BRAMs remain: each 2048-deep memory costs ceil(width/9) BRAMs.
  heads 4096x15=4, vinfo 15b=2, reason 14b=2, levstamp 9b=1, trail 12b=2, prev 11b=2,
  next 11b=2, stamp 18b=2, analyzed 11b=2, sortbuf 512x29=1.
  Further cuts need more cycles or more complexity, for about 1 BRAM each:
  packing prev+next (needs read-modify-write in bump), or dropping the analyzed list (needs epoch-based seen).
- Reduce-parameter sweep on the 48 public instances that fit (C model, 70 MHz, 200 s), varying reduce first/inc and keep_lbd:
  2000/300/2 (current) 12 solved; 1000/200/2 10; 4000/600/2 11; 2000/300/3 12.
  The current settings are kept. Differences of +-1 solved instance are run-to-run noise.

### Round 4 (hw): speed vs search
Missed instances, run in the C model at 1000 s / 75 MHz (current HW algorithm). Our conflicts vs CaDiCaL's:
- 009: SAT after 20.7M conflicts at 888 s (CaDiCaL 1.77M).
- 018: still UNKNOWN after 56M conflicts (CaDiCaL UNSAT at 443K).
- 034/035/036: UNKNOWN after 22M conflicts each (CaDiCaL SAT at 0.3-1.4M).
- 5457: UNKNOWN after 10M (CaDiCaL 116K).
- 059: 44 s; e234: 168 s.
Speed is about 1.3-3.4k cycles/conflict (7k on 5457, whose arena is nearly full).
=> SEARCH is the bottleneck: we need 12-100x+ more conflicts than CaDiCaL, so a 1.3x BCP speedup is
   worth little. On these instances, 1000 s instead of 200 s only adds 009.
Tried in the C model (none is a clear win; on the broad 48-instance set results vary by +-1 solved):
VSIDS heap (VSIDS=1/2), glucose-style reduce keeping the better half by LBD (REDPOL=1),
EMA restart margins 1.125/1.06 (RSHIFT=3/4), pure glucose mode (MODE=0), target phases.
Reference points: minisat fails 018/036/5457/009 at 5M conflicts; glucose solves 018 (254K) and 5457 (4.1M).
tools/probsat.c (SLS, test only) solves 034 (0.9M flips) and 035 (51M flips) but not 036 and others.
A hardware SLS would need occurrence lists (about an extra arena of BRAM), so it was not pursued.
Remaining ideas: glucose-style recursive minimization plus restart blocking; inprocessing (vivification) of learned clauses.

### Round 5 (hw): walk rephasing — clear win in the C model
WALK=10 in tools/cmodel.c runs a probSAT walk at every periodic reduce.
- Walk setup: original clauses only, starting from the saved phases. Cycle budget = 10% of the cycles since the last walk.
- Cycle-cost model: build ~2/literal; per flip ~3 + scan of the occurrence lists of the candidate literals + 2 per occurrence update.
- Space check: the walk is skipped unless the free arena holds L + 2m + 2n + 2 halfwords.
- The best (fewest-unsat) assignment found by the walk becomes the saved phases.
Results on the 48 fitting public instances (base = current HW algorithm):
- 200 s:  base 12 solved, WALK=10 14 (adds 034 035 036; e234 moves to 531 s), WALK=4 13.
- 1000 s: base 13, WALK=10 16 (009 034 035 036 047 049 052 058 059 061 062 066 083 102 7c20 e234).
- No wrong answers; the only UNSAT is 083.
RECMIN=1 + BLOCK=1 (glucose recursive minimization + restart blocking) was worse: 11 at 200 s.
HW port plan: walk states using the free arena for occurrence lists (literal-indexed offsets kept
in the heads memory after it is cleared at reduce), per-clause true counts and the unsat list.
Add a 64-entry break-weight table, an LFSR (seeded on abort), and a multiplier for random selection.
After the walk, rebuild the watches (reduce already does this).

### Round 6 (hw): walk (probSAT rephasing) ported to HW — commit below
Algorithm (solver.py states WK0..WE1; tools/model.py walk(); cmodel WALK2=8):
- Trigger: every periodic reduce (rlevel 0), after the reduce.
- Tick budget = (conflicts since last walk) << WALK_SHIFT(8). One tick = one occurrence-list entry visited.
- Skipped if the free arena has < ((ol_lits + ol_cls) >> 1) + 4 words; ol_* are counted at load.
- Free arena holds the occurrence lists (built by count / prefix-sum / fill passes, offsets kept in
  heads[]) and the unsat list. Each original clause's next-pointer word holds {wh, true-count}.
- Walk assignment = vinfo phase bit; best = new vinfo BEST bit. Start from saved phases
  (value for level-0 assigned vars).
- probSAT step:
  - Clause: uniform choice from the unsat list by rejection sampling on xorshift32 & mask.
  - Literal: break counts (cap 63) give weights from a 64-entry table ~ (0.9+b)^-2.06.
  - Choice: th = (r16*sum)>>16 by a 16-step shift-add (no DSP); pick the first literal with cumulative weight > th.
    Only the first 64 literals of a clause are considered.
- End: phase := best, then a keep-all reduce (rlevel 3) relinks every watch.
- xorshift seed 0x12345678 is set at START. All walk state is rebuilt per walk and abort-safe.
- Literal order inside clauses = current arena order (watch moves permute it): the model reads the arena.
Tests: pytest (incl. test_walk_heavy: frequent walks, HW = model = pysat), fuzz with walks.
Resources (SoC-subtracted): ~9.2k LUT, 2.7k FF, 53 BRAM (+1: wmem 64x28), 0 DSP.
Timing: Fmax 64-75 MHz at a 75 target (the bigger design has longer arena-data->address routing),
73.3 MHz at a 65 target -> clock_hz 65 MHz.
C model (75 MHz basis), 48 fitting public instances:
- 200 s: 13 solved (base 12).
- 1000 s: 15 solved (base 13): 034 035 036 047 049 052 058 059 061 062 066 083 102 7c20 e234.
Ideas: recover Fmax (pipeline the arena read-data mux / BCP advance) to get back to 75+ MHz.

### Round 7 (hw): clock back to 75 MHz, wmem in LUTs
- BCP visit re-pipelined (states PCA/PCB/PCC): the arena read address now comes ONLY from
  registers (ar.addr = ar_reg). There are no BRAM-data -> BRAM-address paths left.
  - Order: next-pointer word first, then the literal word.
  - The next-pointer word of nxt is read speculatively, so satisfied visits still take 2 cycles.
  - Cost: +1 cycle per propagated literal (P3) and +1 per watch move. C model: about +3% cycles.
- The walk weight memory has attrs ram_style=distributed, so it is now LUTRAM (BRAM 53 -> 52).
- SoC pnr: Fmax 85.2 MHz at the 75 target, timing met -> clock_hz 75 MHz.
  Resources: ~9.2k LUT, 2.6k FF, 52 BRAM, 0 DSP (SoC subtracted).
- C model at 75 MHz / 200 s, 48 fitting instances: 13 solved:
  034 035 047 049 052 058 059 061 062 066 083 102 7c20.
- Tests: pytest (incl. walk-heavy) and 3 fuzz configs with walks all pass.

### Round 8 (hw): walk tuning (C model, 48 fitting instances, 75 MHz)
Solved at 200 s for walk-RNG seeds 0/1/2 (SEED env in cmodel):
- WALK2=8 K=1 (round 7): 13/13/13.
- shift 9, K=2: 15/13/14.
- shift 9, K=4: 16/13/15 (avg 14.7).
- shift 9, K=8: 14.  shift 10, K=4: 13.  shift 8, K=2: 13.  shift 8, K=4: 12.  shift 7: 13.  shift 9, K=1: 12.
- REPH=1 (CaDiCaL-like O,W,I,W,B,W rephase cycle with best-trail phases): 12/13, no gain.
=> Longer, less frequent walks win. New default: WALK_SHIFT=9, WALK_K=4: walk at every 4th
   periodic reduce, budget 512 ticks per conflict since the last walk.
   1000 s (seed 0): 16 solved, all within 136 s:
   009 034 035 036 047 049 052 058 059 061 062 066 083 102 7c20 e234.
HW: nred counter; walk when (nred & (K-1)) == 0. SoC pnr 78.9 MHz at 75 target (met; margin
smaller than the earlier 85 run, which is pnr noise).

### Round 9 (hw): capacity without more BRAM
- Denser layouts don't help enough. Arena words needed by the original clauses:

  | Instance | Current layout | 3 lits/word (or fully bit-packed) |
  |---|---|---|
  | 100 | 16.6K | 11.0K |
  | 195 | 18.8K | 16.1K |
  | 196 | 20.8K | 17.5K |

  196 has 4315 binary clauses, and every clause still needs its next-pointer word.
  So with 16K words a dense layout only unlocks 100 (+1), at the price of a large rewrite. Not done.
- Non-power-of-2 arena: solver.py now has an ADEPTH parameter.
  AW=15, ADEPTH=24576 costs 48 arena BRAM (+16 vs 32).
  Fuzz with non-power-of-2 depths passes.
  SoC pnr of that build: 79.5 MHz at the 75 target (met), ~9.6k LUT, 68 BRAM.
- C model at 75 MHz, 200 s, all 70 public instances, walk seeds 0/1/2:

  | Arena | Solved per seed | Average |
  |---|---|---|
  | 16K (current) | 16/13/15 | 14.7 |
  | 24K | 15/15/17 | 15.7 |
  | 32K (seed 0 only) | adds 195 (25 s) | – |

  At 24K, 100 (0 s) and 196 (0 s) are always gained. 195 needs the walk space that 32K gives.
- Defaults are left at AW=14 / ADEPTH=16384. To build the 24K variant, set AW=15 and ADEPTH=24576 in solver.py.
- 2026-12-05 lead: submission-8 (24K arena) scored 15 on the board vs 16 for submission-7 (16K): it gained 100/196 but lost 009/059/e234 to search-path noise. The real board can disagree with the model by ±2 solved. Default is back to 16K (identical to 06858ab). Only adopt a change if it wins across several seeds AND at 1000 s, since the final is held-out at T=1000 s. The LAST submission before the deadline is presumably the final entry, so it must be the best robust build.

### Round 10 (hw): 1000 s evaluation, 16K vs 24K arena
C model, 75 MHz, T=1000 s, all 70 public instances, PAR-2 with a 2000 s penalty.
Script: /tmp/run1k.sh (WALK2=9 WALKK=4 MODE=5000 ...).

| Arena | Seed 0 | Seed 1 | Seed 2 | Average |
|---|---|---|---|---|
| 16K: solved | 16 | 15 | 16 | 15.7 |
| 16K: PAR-2 | 1546.6 | 1588.3 | 1557.7 | 1564.2 |
| 24K: solved | 19 | 19 | 20 | 19.3 |
| 24K: PAR-2 | 1483.9 | 1481.3 | 1454.0 | 1473.1 (-5.8%) |

- Per-instance solve counts over the 3 seeds are stable at 1000 s.
  - 16K: all of its solved set 3/3, except 009 at 2/3.
  - 24K: adds 100, 195 and 196 at 3/3, plus 5457 at 1/3 and 154 at 1/3.
- At 1000 s, 24K is a robust +3.6 solved: PAR-2 -5.8% against (1+chip) +1.7%.
  The 200 s public loss of submission-8 (009, 059, e234) is the 200 s variance of near-limit instances.
- 2026-12-06 lead DECISION: default arena = 24K (AW=15, ADEPTH=24576). Reason: the final is held-out at T=1000 s. In the C model at 1000 s over 3 seeds, 24K averages 19.3 solved and PAR-2 1473, against 15.7 and 1564 for 16K. The gain is stable per instance (100, 195, 196 in every seed). The 200 s alpha board loss in submission-8 was near-limit noise. The build is identical to 8f38108 (submission-8), which is already the latest tag. Any future change must keep winning at 1000 s over several seeds.
- 2026-12-06 lead: the 32K arena (ADEPTH=32768) got 17 solved and PAR-2 1522 at 1000 s on seed 0, worse than 24K (19 and 1484) and with more chip. Seeds 1 and 2 died without output, and I didn't rerun them. Rejected; 24K stays.

### Round 11 (hw): search ideas at 1000 s (C model, 24K arena, 75 MHz)
Baseline per seed: seed 0 19 solved / PAR-2 1484; seed 1 19 / 1481 (3-seed average 19.3 / 1473).
Ideas (scripts: /tmp/run1kx.sh, results in /tmp/kx_*):

| Idea | Seed 0 | Seed 1 | Verdict |
|---|---|---|---|
| A: MODE=2000 (first stable/focused switch at 2k) | 18 / 1495.7 | 18 / 1500.7 | worse |
| B: WALK2=10 WALKK=8 (rarer, 2x longer walks) | 19 / 1484.5 | 18 / 1500.2 | worse |
| C: REPH=2 (at walk points alternate walk / best-trail phases) | 19 / 1472.3 | 18 / 1499.0 | fails seed 1 |

None passes the acceptance rule (no drop in solved, PAR-2 -1.5%). The HW is unchanged.
The current setting (MODE=5000, WALK2=9, WALKK=4, no rephase) seems to be at a local optimum.

### Round 12 (hw): speed profile; nothing merged (record: branch r12-relink, 1fbbd1c)
Cycle share (%), C model, 24K arena, first 300K conflicts:

| inst | trail-lit | visit-true | visit-other | scan | move | unit | analyze | minimize | sort | bump | backtrack | decide | reduce | walk | cyc/conf |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 018 | 1.6 | 24.0 | 2.7 | 7.3 | 5.3 | 0.2 | 7.4 | 3.8 | 10.4 | 5.2 | 1.3 | 0.6 | 1.2 | 28.8 | 2186 |
| 001 | 3.5 | 7.7 | 3.8 | 11.6 | 6.0 | 0.7 | 8.5 | 2.5 | 14.3 | 5.3 | 2.3 | 0.4 | 0.8 | 32.3 | 5660 |
| 023 | 1.5 | 5.0 | 2.7 | 23.8 | 5.1 | 0.3 | 8.8 | 6.5 | 19.5 | 7.3 | 1.2 | 0.7 | 2.3 | 15.4 | 4447 |
| 154 | 7.5 | 8.8 | 7.4 | 11.1 | 9.6 | 1.7 | 9.1 | 2.9 | 13.8 | 5.0 | 5.4 | 0.4 | 1.6 | 15.5 | 6056 |
| 5457 | 11.5 | 15.5 | 9.3 | 11.3 | 10.3 | 2.6 | 11.5 | 1.9 | 12.0 | 4.4 | 7.8 | 0.2 | 1.1 | 0.6 | 7880 |
| 172 | 5.9 | 3.1 | 4.0 | 4.4 | 3.8 | 1.2 | 7.3 | 2.1 | 11.0 | 4.5 | 4.0 | 1.0 | 47.6 | 0.0 | 4127 |

The sort share is the model's estimate, about 1.6x the real HW cost.
172 thrashes in reduce: 8889 reduces in 300K conflicts, because the arena is nearly full of originals.

- Dropped (a), separate original/learned watch heads: it changes the watch-visit order, so the search cannot stay identical.
- Dropped the bump/sort speedup: the HW merge already does 1 element/cycle, and a faster bump saves about 1%.
- Built a pipelined relink of original clauses (4 instead of 8 cycles per clause), search-identical.
  - Cycles: -2.3% overall, -22% on the 172 family.
  - 1000 s, seed 0: 19 / 1483.9, the same as baseline.
  - SoC pnr: 76.1-77.6 MHz at the 75 target, below the 78 rule.
    Critical path: state -> arena read-address mux -> arena output-mux select FF.
  - Not merged; kept on branch r12-relink.

### Round 13 (hw, started 2026-12-07 23:00 UTC, cap $35)
After the organizers' reminder (don't idle while budget remains), the lead started one more capped search round, using the same 1000 s multi-seed acceptance rule.
- A: vivification of learned clauses at reduce.
- B: reduce tiers/schedule (KEEP_LBD=3, tier-2 used LBD<=6, a longer reduce interval when the arena is full of originals).
The C-model screen ends by 2026-12-08 22:00. An RTL port happens only if an idea passes, with a tagged build by 2026-12-09 06:00. Otherwise the final entry stays submission-10 (9645696).

### Round 13 (hw): reduce tiers + vivification, C model, 1000 s, 24K arena, 75 MHz, all 70 instances
Baseline (solved / PAR-2 at 2000 s): seed 0 19 / 1484, seed 1 19 / 1481, seed 2 20 / 1454.

| Idea (cmodel env) | Seed 0 | Seed 1 | Seed 2 | Verdict |
|---|---|---|---|---|
| B1: KEEPLBD=3 | 16 / 1553.4 | 19 / 1475.5 | - | fail |
| B2: TIER2=1 (keep lbd<=2, or used & lbd<=6) | 19 / 1469.3 | 20 / 1452.3 | 18 / 1510.3 | fail (3-seed avg 19.0 / 1477.3) |
| A: VIVN=64 (vivify 64 learned clauses with lbd<=6 per periodic reduce) | 16 / 1557.6 | stopped | - | fail |

- B3 (double the reduce interval when originals fill >75% of the arena) was not run: out of time and budget,
  and it only affects the 172-type instances we don't solve.
- Vivification soundness was checked: 600 random CNFs, SAT/UNSAT always matched minisat.
  A first version had a bug: the scan pointer survived compaction. It was fixed before the 1000 s run.
- Nothing passed, so RTL is unchanged.
- 2026-12-08 06:00 lead: round 13 is closed and no idea passed. The final entry stays submission-10 (9645696: 24K arena, 75 MHz, paper attached). Don't re-tag for paper-only changes: a resubmission risks another platform error and gains nothing. hw is paused.

### Round 14 (hw, cap $45): XOR + Gaussian elimination pre-pass (started 2026-12-08 08:30)
- Trigger: Shannon jumped to 26 solved / score 295.039. Our analysis (tools/xor/ge_check.py, k=2..5 XORs, shuffled clauses) found 5 public UNKNOWN instances that GF(2) elimination alone proves UNSAT: MRB0-001, 017, 084, 088, 089. k=2 XORs are needed for 001 and 084.
- Other XOR-heavy instances (094, 129, 130, 171, 186, 195, 148, MRB1-5457) are consistent systems mixed with ordinary clauses, so GE alone doesn't solve them.
- Plan: a pre-pass that only proves UNSAT, so search is unchanged otherwise. Model parity, pysat fuzz, pnr. Commit ready by 2026-12-09 04:00; the lead tags it.

### Round 14 (hw): XOR detection + GF(2) elimination pre-pass (default on, XOR=True)
Runs once after load, before CDCL. It can only prove UNSAT; if the XOR system is consistent, CDCL runs unchanged.
Algorithm (identical in tools/model.py xor_ge, tools/cmodel.c xor_ge, solver.py states XW0..XEND):
- Occurrence lists come from the walk's count/fill passes (xmode).
- Candidate c: original clause with 2..5 literals and distinct variables.
- Scan the occurrence lists of both literals of c's smallest variable. A match d has the same length,
  distinct variables, and all its variables in c's set. Its pattern = sign bits in c's literal order.
- c is skipped if a match with a lower address has c's negation parity (dedup).
- Emit a row if all 2^(k-1) patterns of that parity are present; rhs = 1 - parity.
- Rows are W = (n+32)>>5 words of 32 bits (bit v = var v, bit 0 = rhs), stored in the free arena after the
  occurrence lists. They are eliminated in emission order by their lowest variable bit, with the pivot
  row address per variable kept in the reason memory (cleared first).
  An all-zero row with rhs = 1 means UNSAT (res=2).
- No claim (fall back to CDCL) if: the occurrence lists don't fit, the next row doesn't fit,
  or more than 2^24 word-ops are used.
- Afterwards a keep-all reduce (rlevel 3) rebuilds the watch lists. They are identical to load-time
  lists, so the search is unchanged.
Checks:
- tools/fuzz_xor.py: 4200 random XOR systems vs pysat, all agree; 811 GE-UNSAT.
  Systems are consistent and inconsistent, k=2..5, with shuffled clauses, permuted literal order,
  duplicates, almost-XOR groups and extra clauses.
- tests/test_xor.py plus extra batches: 122 instances in RTL sim; results and conflict counts equal the
  model and pysat. This includes an aw=8 case where the space checks fail. The full pytest suite passes.
- RTL sim full-size: MRB0-017 UNSAT in 20.5K cycles, MRB0-088 UNSAT in 65.4K cycles.
- C model, 1000 s, seed 0, 24K arena: 24 solved / PAR-2 1341.1 (baseline 19 / 1484, -9.6%).
  The only changes are +UNSAT on 001, 017, 084, 088, 089.
Resources (SoC subtracted): ~12.0k LUT, 3.1k FF, 68 BRAM, 0 DSP.
SoC pnr at the 75 target over four runs of the final design: 66.7, 82.3, 81.1, 78.7 MHz.
Large run-to-run variance; one run fell below 75.
- Clock set to 65 MHz (lead decision: one unknown-seed official pnr run + timing-allow-fail).
  SoC pnr at the 65 target, 4 runs: 74.4 / 76.3 / 81.1 / 71.0 MHz, all >= 68.
  C model at 65 MHz, 1000 s, seed 0: 24 solved / PAR-2 1345.2 (at 75 MHz: 24 / 1341.1).
- 2026-12-08 12:45 lead: submission-11 (3d23124, XOR/GE, 65 MHz) scored 20/70, PAR-2 288.587, score 325.163, 0 wrong, rank 2. It is now the final entry. The paper (docs/paper.md) should get an XOR/GE section before the deadline; see LOG.

### Round 15 (hw, cap $40): value-symmetry-breaking pre-pass (started 2026-12-08 13:00)
- MRB0-068, 074, 076 and MRB1-7aaf are graph-colouring grids. They are R all-positive row clauses of length C, plus same-column negative binaries, with the edge set identical in every column, so they have full column symmetry (tools/xor/symchk.py).
- Adding x(i,j)=false for j>i makes CaDiCaL prove UNSAT in 1 conflict (tools/xor/symb.py). Without it, CaDiCaL fails at 2M conflicts.
- Why it is sound: every non-row clause is negative, so a row can be reduced to one true var. The columns are interchangeable, so colours can be relabelled in order of first use.
- The detection must establish both conditions exactly; otherwise the pass makes no claim. Commit due 2026-12-09 06:00.

### Round 15 (hw): value-symmetry-breaking pre-pass for colouring grids (default on, SYM=True)
Runs once after load, before VINIT. It can only add units. When the checks fail it makes no claim,
writes nothing persistent, and the search is identical.
Soundness: see the sym_units docstring in tools/model.py (also summarised in solver.py).
- (a) Every non-row clause is a purely negative binary, so a model can keep exactly one true var per row.
- (b) The clause set is invariant under the cyclic column shift, so every column has the same edge set;
  hence every column permutation is a symmetry. Relabelling colours by first use gives a model where
  row i uses colour <= i, so x(i, j) = false for j > i keeps satisfiability.
Checks (identical in model.py, cmodel.c and the RTL states SY0..SU1):
- no load-time units;
- rows (all-positive clauses) have equal length C >= 3, are disjoint, and cover 1..n;
- every other clause is a negative binary with the same column and different rows;
- each binary (a, b) has its shifted twin (column+1 mod C) in the watch list of -a', within <= 2^24 steps.
Tables: stamp = row base (r*C), vprev = column, vnext[r*C + c] = var.
Units are put on the trail in order i = 0.., j = i+1..C-1.
Validation:
- tools/fuzz_sym.py: 5000 random grids (C = 3..8) vs pysat, all agree.
  Near misses (missing edge, mixed clause, same-row binary, duplicate row) never claim.
- tests/test_sym.py plus 80 more RTL-sim instances: HW = model = pysat, including conflict counts.
- Full pytest suite passes. RTL sim of MRB0-068: UNSAT in 349K cycles.
- C model, 65 MHz, 1000 s, seed 0: 28 solved / PAR-2 1230.9 (R14: 24 / 1345.2).
  The only changes are UNSAT on 068, 074, 076 and MRB1-7aaf.
- Timing: the first build gave 65-73 MHz. Cause: a conditional arena address in SA3 that depended on
  stamp data. After the fix, SoC pnr at the 65 target, 4 runs: 76.1 / 77.9 / 76.8 / 73.2 MHz.
- Resources (SoC subtracted): ~13.1k LUT, 3.3k FF, 68 BRAM, 0 DSP.
- 2026-12-08 17:35 lead: submission-12 (ad977ad) scored 24/70, score 300.528, rank 2, and is now the final-entry solver. The paper was updated in a288811 (after the tag); tag a paper-only resubmission once the 3 h spacing allows.

### Round 16 (hw, cap $30): exactly-one constraints as GE rows (started 2026-12-08 17:45)
- A positive clause whose var pairs all have negative binaries implies XOR = 1. With these rows, MRB0-106 (perfect matching on K21, odd vertex count) becomes GE-inconsistent; nothing else on the public set changes (tools/xor/eo.py).
- Commit due 2026-12-09 04:00. If this round fails, submission-12 stays final.

### Round 16 (hw): exactly-one (EO) rows in the GE pass
After the XOR loop, a second loop over the original clauses (model.py xor_ge, cmodel.c, RTL EB0..EQ2):
- Eligible clause: all-positive, 2 <= k <= 64 literals, buffered in wmem (LUTRAM).
- For every pair i < j (in order): equal literals -> not EO. Otherwise scan the occurrence list of -a
  for the binary (-a v -b) (other literal = hi if lo == -a else lo).
  Each visited entry costs 1 op of the shared 2^24 cap.
- If every pair is found: emit row XOR(vars) = 1, same matrix/elimination, same no-claim rules.
Sound: EO means exactly one var is true, so the parity is 1.
Validation:
- tools/fuzz_eo.py: 3000 systems vs pysat, all agree.
  Covers matchings (odd/even), pigeonhole, EO+XOR mixes and near misses; near misses never emit an EO row.
- tests/test_eo.py + 60 extra sim instances: HW = model = pysat. Full pytest suite passes.
- RTL sim MRB0-106: UNSAT in 1.28M cycles.
- C model, 65 MHz, 1000 s, seed 0: 29 solved / PAR-2 1202.3 (R15: 28 / 1230.9). Only change: 106 UNSAT.
- SoC pnr at the 65 target, 4 runs: 71.0 / 78.1 / 73.7 / 75.2 MHz.
  Resources (SoC subtracted): ~14.0k LUT, 3.5k FF, 68 BRAM, 0 DSP.
BUG FOUND + FIXED: xmode/eomode were not cleared on abort.
- An EO-row UNSAT ends in DONE with eomode = 1, so the next instance's XOR pass would mis-route.
  Now both flags are cleared on abort and at START0.
- Regression test: tests/test_xor.py::test_no_state_leak_after_xor_unsat. It fails on the old RTL.
- submission-12 (no EO) is not affected: there only xmode could leak, and xmode is only read at the end
  of a fill pass. The XOR pass (XW0) always runs first and clears it. If XW0 is skipped for space, the
  walk's identical space check also always fails, because free only grows.
- 2026-12-08 21:35 lead: submission-13 (d1fab27) scored 25/70, PAR-2 260.0, score 294.971, 0 wrong, rank 2. It is the FINAL entry (solver + current paper). Development is closed; hw is paused. Remaining unsolved families (023/169 grid with column AMO; 149/151-154/MRB1-3bfa/5c8f EO-heavy but GE-consistent; 172-177/994 1419-var 3-CNF) have no cheap exact pre-pass in sight. Don't re-tag unless a real bug turns up.
- 2026-12-08 21:45 lead: not pursued. MRB0-023 and 169 are 'R interchangeable items in C columns, none adjacent' (UNSAT since R > ceil(C/2)). Row-order symmetry breaking (tools/xor/rowsb.py) makes CaDiCaL prove them in about 5K conflicts. It would need permanent binary clauses added at runtime plus an exact row-symmetry check. The gain is about +2, rank 2 is safe, and the risk of a final-round wrong UNSAT outweighs it.

### Round 17 (hw, cap $30): row-symmetry unit bounds (started 2026-12-08 23:45)
- Trigger: Turing passed us at 23:30 (28 solved, 290.255; we have 25 and 294.971).
- Unit-only row-symmetry breaking: x(i,c)=false for c<i or c>C-R+i. It is valid when rows are interchangeable (images under swap(0,1) and the row cycle exist), there is column AMO, and all non-row clauses are negative binaries.
- The exact check (tools/xor/rowsym.py) fires only on MRB0-023 and 169. cmodel20 with the units proves 023 UNSAT in 1506 conflicts; 169 still times out. Expected effect: +1 public.
- Commit due 2026-12-09 05:00; otherwise submission-13 stays final.

### Round 17 (hw): row-symmetry mode of the symmetry pre-pass
Same pass A as R15, but rows only need C >= 2.
Column mode (R15) is tried first when C >= 3. If its structural checks or twin lookups fail, row mode runs.
An effort-cap hit anywhere means no claim.
Row mode checks:
- R >= 2.
- Every binary's images under the row swap 0<->1 and the row cycle r -> r+1 mod R exist
  (looked up in the watch list; one shared step cap).
- Column AMO: (-x(0,c) v -x(1,c)) exists for every c.
If all pass, add units -x(i,c) for c < i or c > C-R+i (order: i, then c).
Soundness (also in model.py sym_units):
- All non-row clauses are negative, so each row can be reduced to one true var.
- Column AMO + row symmetry make the columns distinct.
- The swap and the cycle generate S_R, so rows can be permuted to increasing columns: i <= col(i) <= C-R+i.
RTL states RM0..RU1 reuse the R15 lookup states SB6..SB9 (sy_mode 0/1/2).
Validation:
- tools/fuzz_rowsym.py: 3000 instances vs pysat, all agree; near misses never claim.
  Covers R > C, SAT/UNSAT, symmetric forbidden pairs, and near misses (missing binary, asymmetric
  extra binary, ternary).
- fuzz_sym (column mode) is still OK.
- tests/test_rowsym.py + 60 extra sim instances: HW = model = pysat. Full pytest suite passes (15).
- RTL sim of MRB0-023: the pre-pass leaves 90 units on the trail at cycle 353K, equal to the model.
  The full solve (5.7M cycles) was too slow to simulate.
- C model, 65 MHz, 1000 s, seed 0: 30 solved / PAR-2 1173.8 (R16: 29 / 1202.3). Only change: 023 UNSAT.
- SoC pnr at the 65 target, 4 runs: 73.9 / 77.9 / 76.3 / 74.8 MHz.
  Resources (SoC subtracted): ~14.6k LUT, 3.5k FF, 68 BRAM.

- 2026-12-09 03:45 UTC lead decision: submission-14 (457dcfd) is the FINAL ENTRY: 26/70 solved, score 288.91, 0 wrong, MRB0-023 UNSAT on the board with the model's conflict count. Leaderboard: Shannon 259.743/32, Turing 267.012/32. Closing the gap needs about 6 more solves; the remaining unsolved families were already surveyed and have no cheap exact pass (see the R17 analysis above). With ~$125 left and 12 h to go, no new solver round: the risk of a wrong UNSAT in the final round outweighs any expected gain. Monitoring only until the deadline.
