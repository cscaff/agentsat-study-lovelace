import sys,collections
sys.path.insert(0,'/tmp/xa')
def parse(p):
    cls=[];nv=0
    for l in open(p):
        if not l.strip() or l[0] in 'c%': continue
        if l[0]=='p': nv=int(l.split()[2]); continue
        cur=[int(x) for x in l.split() if x!='0']
        if cur: cls.append(cur)
    return nv,cls
for name in sys.argv[1:]:
    nv,cls=parse('/tmp/inst/'+name+'.cnf')
    g=collections.defaultdict(set)
    for c in cls:
        g[tuple(sorted(abs(x) for x in c))].add(tuple(sorted(c,key=abs)))
    rows=[]
    for k,s in g.items():
        if len(set(k))!=len(k) or len(k)>5 or len(k)<3: continue
        par=collections.Counter(sum(1 for x in c if x<0)%2 for c in s)
        for pb,cnt in par.items():
            if cnt==2**(len(k)-1):
                # clause with neg-count parity pb forbids assignment = negation of clause; XOR value:
                # clause (x1 v x2 v x3) all pos forbids all-false => sum odd allowed... compute rhs
                # all clauses with neg parity pb present => forbidden assignments are those with #true == pb mod 2 ... 
                # forbidden assignment of clause: lit false; #true vars = #neg lits => forbidden parity = pb
                rhs = 1-pb  # allowed sum parity
                m=0
                for v in k: m|=1<<v
                rows.append(m|(rhs<<0) if False else (m,rhs))
    # gaussian elimination
    piv={}
    incons=False; n=0
    for m,r in rows:
        for b,(pm,pr) in piv.items():
            pass
        # reduce
        while m:
            hb=m.bit_length()-1
            if hb in piv:
                pm,pr=piv[hb]; m^=pm; r^=pr
            else:
                piv[hb]=(m,r); break
        if m==0 and r==1: incons=True
    units=sum(1 for c in cls if len(c)==1)
    print(name,'xors',len(rows),'rank',len(piv),'INCONSISTENT' if incons else 'consistent','nonxor clauses',len(cls)-sum(2**(bin(m).count('1')-1) for m,_ in rows))
