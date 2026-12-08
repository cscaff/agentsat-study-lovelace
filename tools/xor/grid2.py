import sys,collections
def parse(p):
    cls=[]
    for l in open(p):
        if not l.strip() or l[0] in 'cp%': continue
        cur=[int(x) for x in l.split() if x!='0']
        if cur: cls.append(cur)
    return cls
for n in sys.argv[1:]:
    cls=parse('/tmp/inst/'+n+'.cnf')
    longc=[c for c in cls if len(c)>=5]
    row={}; col={}
    for i,c in enumerate(longc):
        for j,x in enumerate(sorted(c)): row[x]=i; col[x]=j
    k=collections.Counter()
    for c in cls:
        if len(c)!=2: continue
        a,b=-c[0],-c[1]
        if a not in row or b not in row: k['other']+=1; continue
        if row[a]==row[b]: k['samerow']+=1
        elif col[a]==col[b]: k['samecol']+=1
        else: k['diff']+=1
    R=len(longc); C=len(longc[0])
    print(n,'rows',R,'cols',C,dict(k),'samerow full',R*C*(C-1)//2,'samecol full',C*R*(R-1)//2)
