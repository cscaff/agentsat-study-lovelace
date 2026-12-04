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

## Hardware solver (hw teammate) — status 2026-12-04
Files: solver.py (whole design, params at top: VB var bits, AW arena word bits, LUBY_UNIT,
REDUCE_FIRST/INC, KEEP_LBD), tools/model.py (golden model, exact same algorithm => same
conflict counts as HW), tools/cmodel.c (C port of model.py, ~100x faster, same counts;
no gcc on host: build with docker:
`docker run --rm -v $PWD/tools:/src -v /tmp:/out ghcr.io/manhattanreasoning/mrg-sandbox@sha256:63d9... gcc -O2 -static -o /out/cmodel /src/cmodel.c`),
tools/cbatch.sh (all instances, cycle cap MAXCYC default 18e9 = 200 s @ 90 MHz).
Tests: `pytest tests/` (fast, small build params: HW vs pysat vs golden-model conflict counts,
abort mid-solve + cycle-exact re-solve); `python tests/fuzz_hw.py SEED N key=val` bigger fuzz.
Sim note: tests/simutil.solver_cls(vb=..,aw=..) builds small variants.

Design: one sequential FSM (state register `st`, names in STATES). Memories all 1R1W:
arena 2^AW x 36 (two 18-bit lanes; clause = {next1,next0} word + literals 2/word, END bit 16 on
last lit; learned clauses have a header word {used, lbd} before), heads (2V x ptr), vinfo
{lvl,phase,val,asg}, reason, seen, levstamp (LBD), trail, VMTF prev/next/stamp, analyzed.
Watch ptr = word<<1|slot. BCP visit ~3 cycles if other watch true, +2/lit scanned, +4 to move.
Reduce: at restart when conflicts >= next_reduce (2000, +300 each), or when arena free <
n/2+8 words (emergency levels: 0 keep used|lbd<=K, 1 keep lbd<=K, 2 drop all learned).
Reduce = backtrack 0, clear heads, relink originals, compact+relink kept learned, qhead=0.
Abort -> CLEAR state (2V cycles clearing heads/vinfo/seen/levstamp); idle is high
during CLEAR, but load_ready is low so the bus stalls (~4k cycles) until clearing ends.

v1 build (VB=11 => 2047 vars, AW=14 => 16K words): our part ~5.1k LUT, 1.5k FF, 53 BRAM
(local pnr, SoC baseline subtracted), Fmax 106 MHz at 87.5 MHz target; clock_hz 87.5 MHz (90 MHz has no PLL config with the 50 MHz SoC clock!).
C-model estimate (200 s @ 87.5-90 MHz): solves 047 049 052 058 061 062 066 083 102 MRB1-7c20 (10). With AW=15 (+32 BRAM) also 100, 196 (both trivial); many others rejected for arena size at AW=14.
