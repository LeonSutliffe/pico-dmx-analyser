import sys; sys.path.insert(0,'.')
from layout import *
holes = {}   # (c,r) -> list of (who, net)
def use(c,r,who,net):
    assert 0<=c<COLS and 0<=r<ROWS, (who,c,r)
    assert (c,r) not in cuts, f'{who} lead in a cut hole {c,r}'
    holes.setdefault((c,r),[]).append((who,net))
for p in parts:
    for c,r,n,l in p['pins']: use(c,r,f"{p['ref']}.{l or ''}",n)
for a,b,n in links:
    assert a[0]==b[0] or a[1]==b[1]
    use(*a,'link',n); use(*b,'link',n)
for c,r,n,l in pads: use(c,r,'pad '+l,n)
bad=[(k,v) for k,v in holes.items() if len(v)>1]
for k,v in bad: print('DOUBLE USE',k,v)
# physical clash: anything lying over a hole used by something else (links and vertical/horizontal parts)
spans=[]
for p in parts:
    if p['kind'] in ('res','cap','ecap','ptc','tvs'):
        (c1,r1,_,_),(c2,r2,_,_)=p['pins']; spans.append((p['ref'],(c1,r1),(c2,r2)))
for a,b,n in links: spans.append(('link '+n,a,b))
for who,a,b in spans:
    if a[0]==b[0]:
        mids=[(a[0],r) for r in range(min(a[1],b[1])+1,max(a[1],b[1]))]
    else:
        mids=[(c,a[1]) for c in range(min(a[0],b[0])+1,max(a[0],b[0]))]
    for m in mids:
        if m in holes: print('OVER-LEAD',who,'passes over used hole',m,holes[m])
# overlap of spans in the same column
for i,(w1,a1,b1) in enumerate(spans):
    for w2,a2,b2 in spans[i+1:]:
        if a1[0]==b1[0]==a2[0]==b2[0]:
            lo1,hi1=sorted((a1[1],b1[1])); lo2,hi2=sorted((a2[1],b2[1]))
            if not (hi1<lo2 or hi2<lo1): print('COLUMN OVERLAP',w1,w2,a1[0])
# connectivity
par={}
def f(x):
    par.setdefault(x,x)
    while par[x]!=x: par[x]=par[par[x]]; x=par[x]
    return x
def u(a,b): par[f(a)]=f(b)
for r in range(ROWS):
    for c in range(COLS-1):
        if (c,r) not in cuts and (c+1,r) not in cuts: u((c,r),(c+1,r))
for a,b,n in links: u(a,b)
groups={}
for k,v in holes.items():
    for who,n in v: groups.setdefault(f(k),set()).add(n)
err=0
for g,ns in groups.items():
    if len(ns)>1: print('SHORT between',sorted(ns)); err+=1
netg={}
for k,v in holes.items():
    for who,n in v: netg.setdefault(n,set()).add(f(k))
for n,gs in sorted(netg.items()):
    if len(gs)>1 and not n.startswith('nc'): print('OPEN net',n,'in',len(gs),'pieces'); err+=1
print('cuts',len(cuts),'links',len(links),'parts',len(parts),'errors',err+len(bad))
bodies={'M1':(2.4,9.6,0.35,9.6),'U1':(24.3,31.6,-0.7,4.7),'M2':(2.6,7.3,10.9,22.1),'U4':(14.25,16.75,12.6,16.4),'U3':(24.25,26.75,12.6,16.4)}
for ref,(x0,x1,y0,y1) in bodies.items():
    for (c,r),v in holes.items():
        if x0<c<x1 and y0<r<y1 and not any(w.startswith(ref+'.') for w,_ in v): print('UNDER',ref,(c,r),v)
    for who,a,b in spans:
        pts=[(a[0]+(b[0]-a[0])*t/20,a[1]+(b[1]-a[1])*t/20) for t in range(21)]
        if any(x0<x<x1 and y0<y<y1 for x,y in pts): print('SPAN UNDER',ref,who,a,b)
