"""Random graph-colouring CNFs for the symmetry-breaking pre-pass fuzzer."""
import random


def gen(rng):
    """Returns (n, clauses, kind); kind 'full' = exact colouring grid (pass should
    claim when literal order is consistent), 'near' = a near miss (no claim allowed)."""
    R = rng.randint(2, 9)
    C = rng.randint(3, 8)
    p = rng.uniform(0.2, 0.95)
    edges = [(u, v) for u in range(R) for v in range(u + 1, R) if rng.random() < p]
    perm = list(range(1, R * C + 1))
    rng.shuffle(perm)
    var = lambda r, c: perm[r * C + c]
    rows = [[var(r, c) for c in range(C)] for r in range(R)]
    bins = [[-var(u, c), -var(v, c)] for (u, v) in edges for c in range(C)]
    kind = 'full'
    r = rng.random()
    if r < 0.15 and bins:
        bins.pop(rng.randrange(len(bins)))               # one edge missing in one column
        kind = 'near'
    elif r < 0.25:
        x, y = rng.sample(range(1, R * C + 1), 2)
        bins.append([x, -y])                              # mixed clause
        kind = 'near'
    elif r < 0.30:
        x = rng.randrange(R)
        a, b = rng.sample(range(C), 2)
        bins.append([-var(x, a), -var(x, b)])             # same-row binary
        kind = 'near'
    elif r < 0.35:
        u = rng.randrange(R)
        rows.append([var(u, c) for c in range(C)])        # duplicate row -> not disjoint
        kind = 'near'
    if rng.random() < 0.2 and bins:
        bins.append(list(rng.choice(bins)))               # duplicate binary
    for b in bins:
        rng.shuffle(b)
    if rng.random() < 0.2:                                # permuted literal order in one row
        rng.shuffle(rows[rng.randrange(len(rows))])
    cls = rows + bins
    rng.shuffle(cls)
    return R * C, cls, kind
