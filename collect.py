"""Collect source observations and build a dated briefing without carrying data forward."""
import json
import logging
import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree

import xlrd
from zoneinfo import ZoneInfo

import exchange_calendars as calendars
import pandas as pd

KST = ZoneInfo("Asia/Seoul")
NOW = datetime.now(timezone.utc)
ROOT = Path(__file__).resolve().parent
BLS = "https://www.bls.gov/schedule/news_release/bls.ics"
FED = "https://www.federalreserve.gov/feeds/press_all.xml"
ECB = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml"
TREASURY = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"
OIL_SERIES = {"CL=F": ("RWTC", "WTI 현물"), "BZ=F": ("RBRTE", "브렌트유 현물")}
OFFICIAL_SYMBOLS = {"KRW=X", "^TNX", *OIL_SERIES}
LICENSED_QUOTES = os.environ.get("MARKET_QUOTES_LICENSED") == "true"
INDICES = {
    "미국": [("다우존스", "^DJI", "XNYS"), ("나스닥", "^IXIC", "XNYS"),
           ("S&P 500", "^GSPC", "XNYS"), ("필라델피아 반도체", "^SOX", "XNYS")],
    "유럽": [("FTSE 100", "^FTSE", "XLON"), ("DAX", "^GDAXI", "XETR"),
           ("CAC 40", "^FCHI", "XPAR")],
    "아시아": [("닛케이 225", "^N225", "XTKS"), ("상해종합", "000001.SS", "XSHG"),
            ("항셍", "^HSI", "XHKG")],
    "한국": [("코스피", "^KS11", "XKRX"), ("코스닥", "^KQ11", "XKRX")],
    "경제 지표": [("원·달러 환율", "KRW=X", None), ("달러 인덱스", "DX-Y.NYB", None),
               ("미국 국채 10년물 금리", "^TNX", None), ("WTI 선물", "CL=F", None),
               ("브렌트유 선물", "BZ=F", None), ("국제 금 선물", "GC=F", None),
               ("VIX", "^VIX", None)],
}
UNITS = {"KRW=X": "원/USD", "^TNX": "%", "CL=F": "USD/배럴",
         "BZ=F": "USD/배럴", "GC=F": "USD/트로이온스"}


