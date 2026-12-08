"""Random exactly-one systems: perfect matchings on random graphs (odd/even
vertex counts), pigeonhole variants, EO mixed with XOR groups, near misses."""
import random
from fuzz_xor_gen import xor_clauses


def gen(rng):
    """Returns (n, clauses, near_idx) where near_idx is the index (in the returned
    clause list) of an all-positive clause whose AMO binaries are incomplete, or None."""
    cls = []
    kind = rng.random()
    if kind < 0.5:                                    # perfect matching
        nvx = rng.randint(2, 9)
        edges = [(u, v) for u in range(nvx) for v in range(u + 1, nvx) if rng.random() < 0.7]
        n = len(edges)
        if n == 0:
            return 1, [[1]], None
        for u in range(nvx):
            inc = [i + 1 for i, e in enumerate(edges) if u in e]
            if not inc:
                continue
            cls.append(list(inc))
            cls += [[-a, -b] for x, a in enumerate(inc) for b in inc[x + 1:]]
    else:                                             # pigeonhole-like: EO per pigeon, AMO per hole
        P, H = rng.randint(2, 6), rng.randint(2, 6)
        n = P * H
        var = lambda p, h: p * H + h + 1
        for p in range(P):
            row = [var(p, h) for h in range(H)]
            cls.append(row)
            cls += [[-a, -b] for x, a in enumerate(row) for b in row[x + 1:]]
        for h in range(H):
            col = [var(p, h) for p in range(P)]
            cls += [[-a, -b] for x, a in enumerate(col) for b in col[x + 1:]]
    if rng.random() < 0.3 and n >= 3:                 # mix in XOR groups
        for _ in range(rng.randint(1, 4)):
            k = rng.randint(2, min(4, n))
            cls += xor_clauses(rng.sample(range(1, n + 1), k), rng.randint(0, 1), rng)
    near = None
    if rng.random() < 0.3:                            # near miss: drop one AMO binary of an EO clause
        rows = [i for i, c in enumerate(cls) if all(x > 0 for x in c) and len(c) >= 2]
        if rows:
            r = rng.choice(rows)
            vs = cls[r]
            a, b = rng.sample(vs, 2)
            cls = [c for c in cls if sorted(c) != sorted([-a, -b])]
            near = sorted(vs)
    if rng.random() < 0.2:
        cls.append(list(rng.choice(cls)))
    for c in cls:
        rng.shuffle(c)
    rng.shuffle(cls)
    return n, cls, near
