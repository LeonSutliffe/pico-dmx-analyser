import importlib, layout; importlib.reload(layout)
from layout import *
P=26; X0=70; Y0=70
ROWL='ABCDEFGHIJKLMNOPQRSTUVWX'
NC={'GND':'#1f2328','3V3':'#dc2626','5V':'#be185d','A':'#ea7a0a','B':'#7c3aed','SDA':'#2563eb','SCL':'#0891b2',
    'TERM':'#15803d','BIAS':'#65a30d','A_IN':'#ea7a0a','B_IN':'#7c3aed'}
def col(n): return NC.get(n,'#6b7280')
def X(c,mir=False): return X0+((COLS-1-c) if mir else c)*P
def Y(r): return Y0+r*P
W=X0*2+(COLS-1)*P+150; H=Y0+(ROWS-1)*P+330
def esc(s): return s.replace('&','&amp;').replace('<','&lt;')
def T(x,y,s,size=10,anchor='middle',fill='#1f2328',weight=400,rot=None,family='IBM Plex Sans,Arial,sans-serif'):
    tr=f' transform="rotate({rot} {x} {y})"' if rot else ''
    return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" text-anchor="{anchor}" fill="{fill}" font-weight="{weight}" font-family="{family}"{tr}>{esc(s)}</text>'
def board(o,mir):
    x0=X(0,mir) if not mir else X(COLS-1,mir); x0-=P*0.6; y0=Y(0)-P*0.6
    o.append(f'<rect x="{x0}" y="{y0}" width="{(COLS-1)*P+P*1.2}" height="{(ROWS-1)*P+P*1.2}" rx="6" fill="#efe3c6" stroke="#b9a77c"/>')
    for r in range(ROWS):
        segs=[];start=0
        for c in range(COLS+1):
            if c==COLS or (c,r) in cuts:
                if c-1>=start: segs.append((start,c-1))
                start=c+1
        for a,b in segs:
            xa,xb=sorted((X(a,mir),X(b,mir)))
            o.append(f'<rect x="{xa-P*0.45}" y="{Y(r)-P*0.36}" width="{xb-xa+P*0.9}" height="{P*0.72}" rx="3" fill="#d9a066" opacity="{0.95 if mir else 0.38}"/>')
    for r in range(ROWS):
        for c in range(COLS):
            if (c,r) in cuts: continue
            o.append(f'<circle cx="{X(c,mir)}" cy="{Y(r)}" r="2.6" fill="#5b4a2e"/>')
    for (c,r) in cuts:
        x,y=X(c,mir),Y(r); d=P*0.3
        o.append(f'<circle cx="{x}" cy="{y}" r="{P*0.36}" fill="#efe3c6" stroke="#c81e1e" stroke-width="1.6"/>')
        o.append(f'<path d="M{x-d} {y-d}L{x+d} {y+d}M{x-d} {y+d}L{x+d} {y-d}" stroke="#c81e1e" stroke-width="2"/>')
    for c in range(COLS):
        o.append(T(X(c,mir),Y(0)-P*0.95,str(c+1),9,fill='#5a6878'))
        o.append(T(X(c,mir),Y(ROWS-1)+P*1.25,str(c+1),9,fill='#5a6878'))
    for r in range(ROWS):
        xl=min(X(0,mir),X(COLS-1,mir)); xr=max(X(0,mir),X(COLS-1,mir))
        o.append(T(xl-P*1.0,Y(r)+3.5,ROWL[r],9,fill='#5a6878'))
        o.append(T(xr+P*1.0,Y(r)+3.5,ROWL[r],9,fill='#5a6878'))
def solder(o,c,r,mir=False,fill='#9aa3ad'):
    o.append(f'<circle cx="{X(c,mir)}" cy="{Y(r)}" r="4.2" fill="{fill}" stroke="#4b5563" stroke-width="0.8"/>')
