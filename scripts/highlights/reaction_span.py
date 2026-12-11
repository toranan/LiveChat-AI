"""For each strong moment, find where the laughter reaction starts and fades (5s bins)."""
import json, re, sys
from pathlib import Path
LAUGH = ("ㅋㅋ","ㅎㅎ","웃기","웃겨","개웃","레전드","ㅁㅊ","미쳤")
def is_laugh(m): return any(w in m for w in LAUGH) or (m.count("ㅋ")+m.count("ㅎ"))>=2
def fmt(s): s=int(s); return f"{s//3600}:{s%3600//60:02d}:{s%60:02d}"
cache=Path(sys.argv[1]); views={}
for t in ("214656013","214663743","214675441"):
    v=json.loads((cache.parent/f"view_{t}.json").read_text())["data"]; msgs=[]; off=0.0
    for f in v["files"]:
        msgs += [(off+a,m) for a,u,m in json.loads((cache/f"{f['file_info_key']}.json").read_text())]
        off += f["duration"]/1000
    views[t]=(msgs,off)
moments=[("214675441",1290+20),("214675441",6430+20),("214675441",7350+20),("214675441",7840+20),
         ("214675441",1035+20),("214663743",5790+20),("214656013",2200+20),("214675441",6895+20),
         ("214663743",4725+20),("214675441",1475+20),("214663743",5670+20)]
for i,(t,burst) in enumerate(moments,1):
    msgs,total=views[t]; nb=int(total//5)+1; lc=[0]*nb
    for a,m in msgs:
        if is_laugh(m): lc[min(int(a//5),nb-1)]+=1
    b=burst//5; base=sum(lc[max(0,b-60):b-6])/max(1,len(lc[max(0,b-60):b-6]))
    thr=max(3, base*2)
    on=b
    while on>0 and lc[on-1]>thr: on-=1
    peak=max(range(b,b+8),key=lambda k:lc[k])
    off=peak
    while off+1<nb and (lc[off+1]>thr or lc[min(off+2,nb-1)]>thr): off+=1
    curve="".join(" ▁▂▃▄▅▆▇█"[min(8,int(lc[k]/max(lc[peak],1)*8))] for k in range(on-4,off+5))
    print(f"#{i:<2} [{t}] reaction {fmt(on*5)} → {fmt((off+1)*5)}  ({(off+1-on)*5:>3}s)  per5s base={base:4.1f} peak={lc[peak]:>3}  {curve}")
