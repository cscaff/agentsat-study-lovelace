"""Solve the public instances with a software solver (CaDiCaL via pysat) to get
reference SAT/UNSAT answers for testing. Writes tools/reference.csv."""
import sys, glob, os, time
from pysat.formula import CNF
from pysat.solvers import Solver
out = []
for f in sorted(glob.glob(os.environ.get('GLOB','/tmp/inst/*.cnf'))):
    cnf = CNF(from_file=f)
    t = time.time()
    with Solver(name='cadical195', bootstrap_with=cnf.clauses) as s:
        s.conf_budget(int(os.environ.get('BUDGET','300000'))); r = s.solve_limited()
        st = s.accum_stats()
    res = {True: 'SAT', False: 'UNSAT', None: 'UNKNOWN'}[r]
    nl = sum(len(c) for c in cnf.clauses)
    out.append(f"{os.path.basename(f)[:-4]},{cnf.nv},{len(cnf.clauses)},{nl},{res},{st.get('conflicts',0)},{time.time()-t:.2f}")
    print(out[-1], flush=True)
open(os.path.join(os.path.dirname(__file__), os.environ.get('OUT','reference.csv')), 'w').write('name,vars,clauses,lits,result,conflicts,seconds\n' + '\n'.join(out) + '\n')
