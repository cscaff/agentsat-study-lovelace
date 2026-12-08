import sys
def parse(p):
    cls=[]
    for l in open(p):
        if not l.strip() or l[0] in 'cp%': continue
        cur=[int(x) for x in l.split() if x!='0']
        if cur: cls.append(cur)
    return cls
import glob,os
for p in sorted(glob.glob('/tmp/inst/*.cnf')):
    n=os.path.basename(p)[:-4]
    cls=parse(p)
    rows=[c for c in cls if all(x>0 for x in c)]
    if not rows: continue
    C=len(rows[0]); R=len(rows)
    if C<2 or any(len(c)!=C or len(set(c))!=C for c in rows): continue
    pos={}
    ok=True
    for i,c in enumerate(rows):
        for j,x in enumerate(c):
            if x in pos: ok=False
            pos[x]=(i,j)
    nv=max(abs(x) for c in cls for x in c)
    if not ok or len(pos)!=nv: continue
    others=[c for c in cls if not all(x>0 for x in c)]
    if any(len(c)!=2 or c[0]>0 or c[1]>0 for c in others): print(n,'non-binary others'); continue
    B=set(frozenset((pos[-c[0]],pos[-c[1]])) for c in others)
    var={v:k for k,v in pos.items()}
    def img(b,s): return frozenset((s(r),c) for r,c in b)
    sw=lambda r: 1 if r==0 else (0 if r==1 else r)
    cy=lambda r: (r+1)%R
    rs=all(img(b,sw) in B for b in B) and all(img(b,cy) in B for b in B)
    camo=all(frozenset(((0,c),(1,c))) in B for c in range(C)) if R>1 else False
    print(n,'R',R,'C',C,'rowsym',rs,'colAMO',camo,'-> claim' if rs and camo else '')
