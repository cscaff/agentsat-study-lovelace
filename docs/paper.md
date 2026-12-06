# A model-locked agent workflow for an FPGA CDCL solver

Team Lovelace. Entry built by Claude Code agents (claude-opus-5-5); no human wrote design code.

## Abstract

We describe how a small team of LLM agents (one lead, one hardware engineer) designed, verified
and tuned a complete CDCL SAT solver for the Lattice ECP5-85F in about four days and under $250 of
model tokens. The central method is *model locking*: every hardware change was first made in a
bit-exact software model (Python golden model, then a C port) whose conflict counts are identical
to the RTL simulation. That lock let the agents run hundreds of full-length experiments in
software, accept or reject a change by a fixed rule decided in advance, and send a design to the
board only once it had passed. The most useful lesson came from the board itself: on the 200 s
public set, single runs differ by about ±2 solved instances from search-path noise alone. The
sound decisions were the ones made on multi-seed, 1000 s software runs.

## 1. The solver

A single sequential finite-state machine in Amaranth (`solver.py`, about 1400 lines), with no DSP.

- **Clause store.** An arena of 36-bit BRAM words (24K words, 48 BRAM). A clause is laid out as
  `{lit1,lit0}`, `{next1,next0}`, then its remaining literals. Two-watched-literal lists are threaded
  through the per-clause next pointers, so there is no separate watch memory.
  - Learned clauses carry a header `{used, lbd}`.
  - Deletion is LBD/used based, with compaction and full watch relinking.
  - An emergency reduce runs when the arena is short of space; its last resort drops all learned
    clauses, which keeps progress when the arena is nearly full.
- **Search.**
  - 1UIP analysis with local minimization.
  - VMTF decisions. Bumps are applied in stamp order by a small hardware merge sort.
  - Phase saving.
  - Restarts alternate between a focused mode (glucose-style EMA) and a stable mode (Luby, unit 512).
    The first switch is at 5000 conflicts and each phase doubles.
- **Walk rephasing.** Every 4th periodic reduce runs a probSAT local search over the original clauses.
  - The occurrence lists and the unsat list are built in the free part of the arena; the walk is
    skipped if they do not fit.
  - It uses xorshift32, a 64-entry LUTRAM break-weight table, and a shift-add multiply for weighted
    choice.
  - The budget is 512 occurrence visits per conflict since the last walk.
  - The best assignment found becomes the saved phases, then a keep-all reduce relinks the watches.
- **Determinism.** Every RNG is reseeded at START and on abort, and abort clears all state, so
  cycle counts are identical on re-solve. This is checked by tests.
- **Timing.** Every arena read address comes from a register (a PCA/PCB/PCC pipeline in BCP). This
  change alone moved Fmax from about 65 to about 80–85 MHz. Clock: 75 MHz. Resources (SoC baseline
  subtracted): about 9.6k LUT, 2.6k FF, 68 BRAM, 0 DSP; chip_share is about 0.118.

## 2. The method

### 2.1 Roles and cost control
- **Lead agent.** Owns reference data, the experiment queue, submissions, the logs, and all
  accept/reject decisions.
- **Hardware agent.** Owns the RTL, the models and the tests.
- **Rounds.** Work ran in capped rounds, each with a dollar cap of $10–40, a goal and an acceptance
  rule written down before any result existed. Between rounds the hardware agent was idle. The lead
  polled about once an hour, and long simulations ran in the background without the agent polling
  them.
- **Spend.** About $205 for the whole study up to the final design freeze. The early unconstrained
  phase ran at about $5/h; after capping, the average was about $3/h.

### 2.2 Model locking
1. `tools/model.py` is a cycle-faithful Python model of the FSM's algorithm. The tests compare RTL
   simulation, model and pysat on the same instances: same SAT/UNSAT result, same conflict count, and
   for the abort test, the same cycle count.
2. `tools/cmodel.c` is a C port of the model, about 100x faster. Its conflict counts are identical to
   the Python model, and its cycle estimates are calibrated against RTL simulation to within about 5%.
   Environment toggles expose every heuristic (walk shift and period, mode length, seeds, rephase
   variants, arena depth, profiling).
3. A heuristic idea is implemented first as a C-model toggle and evaluated on all 70 public
   instances at the real clock. Only ideas that pass are ported to RTL. The port is then checked by
   comparing conflict counts against the model, by fuzzing (random CNFs, small arenas, forced
   frequent reduces and walks), and by an SoC place-and-route Fmax check with margin.

