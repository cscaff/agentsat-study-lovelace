/* minimal probSAT (poly break, cb=2.06 eps=0.9) for testing; usage: probsat f.cnf maxflips seed */
#include <stdio.h>
#include <stdlib.h>
#include <math.h>
int n, m, *cl, *cs, *cn, *val, *tc, *occ, *ocs, *ocn, *unsat, *wh, nu;
unsigned long long rs;
static unsigned rnd(void){ rs ^= rs << 13; rs ^= rs >> 7; rs ^= rs << 17; return (unsigned)(rs >> 11); }
int main(int argc, char **argv){
  FILE *f = fopen(argv[1], "r"); long long maxf = atoll(argv[2]); rs = 88172645463325252ULL + atoi(argv[3]);
  char buf[1<<16]; int cap = 1<<20, L = 0, c = 0; cl = malloc(cap*4); cs = malloc(4*(1<<20)); cn = malloc(4*(1<<20));
  int start = 0;
  while (fgets(buf, sizeof buf, f)) { if (buf[0]=='c') continue; if (buf[0]=='p') { sscanf(buf,"p cnf %d %d",&n,&m); continue; }
    char *p = buf, *e; for(;;){ long x = strtol(p,&e,10); if (e==p) break; p=e; if (x==0){ cs[c]=start; cn[c]=L-start; c++; start=L; } else cl[L++]=(int)x; } }
  m = c; val = calloc(n+1,4); tc = calloc(m,4); ocn = calloc(2*n+2,4); ocs = calloc(2*n+3,4);
  for (int i=0;i<L;i++){ int x=cl[i]; ocn[x>0?2*x:-2*x+1]++; }
  for (int i=1;i<2*n+3;i++) ocs[i]=ocs[i-1]+ocn[i-1];
  occ = malloc(4*L); int *fill = calloc(2*n+2,4);
  for (int j=0;j<m;j++) for (int i=cs[j];i<cs[j]+cn[j];i++){ int x=cl[i], li=x>0?2*x:-2*x+1; occ[ocs[li]+fill[li]++]=j; }
  for (int v=1;v<=n;v++) val[v]=rnd()&1;
  unsat = malloc(4*m); wh = malloc(4*m); nu=0;
  for (int j=0;j<m;j++){ for (int i=cs[j];i<cs[j]+cn[j];i++){ int x=cl[i]; if ((x>0)==val[abs(x)]) tc[j]++; } if(!tc[j]){ wh[j]=nu; unsat[nu++]=j; } }
  double pb[64]; for (int b=0;b<64;b++) pb[b]=pow(0.9+b,-2.06);
  long long fl;
  for (fl=0; fl<maxf && nu; fl++){
    int j = unsat[rnd()%nu]; double sum=0, pr[64]; int k=cn[j];
    for (int i=0;i<k;i++){ int x=cl[cs[j]+i], v=abs(x), li = val[v]? 2*v : 2*v+1, b=0; /* true literal of v */
      for (int o=ocs[li]; o<ocs[li]+ocn[li]; o++) if (tc[occ[o]]==1) b++; pr[i]=pb[b<63?b:63]; sum+=pr[i]; }
    double r = (rnd()/(double)(1u<<21))*sum; int s=0; for (s=0;s<k-1;s++){ r-=pr[s]; if (r<=0) break; }
    int v = abs(cl[cs[j]+s]); int lt = val[v]?2*v:2*v+1, lf = lt^1; val[v]^=1;
    for (int o=ocs[lt]; o<ocs[lt]+ocn[lt]; o++){ int q=occ[o]; if(--tc[q]==0){ wh[q]=nu; unsat[nu++]=q; } }
    for (int o=ocs[lf]; o<ocs[lf]+ocn[lf]; o++){ int q=occ[o]; if(tc[q]++==0){ int t=unsat[--nu]; unsat[wh[q]]=t; wh[t]=wh[q]; } }
  }
  printf("%s %s flips=%lld\n", argv[1]+10, nu? "UNKNOWN":"SAT", fl); return 0;
}