def get(url, headers=None):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0", **(headers or {})})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=18) as response:
                return response.read()
        except HTTPError as error:
            if error.code not in {408, 429, 500, 502, 503, 504}:
                raise
            retry_after = error.headers.get("Retry-After")
            if retry_after:
                delay = (int(retry_after) if retry_after.isdecimal() else
                         (parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds())
                if delay > 60:
                    raise
            else:
                delay = 2 ** attempt
            if attempt == 2:
                raise
        except OSError:
            if attempt == 2:
                raise
            delay = 2 ** attempt
        logging.warning("재시도 %s/2 %s", attempt + 1, request.host)
        time.sleep(max(0, delay))


def exchange_state(name):
    exchange = calendars.get_calendar(name)
    local_day = pd.Timestamp(NOW.astimezone(exchange.tz).date())
    today = exchange.date_to_session(local_day, direction="previous")
    if today != local_day:
        return today.date(), "휴장 (거래소 일정)", exchange.session_close(today)
    close = exchange.session_close(today)
    if NOW >= close:
        return today.date(), "장 마감", close
    previous = exchange.previous_session(today)
    status = "개장 전" if NOW < exchange.session_open(today) else "장중 · 최근 마감값"
    return previous.date(), status, exchange.session_close(previous)


def korean_index(symbol, row):
    code = {"^KS11": "KOSPI", "^KQ11": "KOSDAQ"}[symbol]
    row.update(source="네이버페이 증권", url=f"https://m.stock.naver.com/domestic/index/{code}")
    payload = json.loads(get(f"https://m.stock.naver.com/api/index/{code}/price?page=1&pageSize=40"))
    observations = {}
    for item in payload:
        day = datetime.fromisoformat(item["localTradedAt"]).date()
        value = float(item["closePrice"].replace(",", ""))
        if math.isfinite(value):
            observations[day] = value
    return observations


def yahoo_index(encoded):
    payload = json.loads(get(
        f"https://query2.finance.yahoo.com/v8/finance/chart/{encoded}?range=3mo&interval=1d"
    ))["chart"]["result"][0]
    meta = payload["meta"]
    tz = ZoneInfo(meta["exchangeTimezoneName"])
    quote_time = datetime.fromtimestamp(meta["regularMarketTime"], timezone.utc)
    observations = {}
    for stamp, value in zip(payload["timestamp"], payload["indicators"]["quote"][0]["close"], strict=True):
        if isinstance(value, (int, float)) and math.isfinite(value):
            observations[datetime.fromtimestamp(stamp, tz).date()] = value
    return observations, tz, quote_time


def official_observations(symbol, row):
    if symbol in OIL_SERIES:
        series, name = OIL_SERIES[symbol]
        history_url = f"https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s={series}&f=D"
        row.update(name=name, source="미국 에너지정보청", url=history_url, session="EIA 일별 현물가")
        download = f"https://www.eia.gov/dnav/pet/hist_xls/{series}d.xls"
        with xlrd.open_workbook(file_contents=get(download), on_demand=True) as workbook:
            sheet = workbook.sheet_by_name("Data 1")
            observations = {
                xlrd.xldate_as_datetime(date.value, workbook.datemode).date(): price.value
                for date, price in (sheet.row(i)[:2] for i in range(3, sheet.nrows))
                if date.ctype == xlrd.XL_CELL_DATE and price.ctype == xlrd.XL_CELL_NUMBER
            }
        return observations, ZoneInfo("America/New_York"), None
    if symbol == "KRW=X":
        row.update(source="유럽중앙은행", url=ECB, session="ECB 기준환율 · 유럽 영업일")
        observations = {}
        for node in ElementTree.fromstring(get(ECB)).iter():
            if "time" not in node.attrib:
                continue
            rates = {child.attrib["currency"]: float(child.attrib["rate"]) for child in node}
            observations[datetime.fromisoformat(node.attrib["time"]).date()] = rates["KRW"] / rates["USD"]
        return observations, ZoneInfo("Europe/Brussels"), None
    row.update(source="미국 재무부", url="https://home.treasury.gov/resource-center/data-chart-center/interest-rates",
               session="미국 재무부 일별 수익률")
    tz = ZoneInfo("America/New_York")
    year = NOW.astimezone(tz).year
    observations = {}
    namespace = "{http://schemas.microsoft.com/ado/2007/08/dataservices}"
    years = [year - 1, year] if NOW.month <= 2 else [year]
    for selected_year in years:
        params = urlencode({"data": "daily_treasury_yield_curve", "field_tdr_date_value": selected_year})
        for element in ElementTree.fromstring(get(f"{TREASURY}?{params}")).iter():
            day = element.findtext(namespace + "NEW_DATE")
            value = element.findtext(namespace + "BC_10YEAR")
            if day and value:
                observations[datetime.fromisoformat(day).date()] = float(value)
    return observations, tz, None


def market(item):
    label, symbol, exchange = item
    encoded = quote(symbol, safe="")
    row = {"name": label, "symbol": symbol, "unit": UNITS.get(symbol, "pt"),
           "source": "Yahoo Finance", "url": f"https://finance.yahoo.com/quote/{encoded}/",
           "status": "확인 불가", "history": [], "session": "거래소 일정 미적용"}
    try:
        expected, session, close = exchange_state(exchange) if exchange else (None, row["session"], None)
        row["session"] = session
        if symbol in OFFICIAL_SYMBOLS:
            observations, tz, quote_time = official_observations(symbol, row)
        elif not LICENSED_QUOTES:
            row.update(status="확인 불가 · 공개 사용 권한 미확인",
                       source="네이버페이 증권" if exchange == "XKRX" else "Yahoo Finance",
                       url=f"https://m.stock.naver.com/domestic/index/{'KOSPI' if symbol == '^KS11' else 'KOSDAQ'}"
                           if exchange == "XKRX" else row["url"])
            return row
        elif exchange == "XKRX":
            observations = korean_index(symbol, row)
            tz, quote_time = KST, None
        else:
            observations, tz, quote_time = yahoo_index(encoded)
        cutoff = expected if expected is not None else NOW.astimezone(tz).date()
        points = sorted((day, value) for day, value in observations.items() if day <= cutoff and math.isfinite(value))
        if not points:
            raise ValueError("유효 시세 없음")
        day, value = points[-1]
        row["latest_source_date"] = day.isoformat()
        if expected and day != expected:
            raise ValueError(f"최신 마감 거래일 {expected} 데이터 미수신")
        if not expected and (NOW.astimezone(tz).date() - day).days > 4:
            raise ValueError("공급자 관측치가 4일보다 오래됨")
        previous_day, previous = points[-2] if len(points) > 1 else (None, None)
        if exchange and previous_day != calendars.get_calendar(exchange).previous_session(pd.Timestamp(day)).date():
            previous_day, previous = None, None
        basis = close if close is not None else quote_time if quote_time and quote_time.astimezone(tz).date() == day else None
        row.update(status="마감 시세 · 지연 가능" if exchange else "공급자 일별 관측 · 지연 가능",
                   date=day.isoformat(), basis=basis.isoformat() if basis is not None else None,
                   basis_type="예정 마감" if exchange else "공급자 시각",
                   previous_date=previous_day.isoformat() if previous_day else None, previous=previous,
                   value=value, change=(value - previous) / previous * 100 if previous else None,
                   history=[[day.isoformat(), value] for day, value in points[-30:]])
    except Exception as error:
        logging.error("%s %s: %s", label, symbol, error)
    return row


def news_feed(category, publisher, url):
    result = {"name": category, "url": url, "items": [], "ok": False}
    try:
        root = ElementTree.fromstring(get(url))
        items = []
        for item in root.iter():
            if item.tag.rsplit("}", 1)[-1] != "item":
                continue
            fields = {child.tag.rsplit("}", 1)[-1]: child.text for child in item}
            date = fields.get("pubDate") or fields.get("date")
            link = (fields.get("link") or "").strip()
            title = (fields.get("title") or "").strip()
            if not date or not title or not link.startswith(("https://", "http://")):
                continue
            try:
                published = parsedate_to_datetime(date) if "," in date else datetime.fromisoformat(date)
                if published.tzinfo is None:
                    continue
            except ValueError:
                logging.warning("%s 기사 게시일 확인 불가", publisher)
                continue
            if NOW - timedelta(days=7) <= published <= NOW:
                items.append({"title": title, "source": publisher, "url": link,
                              "published": published.astimezone(timezone.utc).isoformat()})
        result.update(ok=True, items=sorted(items, key=lambda item: item["published"], reverse=True)[:5])
    except Exception as error:
        logging.error("%s: %s", category, error)
    return result


def economic_calendar():
    result = {"name": "미국 노동통계국", "url": BLS, "items": [], "ok": False}
    try:
        content = get(BLS).decode("utf-8-sig")
        if "BEGIN:VCALENDAR" not in content:
            raise ValueError("일정 형식 불일치")
        content = re.sub(r"\r?\n[ \t]", "", content)
        items = []
        for event in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", content, re.S):
            start = re.search(r"^DTSTART(?:;TZID=([^:\r\n]+))?:(\d{8}T\d{6})(Z?)\s*$", event, re.M)
            title = re.search(r"^SUMMARY:(.+)", event, re.M)
            if not start or not title:
                continue
            tz_name = start[1] if start[1] not in (None, "US-Eastern") else "America/New_York"
            tz = timezone.utc if start[3] else ZoneInfo(tz_name)
            date = datetime.strptime(start[2], "%Y%m%dT%H%M%S").replace(tzinfo=tz)
            if NOW < date <= NOW + timedelta(days=14):
                items.append({"title": title[1].strip().replace(r"\,", ","), "date": date.isoformat()})
        result.update(ok=True, items=sorted(items, key=lambda item: item["date"]))
    except Exception as error:
        logging.error("경제 일정: %s", error)
    return result


def summary(markets):
    lines = []
    for name, rows in markets.items():
        if name == "경제 지표":
            continue
        valid = [row for row in rows if row.get("change") is not None]
        if not valid:
            lines.append(f"{name} 주요 지수 등락 확인 불가")
            continue
        pieces = ", ".join(f"{row['name']} {row['change']:+.2f}%" for row in valid)
        rises = sum(row["change"] > 0 for row in valid)
        falls = sum(row["change"] < 0 for row in valid)
        direction = "상승 우세" if rises > falls else "하락 우세" if falls > rises else "혼조·보합"
        lines.append(f"{name} {direction} ({len(valid)}/{len(rows)}개 확인) · {pieces}")
    for row in markets["경제 지표"]:
        if row.get("value") is not None and row["symbol"] in OFFICIAL_SYMBOLS:
            lines.append(f"{row['name']} {row['value']:,.2f} {row['unit']} · 관측일 {row['date']}")
    return lines


def main():
    from korea import korean_market

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    feeds = [("유럽 경제·통화정책", "유럽중앙은행", "https://www.ecb.europa.eu/rss/press.html"),
             ("미국 경제 지표", "미국 경제분석국", "https://www.bea.gov/rss/rss.xml"),
             ("연준·금리 공식 발표", "미국 연방준비제도", FED),
             ("한국 경제·정책", "대한민국 정책브리핑", "https://www.korea.kr/rss/economy.xml")]
    all_items = [item for group in INDICES.values() for item in group]
    # Warm the exchange-calendars registry before concurrent requests.
    for name in sorted({exchange for _, _, exchange in all_items if exchange}):
        try:
            calendars.get_calendar(name)
        except Exception as error:
            logging.error("%s 거래소 일정 초기화: %s", name, error)
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {item[1]: executor.submit(market, item) for item in all_items}
        news = [executor.submit(news_feed, *feed) for feed in feeds]
        schedule = executor.submit(economic_calendar)
        korean = executor.submit(korean_market, get, exchange_state, LICENSED_QUOTES)
        markets = {name: [futures[item[1]].result() for item in group] for name, group in INDICES.items()}
        now = datetime.now(KST)
        report = {"date": now.date().isoformat(), "updated": now.isoformat(), "markets": markets,
                  "news": [future.result() for future in news], "calendar": schedule.result(),
                  "korea": korean.result(), "summary": summary(markets)}
    missing = sum(row.get("value") is None for rows in markets.values() for row in rows)
    report["missing"] = missing
    path = ROOT / "archive" / f"{report['date']}.json"
    path.parent.mkdir(exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(path)
    logging.info("저장 %s · 시세 %s/%s 확인", path, len(all_items) - missing, len(all_items))


if __name__ == "__main__":
    main()
