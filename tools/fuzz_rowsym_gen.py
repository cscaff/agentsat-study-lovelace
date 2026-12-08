"""Random 'interchangeable items in distinct columns' CNFs for the row mode of the
symmetry pre-pass: R rows (items), C columns, column AMO for every row pair,
symmetric forbidden column pairs between different items and within one item."""
import random


def gen(rng):
    """Returns (n, clauses, kind) with kind 'full' or 'near' (near miss: no claim allowed)."""
    R = rng.randint(2, 6)
    C = rng.randint(2, 7)
    perm = list(range(1, R * C + 1))
    rng.shuffle(perm)
    var = lambda r, c: perm[r * C + c]
    rows = [[var(r, c) for c in range(C)] for r in range(R)]
    pairs = [(a, b) for a in range(C) for b in range(C) if a != b and rng.random() < 0.15]
    same = [(a, b) for a in range(C) for b in range(a + 1, C) if rng.random() < 0.1]
    bins = set()
    for i in range(R):
        for j in range(R):
            if i < j:
                for c in range(C):
                    bins.add(frozenset((var(i, c), var(j, c))))
            if i != j:
                for a, b in pairs:
                    bins.add(frozenset((var(i, a), var(j, b))))
        for a, b in same:
            bins.add(frozenset((var(i, a), var(i, b))))
    bins = [sorted(b) for b in bins]
    kind = 'full'
    r = rng.random()
    if r < 0.12 and len(bins) > 1:
        bins.pop(rng.randrange(len(bins)))              # one binary missing
        kind = 'near'
    elif r < 0.2:
        a, b = rng.sample(range(1, R * C + 1), 2)
        if [min(a, b), max(a, b)] not in bins:
            bins.append([a, b])                         # asymmetric extra binary
            kind = 'near'
    elif r < 0.25:
        bins.append(rng.sample(range(1, R * C + 1), 3))  # ternary (negated below)
        kind = 'near'
    cls = rows + [[-x for x in b] for b in bins]
    if rng.random() < 0.2:
        cls.append(list(rng.choice(cls)))
    for c in cls[R:]:
        rng.shuffle(c)
    rng.shuffle(cls)
    return R * C, cls, kind