The lock turns an LLM's main weakness, plausible but unverified changes, into a checkable property.
Any divergence between RTL and model is a bug and is found mechanically.

### 2.3 Acceptance rules
- A search change must win on *several seeds* at the final round's *T = 1000 s*: average solved must
  not drop, and PAR-2 must improve by at least 1.5%.
- A pure speed change must keep the search trajectory identical (same conflicts, decisions and
  learned clauses), so only cycles change.
- Fmax at the 75 MHz target must be at least about 78 MHz. The official flow allows timing
  failures, so an over-clocked build would run and could return wrong answers.

## 3. What the hardware and the board taught us

1. **Search, not speed, was the limit.** At about 1.3–7.9k cycles per conflict, the hard public
   instances needed 12–100x more conflicts than CaDiCaL. A 1.3x BCP speedup was worth almost nothing.
   The probSAT walk gave a large jump instead: in the C model at 1000 s, 13 to 16 solved on the 48
   instances that fit. On the board, submissions 5–7 went from 13 to 16 solved.
2. **Fmax is a routing problem.** Adding the walk dropped Fmax from about 85 to about 65 MHz because
   of BRAM-data-to-BRAM-address paths. Registering every arena address restored about 85 MHz for
   about 3% more cycles. Fmax differs by up to about 15% between place-and-route runs, which is why
   we keep the margin rule.
3. **Board noise is large at 200 s.** Moving from a 16K-word to a 24K-word arena admits two easy
   instances. The C model predicted +1 solved at 200 s, but the board scored -1: it gained 100 and 196
   and lost 009, 059 and e234, all of which finish near the limit. At 1000 s over 3 seeds the same
   change is a robust +3.6 solved (19.3 vs 15.7) and -5.8% PAR-2, so we kept it for the final. A
   single board run is a sample, not a measurement.
4. **The tuning optimum is flat.** Round 11 tried three ideas at 1000 s: an earlier mode switch,
   rarer and longer walks, and best-trail rephasing. None passed. Round 12 profiled cycles per
   conflict and found BCP at 25–60% and analysis at 30–45%; one instance spent 48% of its time in
   reduce. The search-identical relink speedup we built (-22% cycles on that family) did not change
   any 1000 s outcome and cost Fmax margin, so it was not merged.

## 4. Ablations (C model unless noted)

| Change (all else fixed) | Solved | Setting |
|---|---|---|
| no walk → walk at every reduce | 13 → 16 | 1000 s, 48 fitting instances |
| walk shift 8, every reduce → shift 9, every 4th | 13 → 14.7 (3 seeds) | 200 s |
| 16K → 24K arena | 15.7 → 19.3 (3 seeds) | 1000 s, 70 instances |
| 24K → 32K arena | 19 → 17 (seed 0) | 1000 s |
| v1 → v2 (minimization, EMA, sorted bumps) | 10 → 12 | board, 200 s |
| + focused/stable mode switching | 12 → 13 | board, 200 s |

Negative results: VSIDS heap; keeping the better LBD half on reduce; glucose recursive minimization
with restart blocking; CaDiCaL-like rephase cycles; target phases; dense 3-literals-per-word layout.

We did not ablate the *agent method* itself, for example a run without model locking, so we make no
quantitative claim about it. On the board, all 8 public-set entries returned no wrong answer.

## 5. Generality

Model locking, pre-registered acceptance rules and capped rounds do not depend on SAT or on this
chip. They apply to any accelerator whose behaviour can be stated as a deterministic algorithm.
The two hardware lessons generalise to any BRAM-centred ECP5 design: registered addresses for Fmax,
and an Fmax margin rule when the toolchain allows timing failures.

## 6. Reproducibility

- **Repository contents.** The repository is public. It holds the full RTL, both models, tests,
  fuzzers, reference-solver scripts and results (`tools/reference_all.csv`), and working notes
  (`NOTES.md`) recording every round's commands, numbers and decisions. `LOG.md` records every
  submission with its commit and board result.
- **Seeds.** The walk RNG seed is fixed (0x12345678). The C-model seed variants are selected by the
  `SEED` environment variable.
- **Costs.**
  - Model tokens: about $205 up to the design freeze (API-price accounting from the study budget).
  - Builds: local `mrg synth` / `mrg pnr` runs, about 6 minutes each.
  - Boards: 8 public-set entries of about 1–2 board-hours each on the competition runner.
