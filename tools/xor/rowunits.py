import sys,time
from pysat.solvers import Solver
def parse(p):
    cls=[]
    for l in open(p):
        if not l.strip() or l[0] in 'cp%': continue
        cur=[int(x) for x in l.split() if x!='0']
        if cur: cls.append(cur)
    return cls
n=sys.argv[1]
cls=parse('/tmp/inst/'+n+'.cnf')
longc=[sorted(c) for c in cls if len(c)>=5]
R=len(longc);C=len(longc[0])
units=[[-longc[i][c]] for i in range(R) for c in range(C) if c<i or c>C-R+i]
s=Solver(name='cadical153',bootstrap_with=cls+units); t=time.time(); s.conf_budget(3000000)
print(n,'units',len(units),s.solve_limited(),round(time.time()-t,1),s.accum_stats().get('conflicts'))
