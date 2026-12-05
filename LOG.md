# Submission log
(time, tag, commit, what changed, result)
- 2026-12-04T18:36:55Z submission-1 commit 9b83874: first CDCL (2WL arena 16K, VMTF, Luby, LBD reduce), 87.5 MHz, ~4.9k LUT/1.5k FF/53 BRAM. Model est. 10 solved. Result: 10 solved (9 SAT,1 UNSAT), PAR-2 345.4, chip_share 0.0847, score 374.7, rank 1 of 2, reproducible
- 2026-12-04T22:40:37Z submission-2 commit 2016bdd: v2 (clause minimization, EMA restarts, sorted VMTF bumps, faster BCP), 70 MHz, ~6.4k LUT/1.8k FF/54 BRAM. Model est. 12 solved. Result: 12 solved, PAR-2 338.8, chip 0.0904, score 369.4, rank 1 of 3 (achieved clock 69.6 MHz)
- 2026-12-05T01:44:33Z submission-3 commit 292e96e: v3 (focused/stable mode switching, timing hardening), 75 MHz, ~6.7k LUT/2.0k FF/54 BRAM. Model est. 13 solved. Result: 13 solved, PAR-2 332.7, chip 0.0911, score 363.0, rank 1 of 3
- 2026-12-05T04:45:33Z submission-4 commit 29d7c09: v3 + BRAM 54->52 (seen bit merged, 9-bit LBD stamps), 75 MHz (local Fmax 89). Model est. 13 solved. Result: 12 solved — lost MRB0-009 (v3 solved it at 113 s; 9-bit LBD stamps changed the search path, i.e. noise)
- 2026-12-05T10:04:10Z submission-5 commit e3d0233: v5 = walk (probSAT) rephasing at reduces, 65 MHz, ~9.2k LUT/2.7k FF/53 BRAM. Model est. 13 solved @200s (15 @1000s). Result: 13 solved (034,035 new; lost 009), PAR-2 329.8, chip 0.0999, score 362.7, rank 2 (Turing 14 solved, 359.5)
- 2026-12-05T13:04:42Z submission-6 commit 0c0ac68: v6 = v5 walk + registered-address BCP pipeline, weight table in LUTRAM; 75 MHz (local Fmax 85), ~9.2k LUT/2.6k FF/52 BRAM. Model est. 13 @200s. Result: pending
