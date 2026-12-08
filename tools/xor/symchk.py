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
    longc=[sorted(c) for c in cls if len(c)>=5]
    pos={}
    for i,c in enumerate(longc):
        for j,x in enumerate(c): pos[x]=(i,j)
    C=len(longc[0]); ok=all(len(c)==C for c in longc)
    # map each clause to (pattern over (row,col)) and check invariance under every column transposition (0 j)
    def key(c): return frozenset((x>0,)+pos[abs(x)] for x in c) if all(abs(x) in pos for x in c) else None
    S=set(key(c) for c in cls)
    if None in S: print(n,'vars outside grid'); continue
    def perm(k,p): return frozenset((s,r,p[c]) for s,r,c in k)
    inv=True
    for j in range(1,C):
        p=list(range(C)); p[0],p[j]=p[j],p[0]
        if any(perm(k,p) not in S for k in S): inv=False;break
    p=list(range(1,C))+[0]
    cyc=all(perm(k,p) in S for k in S)
    print(n,'uniform rows',ok,'invariant under transpositions (0 j)',inv,'cycle',cyc)