def comp_side():
    o=[]; board(o,False)
    byref={p['ref']:p for p in parts}
    # module outlines first (under wires)
    m=byref['M1']; x0,x1=X(2)+P*0.4,X(9)+P*0.6; y0,y1=Y(0)+P*0.35,Y(9)+P*0.6
    o.append(f'<rect x="{x0}" y="{y0}" width="{x1-x0}" height="{y1-y0}" rx="7" fill="#1d4f91" fill-opacity="0.88" stroke="#0f2f5c"/>')
    o.append(f'<rect x="{(x0+x1)/2-P*1.1}" y="{y0-P*0.55}" width="{P*2.2}" height="{P*1.6}" rx="5" fill="#c9ced6" stroke="#6b7280"/>')
    o.append(T((x0+x1)/2,y0+P*0.4,'USB-C',8,fill='#374151'))
    o.append(T((x0+x1)/2,Y(4)+2,'M1',13,fill='#fff',weight=600)); o.append(T((x0+x1)/2,Y(5),'RP2350-Zero',9,fill='#dbe7f7'))
    o.append(T((x0+x1)/2,Y(5)+13,'(top view)',8,fill='#dbe7f7'))
    for c,r,n,l in m['pins']:
        o.append(f'<circle cx="{X(c)}" cy="{Y(r)}" r="5.5" fill="#d4a24c" stroke="#7a5a1c"/>')
        o.append(T(X(c)+(10 if c==3 else -10),Y(r)+3.5,l.replace('GP',''),8,anchor='start' if c==3 else 'end',fill='#fff'))
    for i,l in enumerate(['14','13','12','11','10','9','8']):
        o.append(f'<circle cx="{X(3+i)}" cy="{Y(9)}" r="4" fill="none" stroke="#d4a24c" stroke-dasharray="2 2"/>')
    o.append(T((x0+x1)/2,Y(9)-8,'bottom pads: no header',7,fill='#dbe7f7'))
    m=byref['M2']; x0,x1=X(3)-P*0.4,X(3)+P*4.3; y0,y1=Y(12)-P*1.1,Y(21)+P*1.1
    o.append(f'<rect x="{x0}" y="{y0}" width="{x1-x0}" height="{y1-y0}" rx="5" fill="#8e2a8f" fill-opacity="0.85" stroke="#5c165d"/>')
    for yy in (y0+P*0.55,y1-P*0.55): o.append(f'<circle cx="{X(3)+P*2.2}" cy="{yy}" r="7" fill="#efe3c6" stroke="#d4a24c" stroke-width="2"/>')
    o.append(T(X(3)+P*2.6,Y(16)+4,'M2',13,fill='#fff',weight=600)); o.append(T(X(3)+P*2.6,Y(17)+2,'ADS1015',9,fill='#f3d9f3'))
    for c,r,n,l in m['pins']:
        o.append(f'<circle cx="{X(c)}" cy="{Y(r)}" r="5.5" fill="#d4a24c" stroke="#7a5a1c"/>')
        o.append(T(X(c)+9,Y(r)+3.5,l,8,anchor='start',fill='#fff'))
    m=byref['U1']; x1=X(31)+P*0.5; x0=x1-P*7.1; y0,y1=Y(0)-P*0.7,Y(4)+P*0.7
    o.append(f'<rect x="{x0}" y="{y0}" width="{x1-x0}" height="{y1-y0}" rx="5" fill="#1d4f91" fill-opacity="0.88" stroke="#0f2f5c"/>')
    o.append(T(x0+P*3.3,Y(1)+4,'U1 MAX3485',11,fill='#fff',weight=600)); o.append(T(x0+P*3.3,Y(2)+4,'printed side up,',8,fill='#dbe7f7'))
    o.append(T(x0+P*3.3,Y(2)+15,'as in your photo',8,fill='#dbe7f7'))
    for c,r,n,l in m['pins']:
        o.append(f'<circle cx="{X(c)}" cy="{Y(r)}" r="5.5" fill="#d4a24c" stroke="#7a5a1c"/>')
        o.append(T(X(c)-9,Y(r)+3.5,l,8,anchor='end',fill='#fff'))
    ab={}
    for i,l in enumerate(['B','A','GND']):
        yy=Y(1.3+i); xx=x0+P*0.55; ab[l]=(xx,yy)
        o.append(f'<circle cx="{xx}" cy="{yy}" r="5" fill="none" stroke="#d4a24c" stroke-width="2"/>'); o.append(T(xx+9,yy+3.5,l,8,anchor='start',fill='#fff'))
    o.append(T(x0+P*3.3,Y(4)+4,'no header on B/A/GND',7.5,fill='#dbe7f7'))
    for ref in ('U4','U3'):
        m=byref[ref]; lc=m['pins'][0][0]; top=m['pins'][0][1]
        x0,x1=X(lc)+P*0.28,X(lc+3)-P*0.28; y0,y1=Y(top)-P*0.45,Y(top+3)+P*0.45
        o.append(f'<rect x="{x0}" y="{y0}" width="{x1-x0}" height="{y1-y0}" rx="2" fill="#2b2f36" stroke="#111"/>')
        o.append(f'<path d="M{(x0+x1)/2-6} {y0} a6 6 0 0 0 12 0" fill="#efe3c6"/>')
        o.append(f'<circle cx="{x0+6}" cy="{y0+9}" r="2.2" fill="#9aa3ad"/>')
        o.append(T((x0+x1)/2,(y0+y1)/2-2,ref,11,fill='#fff',weight=600)); o.append(T((x0+x1)/2,(y0+y1)/2+11,'AQW212',7.5,fill='#cbd5e1'))
        for c,r,n,l in m['pins']:
            o.append(f'<rect x="{X(c)-5}" y="{Y(r)-4}" width="10" height="8" rx="1.5" fill="#c0c6ce" stroke="#4b5563"/>')
            o.append(T(X(c)+(-9 if c==lc else 9),Y(r)+3,l,7.5,anchor='end' if c==lc else 'start',fill='#5a6878'))
    # links
    for a,b,n in links:
        o.append(f'<line x1="{X(a[0])}" y1="{Y(a[1])}" x2="{X(b[0])}" y2="{Y(b[1])}" stroke="{col(n)}" stroke-width="4.2" stroke-linecap="round"/>')
        solder(o,*a,fill=col(n)); solder(o,*b,fill=col(n))
    # two-lead parts
    for p in parts:
        k=p['kind']
        if k not in ('res','cap','ecap','ptc','tvs'): continue
        (c1,r1,n1,_),(c2,r2,n2,_)=p['pins']; xa,ya,xb,yb=X(c1),Y(r1),X(c2),Y(r2)
        o.append(f'<line x1="{xa}" y1="{ya}" x2="{xb}" y2="{yb}" stroke="#8b95a1" stroke-width="1.6"/>')
        solder(o,c1,r1); solder(o,c2,r2)
        mx,my=(xa+xb)/2,(ya+yb)/2; vert= c1==c2
        L=abs(yb-ya) if vert else abs(xb-xa)
        if k=='res':
            bl=min(L-10,40); bw=11
            w,h=(bw,bl) if vert else (bl,bw)
            o.append(f'<rect x="{mx-w/2}" y="{my-h/2}" width="{w}" height="{h}" rx="4" fill="#9cc3e6" stroke="#2f5f8a"/>')
        elif k=='tvs':
            bl=min(L-10,36); w,h=(12,bl) if vert else (bl,12)
            o.append(f'<rect x="{mx-w/2}" y="{my-h/2}" width="{w}" height="{h}" rx="3" fill="#202326" stroke="#000"/>')
        elif k=='ptc':
            o.append(f'<rect x="{mx-9}" y="{my-11}" width="18" height="22" rx="8" fill="#f2c230" stroke="#9a7400"/>')
        elif k=='cap':
            o.append(f'<ellipse cx="{mx}" cy="{my}" rx="7" ry="{min(9,L/2+3)}" fill="#e0a43a" stroke="#8a5a10"/>' if vert else '')
        elif k=='ecap':
            o.append(f'<circle cx="{mx}" cy="{my}" r="9" fill="#1e3a8a" stroke="#0b1d4f"/><path d="M{mx-9} {my}a9 9 0 0 0 18 0z" fill="#cbd5e1" opacity="0.5"/>')
            o.append(T(mx,my+3,'−',10,fill='#fff'))
        # ref label on or beside the body
        r_=p['ref']
        if k in ('res','tvs'):
            if vert: o.append(T(mx+3,my+3,r_,8,fill='#fff' if k=='tvs' else '#0b2a45',weight=600,rot=-90))
            else: o.append(T(mx,my+3,r_,8,fill='#0b2a45',weight=600))
        elif k=='ptc': o.append(T(mx,my+3,r_,8,weight=600))
        else: o.append(T(mx+11,my+3.5,r_,8.5,anchor='start',weight=600))
    # pads and off-board wires
    for c,r,n,l in pads:
        o.append(f'<rect x="{X(c)-5}" y="{Y(r)-5}" width="10" height="10" fill="{col(n)}" stroke="#111"/>')
    # XLR wiring below board
    yb=Y(ROWS-1)+P*2.6
    for j,(name,cx) in enumerate((('J1 XLR-5 male, DMX IN',X(7)),('J2 XLR-5 female, THRU',X(21)))):
        cy=yb+P*2.3; R_=P*1.9
        o.append(f'<circle cx="{cx}" cy="{cy}" r="{R_}" fill="#d1d5db" stroke="#4b5563" stroke-width="2"/>')
        o.append(T(cx,cy+R_+16,name,10,weight=600)); o.append(T(cx,cy+R_+29,'solder side; check the numbers on the insert',8,fill='#5a6878'))
        cups={1:(-0.95,-0.15),2:(0.95,-0.15),3:(0,0.95),4:(-0.55,-0.85),5:(0.55,-0.85)}
        for k,(dx,dy) in cups.items():
            px,py=cx+dx*P*1.15,cy+dy*P*1.15
            o.append(f'<circle cx="{px}" cy="{py}" r="7" fill="#e5c07b" stroke="#8a6d2a"/>'); o.append(T(px,py+3.5,str(k),8,weight=600))
            cups[k]=(px,py)
        for pin,net in ((3,'A'),(2,'B'),(1,'GND')):
            tgt=[(c,r) for c,r,nn,l in pads if l==f'J{j+1}-{pin}'][0]
            px,py=cups[pin]; tx,ty=X(tgt[0]),Y(tgt[1])
            midy=Y(ROWS-1)+P*(1.0+0.35*pin)+j*4
            o.append(f'<path d="M{px} {py} L{px} {midy} L{tx} {midy} L{tx} {ty}" fill="none" stroke="{col(net)}" stroke-width="2.4" stroke-linejoin="round" opacity="0.9"/>')
    # 4 and 5 link
    (p4a,p4b)=(X(7)-0.55*P*1.15, X(21)-0.55*P*1.15)
    o.append(f'<path d="M{p4a} {yb+P*2.3-0.85*P*1.15} Q{(p4a+p4b)/2} {yb+P*0.2} {p4b} {yb+P*2.3-0.85*P*1.15}" fill="none" stroke="#6b7280" stroke-width="1.6" stroke-dasharray="5 3"/>')
    o.append(T((X(7)+X(21))/2,yb+P*1.45,'pins 4 and 5: wire J1 to J2 directly (pass-through)',8.5,fill='#5a6878'))
    # module A/B wires to pads
    for l,net in (('A','A'),('B','B')):
        tgt=[(c,r) for c,r,nn,ll in pads if ll=='U1 '+l][0]; sx,sy=ab[l]; tx,ty=X(tgt[0]),Y(tgt[1])
        ex=X(COLS-1)+P*(0.3 if l=='A' else 0.48); dy=Y(5.5 if l=='A' else 5.7); bx=sx-(0 if l=='A' else 6)
        o.append(f'<path d="M{sx} {sy} L{bx} {sy} L{bx} {dy} L{ex} {dy} L{ex} {ty} L{tx} {ty}" fill="none" stroke="{col(net)}" stroke-width="2.4" stroke-linejoin="round" opacity="0.95"/>')
    o.append(T(X(COLS-1)+P*1.4,Y(10),'twist A and B',8.5,anchor='start',fill='#5a6878'))
    o.append(T(X(COLS-1)+P*1.4,Y(10)+12,'module pads to S26/T26,',8.5,anchor='start',fill='#5a6878'))
    o.append(T(X(COLS-1)+P*1.4,Y(10)+24,'laid along the edge',8.5,anchor='start',fill='#5a6878'))
    return o
def copper_side():
    o=[]; board(o,True)
    for p in parts:
        for c,r,n,l in p['pins']: solder(o,c,r,True,fill='#c7ccd3')
    for a,b,n in links: solder(o,*a,True,fill=col(n)); solder(o,*b,True,fill=col(n))
    for c,r,n,l in pads: solder(o,c,r,True,fill=col(n))
    return o
def write(fn,o,w,h,title):
    s=f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" role="img" aria-label="{title}"><rect width="{w}" height="{h}" fill="#fff"/>'+''.join(o)+'</svg>'
    open(fn,'w').write(s)
write('sb_parts.svg',comp_side(),W,H,'Stripboard, component side')
write('sb_copper.svg',copper_side(),X0*2+(COLS-1)*P,Y0+(ROWS-1)*P+60,'Stripboard, copper side')
print('ok')
