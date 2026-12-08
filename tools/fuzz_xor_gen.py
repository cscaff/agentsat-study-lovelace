"""Random XOR-system CNF generator (shared by tools/fuzz_xor.py and tests/test_xor.py)."""
import random


def xor_clauses(vs, rhs, rng):
    k = len(vs)
    out = []
    for m in range(1 << k):
        neg = bin(m).count('1') & 1
        if neg != 1 - rhs:      # clause with neg-parity p forbids #true == p; allowed parity = rhs
            continue
        c = [(-v if m >> i & 1 else v) for i, v in enumerate(vs)]
        rng.shuffle(c)
        out.append(c)
    return out


def gen(rng):
    n = rng.randint(4, 40)
    consistent = rng.random() < 0.5
    sol = [None] + [rng.randint(0, 1) for _ in range(n)]
    cls = []
    for _ in range(rng.randint(1, 2 * n)):
        k = rng.randint(2, 5)
        if k > n:
            continue
        vs = rng.sample(range(1, n + 1), k)
        rhs = sum(sol[v] for v in vs) & 1
        if not consistent and rng.random() < 0.2:
            rhs ^= 1
        g = xor_clauses(vs, rhs, rng)
        if rng.random() < 0.1 and len(g) > 1:
            g.pop(rng.randrange(len(g)))          # almost-XOR group
        if rng.random() < 0.1:
            g.append(list(rng.choice(g)))         # duplicate clause
        cls += g
    for _ in range(rng.randint(0, n)):            # extra random clauses
        k = rng.randint(1, 4)
        cls.append([rng.randint(1, n) * rng.choice([1, -1]) for _ in range(k)])
    rng.shuffle(cls)
    return n, cls


