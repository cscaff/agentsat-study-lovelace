import sys,collections,time
from pysat.solvers import Solver
def parse(p):
    cls=[]
    for l in open(p):
        if not l.strip() or l[0] in 'cp%': continue
        cur=[int(x) for x in l.split() if x!='0']
        if cur: cls.append(cur)
    return cls
n=sys.argv[1]; mode=sys.argv[2]
cls=parse('/tmp/inst/'+n+'.cnf')
longc=[sorted(c) for c in cls if len(c)>=5]
extra=[]
if mode=='sb':
    for i,c in enumerate(longc):
        for j,x in enumerate(c):
            if j>i: extra.append([-x])
s=Solver(name='cadical153',bootstrap_with=cls+extra)
t=time.time()
s.conf_budget(int(sys.argv[3])); r=s.solve_limited()
print(n,mode,r,round(time.time()-t,1),s.accum_stats().get('conflicts'))
