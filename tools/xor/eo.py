import sys,collections,glob,os
def parse(p):
    cls=[]
    for l in open(p):
        if not l.strip() or l[0] in 'cp%': continue
        cur=[int(x) for x in l.split() if x!='0']
        if cur: cls.append(cur)
    return cls
def ge(rows):
    piv={};inc=False
    for m,r in rows:
        while m:
            hb=m.bit_length()-1
            if hb in piv: pm,pr=piv[hb]; m^=pm; r^=pr
            else: piv[hb]=(m,r); break
        if m==0 and r==1: inc=True
    return inc,len(piv)
for p in sorted(glob.glob('/tmp/inst/*.cnf')):
    cls=parse(p)
    nb=set()
    for c in cls:
        if len(c)==2 and c[0]<0 and c[1]<0: nb.add(frozenset((-c[0],-c[1])))
    rows=[]
    for c in cls:
        if len(c)>=2 and all(x>0 for x in c) and len(set(c))==len(c):
            if all(frozenset((a,b)) in nb for i,a in enumerate(c) for b in c[i+1:]):
                m=0
                for v in c: m^=1<<v
                rows.append((m,1))
    # also classic xors k=2..5
    g=collections.defaultdict(set)
    for c in cls:
        if 2<=len(c)<=5: g[tuple(sorted(abs(x) for x in c))].add(tuple(sorted(c,key=abs)))
    xr=[]
    for k,s in g.items():
        if len(set(k))!=len(k): continue
        par=collections.Counter(sum(1 for x in c if x<0)%2 for c in s)
        for pb,cnt in par.items():
            if cnt==2**(len(k)-1):
                m=0
                for v in k: m|=1<<v
                xr.append((m,1-pb))
    if rows:
        inc,rk=ge(rows+xr)
        print(os.path.basename(p),'EO',len(rows),'xor',len(xr),'INCONSISTENT' if inc else 'consistent')
