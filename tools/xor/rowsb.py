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
extra=[]
for i in range(R-1):
    for c in range(C):
        for c2 in range(c+1):
            extra.append([-longc[i][c],-longc[i+1][c2]])
for mode,cl in (('sb',cls+extra),):
    s=Solver(name='cadical153',bootstrap_with=cl); t=time.time(); s.conf_budget(2000000)
    print(n,mode,s.solve_limited(),round(time.time()-t,1),s.accum_stats().get('conflicts'))
