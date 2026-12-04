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
