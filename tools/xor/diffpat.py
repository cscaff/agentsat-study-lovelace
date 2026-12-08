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
    k=collections.Counter()
    for c in cls:
        if len(c)==2:
            (r1,c1),(r2,c2)=pos[-c[0]],pos[-c[1]]
            if r1!=r2 and c1!=c2: k[(abs(r1-r2),abs(c1-c2))]+=1
    print(n,len(longc),len(longc[0]),sorted(k.items())[:12])
