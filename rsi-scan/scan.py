import os, time, datetime as dt
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import requests
import FinanceDataReader as fdr
import xml.etree.ElementTree as ET
import re
from pathlib import Path
state=Path('rsi-state-v2'); state.mkdir(exist_ok=True)

now=dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
end=now.date() if now.hour>=16 else now.date()-dt.timedelta(days=1)
def fetch_history(code,count=300):
    for attempt in range(3):
        try:
            res=requests.get("https://fchart.stock.naver.com/sise.nhn",params={"symbol":code,"timeframe":"day","count":count,"requestType":0},headers={"User-Agent":"Mozilla/5.0"},timeout=20)
            res.raise_for_status()
            raw=res.content
            try:
                root=ET.fromstring(raw)
            except (ValueError, ET.ParseError):
                match=re.search(br'encoding=["\']([^"\']+)["\']',raw[:200],re.I)
                encoding=match.group(1).decode("ascii") if match else "cp949"
                decoded=raw.decode(encoding)
                decoded=re.sub(r'^\s*<\?xml[^?]*\?>','',decoded)
                root=ET.fromstring(decoded)
            data=[x.attrib["data"].split("|") for x in root.findall(".//item")]
            if not data: raise ValueError("empty chart")
            f=pd.DataFrame(data,columns=["day","open","high","low","close","volume"])
            f=f[f.day<=end.strftime("%Y%m%d")].sort_values("day").drop_duplicates("day")
            for k in ["close","volume"]: f[k]=pd.to_numeric(f[k],errors="raise")
            time.sleep(.3)
            return f
        except Exception:
            if attempt==2: raise
            time.sleep(2**attempt)
def history(code, target=None):
    path=state/(code+".csv")
    old=None
    if path.exists():
        try:
            old=pd.read_csv(path,dtype={"day":str})
            if old.empty or not {"day","close","volume"}.issubset(old.columns): old=None
        except Exception: old=None
    if old is not None and target and old.iloc[-1].day==target:
        return old
    count=300
    if old is not None:
        gap=(end-dt.datetime.strptime(old.iloc[-1].day,"%Y%m%d").date()).days
        count=min(300,max(10,gap+7))
    fresh=fetch_history(code,count)
    if fresh.empty: raise ValueError("empty dated chart")
    if old is not None and count<300:
        overlap=old.merge(fresh,on="day",suffixes=("_old","_new"))
        if overlap.empty or (overlap.close_old!=overlap.close_new).any():
            fresh=fetch_history(code,300)
            old=None
    if old is not None and count<300:
        fresh=pd.concat([old,fresh]).drop_duplicates("day",keep="last")
    fresh=fresh.sort_values("day").tail(300)
    tmp=path.with_suffix(".tmp")
    fresh.to_csv(tmp,index=False)
    tmp.replace(path)
    return fresh
def rsi(s):
    a=s.diff().dropna()
    g=a.clip(lower=0); l=-a.clip(upper=0)
    u=g.iloc[:2].mean(); v=l.iloc[:2].mean()
    for x,y in zip(g.iloc[2:],l.iloc[2:]): u=(u+x)/2; v=(v+y)/2
    return 100*u/(u+v) if u+v else 50
latest=history("005930").iloc[-1].day
if (end-dt.datetime.strptime(latest,"%Y%m%d").date()).days>5: raise RuntimeError("Stale reference data")
listing=pd.concat([fdr.StockListing(m) for m in ("KOSPI","KOSDAQ")]).drop_duplicates("Code")
if len(listing)<1500: raise RuntimeError("Incomplete listing")
universe=[(str(x.Code).zfill(6),str(x.Name)) for x in listing.itertuples() if str(x.Code).zfill(6).endswith("0") and "스팩" not in str(x.Name) and "기업인수목적" not in str(x.Name)]
def scan(item):
    code,name=item
    try:
        f=history(code,latest)
        if f.iloc[-1].day!=latest: return None,(code,'stale or suspended chart')
        if len(f)<200 or f.iloc[-1].volume<=0: return None,None
        s=f.close
        ma=s.tail(200).mean()
        if s.iloc[-1]<=ma: return None,None
        score=rsi(s)
        if score>4 or pd.isna(score): return None,None
        return dict(ticker=code,name=name,close=int(s.iloc[-1]),rsi=round(score,4),change=round((s.iloc[-1]/s.iloc[-2]-1)*100,2),volume=int(f.iloc[-1].volume),ma200=round(ma,2)),None
    except Exception as e:
        return None,(code,str(e))
rows=[]; errors=[]
with ThreadPoolExecutor(max_workers=4) as pool:
    for i,(row,err) in enumerate(pool.map(scan,universe),1):
        if row: rows.append(row)
        if err: errors.append(err)
        if i%100==0: print(f"{i}/{len(universe)} scanned, {len(errors)} errors",flush=True)
rows.sort(key=lambda r:r["rsi"])
out=pd.DataFrame(rows,columns=["ticker","name","close","rsi","change","volume","ma200"])
out.to_csv("rsi-results.csv",index=False,encoding="utf-8-sig")
pd.DataFrame(errors,columns=["ticker","error"]).to_csv("rsi-errors.csv",index=False)
if len(errors)>len(universe)*.05: raise RuntimeError(f"Too many data errors: {len(errors)}")
msg=f"RSI(2) ≤ 4 / 종가 > MA200 | {latest} 종가 | {len(rows)}종목\n네이버 금융 / 보통주 추정 필터 / 조회 실패 {len(errors)}건\n"
lines=[f"{r['name']} ({r['ticker']}) {r['close']:,}원 | RSI {r['rsi']:.2f} | {r['change']:+.2f}% | 200일선 {r['ma200']:,.0f}원 | 거래량 {r['volume']:,}" for r in rows]
url="https://api.telegram.org/bot"+os.environ["TELEGRAM_BOT_TOKEN"]+"/sendMessage"
for i in range(0,max(1,len(lines)),20):
    res=requests.post(url,json={"chat_id":os.environ["TELEGRAM_CHAT_ID"],"text":msg+"\n".join(lines[i:i+20])},timeout=30)
    if not res.ok: raise RuntimeError(f"Telegram HTTP {res.status_code}")
print(out.to_string(index=False))
