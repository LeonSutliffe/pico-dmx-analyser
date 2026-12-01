# Stripboard layout for the DMX analyser (rev J). Strips run horizontally (rows). (col,row) from component side.
COLS, ROWS = 32, 24
cuts = set()
def cut(c, rows):
    for r in rows: cuts.add((c, r))
parts = []   # dict(ref, kind, pins=[(c,r,net,label)], extra)
links = []   # (ref,(c1,r1),(c2,r2),net,colour)
pads  = []   # off-board wire pads (c,r,net,label)
def part(ref, kind, pins, **kw): parts.append(dict(ref=ref, kind=kind, pins=pins, **kw))
def two(ref, kind, a, b, na, nb, val=''):  part(ref, kind, [(a[0],a[1],na,''),(b[0],b[1],nb,'')], val=val)
def link(a, b, net): links.append((a, b, net))
def pad(c, r, net, label): pads.append((c, r, net, label))

# ---- M1 RP2350-Zero: left header col 3, right header col 9, rows 1..8 (USB-C at top edge)
L = ['5V','GND','3V3','GP29','GP28','GP27','GP26','GP15']
R = ['GP0','GP1','GP2','GP3','GP4','GP5','GP6','GP7']
NET = {'5V':'5V','GND':'GND','3V3':'3V3','GP0':'TX','GP1':'RX','GP3':'DE','GP4':'SDA','GP5':'SCL','GP6':'BIAS','GP7':'TERM'}
part('M1','rp2350', [(3,1+i,NET.get(n,'nc_'+n),n) for i,n in enumerate(L)] + [(9,1+i,NET.get(n,'nc_'+n),n) for i,n in enumerate(R)])
cut(6, range(1,9))
link((0,1),(0,9),'5V'); link((1,2),(1,11),'GND'); link((2,3),(2,10),'3V3'); link((2,0),(2,2),'GND')
# ---- U1 MAX3485 module, 5-pin header in col 31 rows 0..4, body overhangs right edge
part('U1','max485', [(31,0,'GND','GND'),(31,1,'TX','TXD'),(31,2,'RX','RXD'),(31,3,'3V3','VCC'),(31,4,'DE','EN')])
cut(10,[3]); link((21,3),(21,10),'3V3')
two('R14','res',(23,0),(23,4),'GND','DE','10k')
two('C1','cap',(22,0),(22,3),'GND','3V3','100n')
# ---- power rails: row 9 = 5V, row 10 = 3V3, row 11 = GND
two('C2','ecap',(14,10),(14,11),'3V3','GND','10µ')
two('C4','cap',(16,9),(16,11),'5V','GND','100n')
two('C5','ecap',(17,9),(17,11),'5V','GND','10µ')
def dip(ref, lc, top, nets):
    rc = lc+3
    pins = [(lc,top+i,nets[i+1],str(i+1)) for i in range(4)] + [(rc,top+i,nets[8-i],str(8-i)) for i in range(4)]
    part(ref,'dip8',pins)
# ---- U4 AQW212 termination: both LEDs in series from 5V, GP7 pulls low = on; output channel 1 only
dip('U4',14,13,{1:'T_LED',2:'T_MID',3:'T_MID',4:'TERM',5:'nc_U4_5',6:'nc_U4_6',7:'B',8:'T_NODE'})
cut(11,[13,14,16]); cut(12,[12,15,17]); cut(16, range(13,17)); cut(21, range(13,17))
two('R19','res',(13,9),(13,13),'5V','T_LED','330R')
link((13,14),(13,15),'T_MID'); link((12,8),(12,16),'TERM')
two('R7','res',(18,13),(18,18),'T_NODE','A','120R')
link((19,14),(19,19),'B')
# ---- U3 AQW212 RDM bias: same LED drive from GP6
dip('U3',24,13,{1:'B_LED',2:'B_MID',3:'B_MID',4:'BIAS',5:'B_LO',6:'B',7:'A',8:'B_HI'})
cut(25, range(13,17))
two('R17','res',(23,9),(23,13),'5V','B_LED','330R')
link((23,14),(23,15),'B_MID'); link((22,7),(22,16),'BIAS')
two('R8','res',(28,9),(28,13),'5V','B_HI','510R')
two('R9','res',(31,11),(31,16),'GND','B_LO','510R')
link((29,14),(29,18),'A'); link((30,15),(30,19),'B')
# ---- M2 ADS1015 breakout: pins in col 3 rows 12..21, body to the right
an = ['VCC','GND','SDA','SCL','ADDR','ALERT','A0','A1','A2','A3']
anet = {'VCC':'3V3','GND':'GND','SDA':'SDA','SCL':'SCL','ADDR':'GND','ALERT':'nc_ALERT','A0':'ADC0','A1':'ADC1','A2':'3V3','A3':'nc_A3'}
part('M2','ads', [(3,12+i,anet[n],n) for i,n in enumerate(an)])
link((10,5),(10,14),'SDA'); link((11,6),(11,15),'SCL')
link((8,10),(8,12),'3V3'); link((9,11),(9,13),'GND'); link((8,13),(8,16),'GND')
link((0,12),(0,20),'3V3'); two('C3','cap',(2,12),(2,13),'3V3','GND','100n')
cut(13,[18,19])
# dividers
two('R1','res',(11,18),(15,18),'ADC0','A','100k')
two('R4','res',(12,19),(16,19),'ADC1','B','100k')
two('R2','res',(8,18),(8,22),'ADC0','GND','20k')
two('R3','res',(9,18),(9,23),'ADC0','3V3','20k')
two('R5','res',(10,19),(10,22),'ADC1','GND','20k')
two('R6','res',(11,19),(11,23),'ADC1','3V3','20k')
link((1,13),(1,22),'GND'); link((2,20),(2,23),'3V3')
# ---- protection and wire pads
two('D5','tvs',(22,18),(22,22),'A','GND','P6KE15CA')
two('D6','tvs',(23,19),(23,23),'B','GND','P6KE15CA')
cut(13,[23]); link((24,22),(24,23),'GND')
pad(16,18,'A','J1-3'); pad(17,18,'A','J2-3')
pad(17,19,'B','J1-2'); pad(18,19,'B','J2-2')
pad(14,22,'GND','J1-1'); pad(15,22,'GND','J2-1')
pad(25,18,'A','U1 A'); pad(25,19,'B','U1 B')
