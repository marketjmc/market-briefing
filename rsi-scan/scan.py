import os, time, sqlite3, datetime as dt
from pathlib import Path
import pandas as pd
import requests
from pykrx import stock

p=Path("rsi-state"); p.mkdir(exist_ok=True)
db=sqlite3.connect(p/"prices.db")
db.execute("CREATE TABLE IF NOT EXISTS prices (day TEXT, ticker TEXT, close REAL, value REAL, volume REAL, PRIMARY KEY(day,ticker))")
db.execute("CREATE TABLE IF NOT EXISTS days (day TEXT PRIMARY KEY)")
now=dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
end=now.date() if now.hour>=16 else now.date()-dt.timedelta(days=1)
for day in pd.bdate_range(end-dt.timedelta(days=400),end):
    d=day.strftime("%Y%m%d")
    if db.execute("SELECT 1 FROM days WHERE day=?",(d,)).fetchone(): continue
    frames=[]
    for market in ("KOSPI","KOSDAQ"):
        f=stock.get_market_ohlcv_by_ticker(d,market=market)
        if not f.empty: frames.append(f)
        time.sleep(.4)
    if not frames: continue
    f=pd.concat(frames)
    if not {"종가","거래대금","거래량"}.issubset(f.columns): raise RuntimeError("Unexpected KRX response")
    if f["거래량"].sum()==0: continue
    with db:
        db.executemany("INSERT OR REPLACE INTO prices VALUES (?,?,?,?,?)",[(d,str(t),float(r["종가"]),float(r["거래대금"]),float(r["거래량"])) for t,r in f.iterrows() if r["종가"]>0])
        db.execute("INSERT INTO days VALUES (?)",(d,))
latest=db.execute("SELECT MAX(day) FROM days").fetchone()[0]
if not latest or (end-dt.datetime.strptime(latest,"%Y%m%d").date()).days>5: raise RuntimeError("No recent data")
df=pd.read_sql_query("SELECT * FROM prices ORDER BY day",db)
def rsi(s):
    a=s.diff().dropna()
    if len(a)<2: return float("nan")
    g=a.clip(lower=0); l=-a.clip(upper=0)
    u=g.iloc[:2].mean(); v=l.iloc[:2].mean()
    for x,y in zip(g.iloc[2:],l.iloc[2:]): u=(u+x)/2; v=(v+y)/2
    return 100*u/(u+v) if u+v else 50
rows=[]
for ticker,f in df.groupby("ticker"):
    if f.iloc[-1].day!=latest or f.iloc[-1].volume<=0 or len(f)<200: continue
    if not ticker.endswith("0"): continue
    s=f.close
    if s.iloc[-1] <= s.tail(200).mean(): continue
    score=rsi(s)
    if score>4 or pd.isna(score): continue
    name=stock.get_market_ticker_name(ticker)
    if not name or "스팩" in name or "기업인수목적" in name: continue
    rows.append(dict(ticker=ticker,name=name,close=int(s.iloc[-1]),rsi=round(score,4),change=round((s.iloc[-1]/s.iloc[-2]-1)*100,2),value=int(f.iloc[-1].value),ma200=round(s.tail(200).mean(),2) if len(s)>=200 else None))
rows.sort(key=lambda r:r["rsi"])
out=pd.DataFrame(rows,columns=["ticker","name","close","rsi","change","value","ma200"])
out.to_csv("rsi-results.csv",index=False,encoding="utf-8-sig")
msg=f"RSI(2) ≤ 4 / 종가 > MA200 | {latest} 종가 | {len(rows)}종목\n수정주가 미적용 / 보통주 추정 필터\n"
lines=[f"{r['name']} ({r['ticker']}) {r['close']:,}원 | RSI {r['rsi']:.2f} | {r['change']:+.2f}% | 거래대금 {r['value']/1e8:.1f}억" for r in rows]
url="https://api.telegram.org/bot"+os.environ["TELEGRAM_BOT_TOKEN"]+"/sendMessage"
for i in range(0,max(1,len(lines)),25):
    res=requests.post(url,json={"chat_id":os.environ["TELEGRAM_CHAT_ID"],"text":msg+"\n".join(lines[i:i+25])},timeout=30)
    res.raise_for_status()
print(out.to_string(index=False))
