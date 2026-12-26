#!/usr/bin/env python3
"""Poll news and OpenDART filings and send new items to Telegram."""
import argparse
from functools import partial
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from html import unescape
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
from zipfile import ZipFile, is_zipfile
from io import BytesIO
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
DART = "https://opendart.fss.or.kr/api/"
GOOGLE_NEWS = "https://news.google.com/rss/search"
NAVER_STOCK_NEWS = "https://m.stock.naver.com/api/news/stock/"
TICKER = "199430"
IL_TICKER = "307180"
IL_NAME_PATTERN = r"아이엘(?:사이언스)?"
STOCKS = {
    TICKER: ("케이엔알시스템", ('"케이엔알시스템"', '"KNR시스템"')),
    "247540": ("에코프로비엠", ('"에코프로비엠"',)),
    "178320": ("서진시스템", ('"서진시스템"',)),
    "011790": ("SKC", ('"SKC"', '"에스케이씨"')),
    IL_TICKER: ("아이엘", ('"아이엘" OR "아이엘사이언스"',)),
}


def retry_after_seconds(value):
    value = (value or "").strip()
    try:
        if re.fullmatch(r"[0-9]+", value):
            return int(value)
        if value:
            when = parsedate_to_datetime(value)
            if when.tzinfo is not None:
                return max(0, (when - datetime.now(KST)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        pass
    return 0


class NewsRetry:
    """Share Google's cooldown and time budget across a workflow run."""

    def __init__(self):
        self.resume_at = 0
        self.deadline = monotonic() + 60

    def defer(self, error, backoff):
        # Even a final failure may require a cooldown before the next query.
        requested = retry_after_seconds((error.headers or {}).get("Retry-After"))
        delay = max(backoff if backoff is not None else 4, requested)
        resume_at = monotonic() + delay
        self.resume_at = resume_at if resume_at < self.deadline else None
        return backoff is not None and self.resume_at is not None

    def wait(self):
        if self.resume_at is None or monotonic() >= self.deadline:
            raise RuntimeError("Google News 조회 시간 한도 초과")
        delay = self.resume_at - monotonic()
        if delay > 0:
            sleep(delay)
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise RuntimeError("Google News 조회 시간 한도 초과")
        return remaining


def request(service, url, params=None, headers=None, body=None, *, news_retry=None, timeout=20):
    if params:
        url += "?" + urlencode(params)
    req = Request(url, headers=headers or {}, data=body)
    delays = iter((2, 4))
    while True:
        attempt_timeout = min(timeout, news_retry.wait()) if news_retry else timeout
        try:
            with urlopen(req, timeout=attempt_timeout) as response:
                return response.read()
        except HTTPError as exc:
            exc.close()
            if news_retry and exc.code in (429, 503) and news_retry.defer(exc, next(delays, None)):
                print(f"{service} HTTP {exc.code}, 대기 후 재시도", file=sys.stderr)
                continue
            if body is None and not news_retry and exc.code in (502, 503, 504):
                delay = next(delays, None)
                if delay is not None:
                    sleep(delay)
                    continue
            raise RuntimeError(f"{service} HTTP {exc.code}") from None
        except (URLError, TimeoutError):
            raise RuntimeError(f"{service} 접속 실패") from None


def dart_items(db, key, ticker):
    params = {"crtfc_key": key}
    setting = "corp_code" if ticker == TICKER else f"corp_code:{ticker}"
    cached = db.execute("SELECT value FROM settings WHERE name=?", (setting,)).fetchone()
    if cached:
        corp_code = cached[0]
    else:
        raw = request("OpenDART", DART + "corpCode.xml", params)
        if not is_zipfile(BytesIO(raw)):
            try:
                error = ET.fromstring(raw)
            except ET.ParseError:
                raise RuntimeError("OpenDART 기업 목록이 ZIP 또는 오류 XML 형식이 아닙니다") from None
            status = (error.findtext("status") or "").strip()
            if re.fullmatch(r"[0-9]{3}", status):
                raise RuntimeError(f"OpenDART 기업 목록 응답 코드 {status}")
            raise RuntimeError("OpenDART 기업 목록 응답에서 상태 코드를 찾지 못했습니다")
        with ZipFile(BytesIO(raw)) as archive:
            root = ET.fromstring(archive.read("CORPCODE.xml"))
        codes = {(row.findtext("stock_code") or "").strip(): row.findtext("corp_code")
                 for row in root.findall("list")}
        corp_code = codes.get(ticker)
        if not corp_code:
            raise RuntimeError("OpenDART 기업 고유번호를 찾지 못했습니다")
        with db:
            for stock in STOCKS:
                if codes.get(stock):
                    name = "corp_code" if stock == TICKER else f"corp_code:{stock}"
                    db.execute("INSERT OR IGNORE INTO settings VALUES (?, ?)", (name, codes[stock]))

    start = datetime.now(KST).date() - timedelta(days=7)
    params.update(corp_code=corp_code, bgn_de=start.strftime("%Y%m%d"), page_count=100)
    items = {}
    page = 1
    while True:
        data = json.loads(request("OpenDART", DART + "list.json", dict(params, page_no=page)))
        if data["status"] == "013":
            return items
        if data["status"] != "000":
            raise RuntimeError(f"OpenDART 응답 코드 {data['status']}")
        for row in data["list"]:
            receipt = row["rcept_no"]
            date = datetime.strptime(row["rcept_dt"], "%Y%m%d").date()
            items[receipt] = (row["report_nm"], str(date),
                              "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + receipt)
        if page >= data["total_page"]:
            return items
        page += 1


def news_items(ticker, queries, retry):
    items = {}
    last_error = None
    for query in queries:
        try:
            items.update(news_items_for_query(query, retry))
        except (RuntimeError, ET.ParseError) as exc:
            print(f"Google 뉴스 검색 오류 ({query}): {exc}", file=sys.stderr)
            last_error = exc
    if last_error is not None or not items:
        try:
            items.update(naver_news_items(ticker))
        except RuntimeError as exc:
            if last_error and not items:
                raise RuntimeError(f"{last_error} / 네이버 증권 대체 조회 실패: {exc}") from None
            print(f"::warning::{ticker} 네이버 보완 조회 실패: {exc}", file=sys.stderr)
        else:
            print(f"{ticker} 네이버 증권 보완 조회 완료", file=sys.stderr)
    if ticker == "247540":
        items = {
            key: item for key, item in items.items()
            if re.search(r"에코프로\s*(?:비엠|BM(?![A-Za-z]))",
                         item[0].rsplit(" - ", 1)[0], re.IGNORECASE)
        }
    if ticker == IL_TICKER:
        # Match the listed company's name, including common Korean particles.
        name = (rf"(?<![가-힣A-Za-z0-9]){IL_NAME_PATTERN}"
                r"(?:에서|[은는이가의도과와에을를])?(?![가-힣A-Za-z0-9])")
        items = {key: item for key, item in items.items()
                 if re.search(name, item[0].rsplit(" - ", 1)[0])}
    return items


def recent_news(published, now):
    # Include the previous evening during the first two hours after midnight.
    cutoff = min(now.replace(hour=0, minute=0, second=0, microsecond=0),
                 now - timedelta(hours=2))
    return cutoff <= published <= now + timedelta(minutes=5)


def naver_news_items(ticker):
    raw = request("네이버 증권 뉴스", NAVER_STOCK_NEWS + ticker,
                  {"pageSize": 20, "page": 1}, timeout=8)
    try:
        groups = json.loads(raw)
    except ValueError:
        raise RuntimeError("뉴스 목록을 JSON으로 읽지 못했습니다") from None
    if not isinstance(groups, list):
        raise RuntimeError("뉴스 목록 응답 형식이 변경됐습니다")
    now = datetime.now(KST)
    items = {}
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("items"), list):
            raise RuntimeError("뉴스 목록 응답 형식이 변경됐습니다")
        for row in group["items"]:
            if not isinstance(row, dict):
                raise RuntimeError("기사 응답 형식이 변경됐습니다")
            url = row.get("mobileNewsUrl") or ""
            match = re.fullmatch(r"https://n\.news\.naver\.com/mnews/article/(\d+)/(\d+)", url)
            title = unescape(row.get("titleFull") or row.get("title") or "").strip()
            if not match or not title:
                continue
            try:
                published = datetime.strptime(row.get("datetime") or "", "%Y%m%d%H%M")
            except ValueError:
                continue
            if recent_news(published.replace(tzinfo=KST), now):
                identity = f"naver:{match[1]}/{match[2]}"
                office = unescape(row.get("officeName") or "네이버 증권")
                items[identity] = (f"{title} - {office}", published.strftime("%Y-%m-%d %H:%M KST"), url)
    return items


def news_items_for_query(query, retry):
    params = {
        "q": f"{query} when:1d",
        "hl": "ko",
        "gl": "KR",
        "ceid": "KR:ko",
    }
    root = ET.fromstring(request("Google News", GOOGLE_NEWS, params, news_retry=retry, timeout=8))
    channel = root.find("channel")
    if channel is None:
        raise RuntimeError("Google News RSS 채널을 찾지 못했습니다")
    now = datetime.now(KST)
    items = {}
    for row in channel.findall("item"):
        title = row.findtext("title")
        url = row.findtext("link", "").strip()
        date = row.findtext("pubDate")
        if not title or not date or urlsplit(url).scheme != "https":
            continue
        try:
            published = parsedate_to_datetime(date)
        except ValueError:
            continue
        if published.tzinfo is None:
            continue
        published = published.astimezone(KST)
        if not recent_news(published, now):
            continue
        identity = row.findtext("guid") or url
        items[identity] = (title, published.strftime("%Y-%m-%d %H:%M KST"), url)
    return items


def company_news_items():
    url = "http://www.knrsys.com/newsAll"
    page = request("케이엔알시스템 홈페이지", url).decode("utf-8")
    items = {}
    for article in re.findall(r'<article\b[^>]*>(.*?)</article>', page, re.DOTALL):
        link = re.search(
            r'<a\b[^>]*href="JavaScript:newsDetail\((\d+)\)"[^>]*>(.*?)</a>',
            article, re.DOTALL | re.IGNORECASE,
        )
        date = re.search(r'class="articleDate">\s*(\d{4}-\d{2}-\d{2})\s*<', article)
        if link and date:
            title = " ".join(unescape(re.sub(r"<[^>]+>", "", link[2])).split())
            if title:
                items[link[1]] = (title, date[1], url + "#view_pointer")
    if not items:
        raise RuntimeError("공식 뉴스 목록에서 게시물을 읽지 못했습니다")
    return items


def send(config, message):
    url = f"https://api.telegram.org/bot{config['TELEGRAM_BOT_TOKEN']}/sendMessage"
    payload = urlencode(dict(chat_id=config["TELEGRAM_CHAT_ID"], text=message)).encode()
    data = json.loads(request("Telegram", url, body=payload))
    if not data.get("ok"):
        raise RuntimeError("Telegram 발송 실패")


NEWS_IMPACT_RULES = (
    ("호재 가능성", r"수주\s*(?:성공|확정)|수주(?:했|하였|했다|했다고)|수주$|(?:공급|판매|납품)\s*계약\s*(?:체결|확정)|흑자\s*전환|(?:영업이익|순이익)[^,，…]{0,16}(?:증가|급증|개선)|실적\s*개선|자사주\s*소각"),
    ("악재 가능성", r"(?:공급|판매|납품)?\s*계약\s*(?:해지|취소)|적자\s*(?:전환|확대)|(?:영업이익|순이익)[^,，…]{0,16}(?:감소|급감)|실적\s*악화|거래\s*정지|상장\s*폐지|생산\s*중단"),
)


def article_body(source, key, url):
    """Fetch public article text with a short deadline per link."""
    import trafilatura

    if source == "공식 홈페이지 뉴스":
        page = request(
            "공식 홈페이지 기사", "http://www.knrsys.com/newsAllDetail",
            body=urlencode({"boardIdx": key}).encode(),
        )
    else:
        if urlsplit(url).hostname == "news.google.com":
            result = subprocess.run(
                [sys.executable, "-c",
                 "import sys; from googlenewsdecoder import gnewsdecoder; "
                 "print(gnewsdecoder(sys.argv[1]).get('decoded_url', ''))", url],
                capture_output=True, text=True, timeout=8, check=True,
            )
            url = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
        parsed = urlsplit(url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            return ""
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=5) as response:
            page = response.read(1_500_000)
    return trafilatura.extract(page, include_comments=False) or ""


def stock_alias(ticker):
    aliases = {
        TICKER: r"케이엔알시스템|KNR시스템",
        "247540": r"에코프로비엠|에코프로\s*BM",
        "178320": r"서진시스템",
        "011790": r"SKC|에스케이씨",
        IL_TICKER: IL_NAME_PATTERN,
    }
    return aliases[ticker]


def stock_pattern(ticker):
    return rf"(?<![A-Za-z0-9])(?:{stock_alias(ticker)}|{ticker})(?=[은는이가의을를와과도에로만측]|[^A-Za-z0-9가-힣]|$)"


def related_news(ticker, title, body):
    pattern = stock_pattern(ticker)
    if re.search(pattern, unescape(title), re.I):
        return True
    for line in (body or "").splitlines():
        if re.match(r"^\s*[\W_]*(?:관련|추천|인기|많이 본|함께 본)\s*(?:기사|뉴스)", line):
            break
        if re.search(pattern, line, re.I):
            return True
    return False


def news_impact(ticker, title, body=""):
    aliases = {ticker: stock_alias(ticker)}
    if body:
        evidence = {}
        for sentence in re.split(r"(?<=[.!?])\s+|\n+", body):
            sentence = " ".join(sentence.split())
            if not re.match(
                rf"^(?:\[[^\]]+\]\s*)*(?:{aliases[ticker]})(?:은|는|이|가|의|[,，:]|\s)",
                sentence, re.IGNORECASE,
            ):
                continue
            result = news_impact(ticker, title=sentence)
            if result.startswith(("호재 가능성", "악재 가능성")):
                evidence.setdefault(result.split(" · ", 1)[0], sentence[:180])
            elif "긍정·부정" in result:
                return "판단 보류 · 본문에 긍정·부정 단서가 함께 나옴"
        if len(evidence) == 1:
            label, sentence = next(iter(evidence.items()))
            return f"{label} · {sentence}"
        if evidence:
            return "판단 보류 · 본문에 긍정·부정 단서가 함께 나옴"
        return "판단 보류 · 본문에서 해당 종목의 직접 사업·실적 단서를 확인하지 못함"

    # Require the stock to be the named subject, not a secondary mention.
    subject = re.match(
        rf"^(?:\[[^\]]+\]\s*)*[\"“]?(?:{aliases[ticker]})[\"”]?(?:[,，:]|\s|[은는이가의]\s)",
        title, re.IGNORECASE,
    )
    if not subject:
        return "판단 보류 · 제목에서 해당 종목의 직접 이슈 확인 어려움"
    headline = re.sub(r"\s+-\s+[^-]+$", "", title[subject.end():]).strip()
    if re.search(r"\?|？|전망|가능성|기대|검토|추진|설\s*$|부인|미확정|무산|위기|목표", headline):
        return "판단 보류 · 전망 또는 불확실한 표현 포함"
    matches = [(label, re.search(pattern, headline)) for label, pattern in NEWS_IMPACT_RULES]
    evidence = [(label, match[0].strip()) for label, match in matches if match]
    if len(evidence) == 1:
        label, clue = evidence[0]
        return f"{label} · {clue}"
    if evidence:
        return "판단 보류 · 긍정·부정 단서가 함께 나옴"
    return "판단 보류 · 뚜렷한 사업·실적 단서 없음"


def alert_context(ticker, source, title):
    text = re.sub(r"\s+", "", title)
    if source == "공시":
        notes = ["정정 공시 · 이전 공시와 변경 사항 비교"] if "정정" in text else []
        for pattern, note in (
            ("해지|해제|철회|취소", "계약·결정 변경 · 사유와 영향 금액 확인"),
            ("전환가액|행사가액|리픽싱", "전환 조건 · 조정 전후 가격과 잔여 물량 확인"),
            ("전환청구|신주인수권행사|추가상장", "주식 물량 · 주식 수와 실제 상장일 확인"),
            ("전환사채|유상증자|신주인수권부사채", "자금 조달 · 발행 조건과 잠재 희석 확인"),
            ("공급계약|판매계약", "수주 · 매출 대비 비율과 계약 종료일 확인"),
            ("영업실적|손익구조|분기보고서|사업보고서|반기보고서", "실적 · 영업이익과 현금흐름 확인"),
            ("대량보유|소유주식", "지분 변동 · 변동 사유와 보유 비율 확인"),
        ):
            if re.search(pattern, text):
                notes.append(note)
                break
        return notes
    themes = {
        TICKER: ("핵융합", "휴머노이드", "원전해체", "유압로봇"),
        "011790": ("유리기판", "글라스기판", "앱솔릭스", "동박"),
        "247540": ("양극재", "리튬", "배터리", "ESS"),
        IL_TICKER: ("신공장", "증설", "자율주행", "전환사채"),
    }
    tags = [word for word in themes.get(ticker, ()) if word in text.upper()]
    return ["제목 키워드 · " + ", ".join(tags)] if tags else []


def deliver(db, config, ticker, source, items):
    state_key = source if ticker == TICKER else f"{ticker}:{source}"
    initial = not db.execute("SELECT 1 FROM settings WHERE name=?", (state_key,)).fetchone()
    title_index = f"{state_key}:titles"
    news = source == "뉴스"

    def seen_keys(key, title, date):
        keys = [(state_key, key)]
        if news:
            headline = " ".join(unescape(title).rsplit(" - ", 1)[0].split()).casefold()
            keys.append((title_index, f"{date[:10]}:{headline}"))
        return keys

    # Older caches only have Google article IDs. Seed the first Naver batch if
    # it arrives before we have had a chance to index any Google headlines.
    seed_fallback = (
        news and items and all(key.startswith("naver:") for key in items)
        and not db.execute("SELECT 1 FROM settings WHERE name=?", (title_index,)).fetchone()
    )
    if initial or seed_fallback:
        with db:
            for key, (title, date, _) in items.items():
                db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", seen_keys(key, title, date))
            db.execute("INSERT OR IGNORE INTO settings VALUES (?, 'ready')", (state_key,))
            if news:
                db.execute("INSERT OR IGNORE INTO settings VALUES (?, 'ready')", (title_index,))
        return 0
    sent = 0
    for key, (title, date, url) in sorted(items.items(), key=lambda item: item[1][1]):
        keys = seen_keys(key, title, date)
        if any(db.execute("SELECT 1 FROM seen WHERE source=? AND id=?", pair).fetchone()
               for pair in keys):
            with db:
                db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", keys)
            continue
        label = "뉴스 · 네이버 증권" if news and key.startswith("naver:") else source
        lines = [f"{STOCKS[ticker][0]} ({ticker}) · {label}", title[:500]]
        lines.extend(alert_context(ticker, source, title))
        if source in ("뉴스", "공식 홈페이지 뉴스"):
            try:
                body = article_body(source, key, url)
            except Exception as exc:
                print(f"{ticker} 기사 본문 확인 실패: {type(exc).__name__}", file=sys.stderr)
                body = ""
            if news and not related_news(ticker, title, body):
                if body:
                    with db:
                        db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", keys)
                continue
            impact = news_impact(ticker, title, body)
            if body and impact.startswith(("호재 가능성", "악재 가능성")):
                basis = "본문 기준"
                lines.append(f"주가 영향 참고({basis}) · {impact}")
        lines.extend((date, url))
        send(config, "\n".join(lines))
        with db:
            db.executemany("INSERT OR IGNORE INTO seen VALUES (?, ?)", keys)
        sent += 1
    if news and items:
        with db:
            db.execute("INSERT OR IGNORE INTO settings VALUES (?, 'ready')", (title_index,))
    return sent


def next_session_thresholds(rows):
    # The latest row is one trading session before the next session.
    return [(days, percent, *rows[-days], rows[-days][1] * (100 + percent) / 100)
            for days, percent in ((5, 60), (15, 100))]


def send_close_thresholds(db, config, now):
    if now.weekday() >= 5 or (now.hour, now.minute) < (15, 30):
        return
    today = now.date().isoformat()
    if db.execute("SELECT 1 FROM seen WHERE source='장 마감 기준가' AND id=?",
                  (today,)).fetchone():
        return

    url = "https://fchart.stock.naver.com/sise.nhn"
    params = dict(symbol=TICKER, timeframe="day", count=40, requestType=0)
    xml = request("네이버 금융 일봉", url, params)
    if re.search(br"encoding\s*=\s*[\x22\x27]euc-kr[\x22\x27]", xml[:128], re.IGNORECASE):
        xml = xml.decode("euc-kr")
    root = ET.fromstring(xml)
    rows = {}
    for item in root.findall(".//item"):
        raw_date, _, _, _, close, volume = item.attrib["data"].split("|")
        date = datetime.strptime(raw_date, "%Y%m%d").date().isoformat()
        if date <= today and int(close) > 0:
            rows[date] = (int(close), int(volume))
    if not rows:
        raise RuntimeError("일봉 종가를 가져오지 못했습니다")
    if today not in rows or rows[today][1] <= 0:
        return
    if len(rows) < 15:
        raise RuntimeError("기준가 계산에 필요한 일봉이 부족합니다")

    closes = [(date, close) for date, (close, _) in sorted(rows.items())]
    lines = [
        f"케이엔알시스템 ({TICKER}) · 다음 거래일 종가 기준",
        f"{today} 마감 종가 {rows[today][0]:,}원",
    ]
    for days, percent, date, close, threshold in next_session_thresholds(closes):
        amount = f"{threshold:,.2f}".rstrip("0").rstrip(".")
        lines.append(f"{days}거래일 전 종가 +{percent}% → {amount}원 이상")
        lines.append(f"기준 종가 {date} · {close:,}원")
    lines.extend(["가격 조건 참고값 · 실제 지정은 KRX 공시 확인",
                  "https://finance.naver.com/item/main.naver?code=" + TICKER])
    send(config, "\n".join(lines))
    with db:
        db.execute("INSERT INTO seen VALUES ('장 마감 기준가', ?)", (today,))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-telegram", action="store_true")
    args = parser.parse_args()
    names = ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]
    if not args.test_telegram:
        names.append("DART_API_KEY")
    missing = [name for name in names if not os.environ.get(name)]
    if missing:
        sys.exit("환경 변수 필요: " + ", ".join(missing))
    config = {name: os.environ[name] for name in names}
    if args.test_telegram:
        send(config, "케이엔알시스템 뉴스·공시 알림 연결 테스트")
        return 0

    state = Path(os.environ.get("KNR_STATE_DIR", Path(__file__).resolve().parent))
    state.mkdir(parents=True, exist_ok=True)
    with (state / "monitor.lock").open("a") as lock:
        import fcntl
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        db = sqlite3.connect(state / "monitor.sqlite3")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS seen (source TEXT, id TEXT, PRIMARY KEY(source, id));
        """)
        sources = {(TICKER, "공식 홈페이지 뉴스"): company_news_items}
        retry = NewsRetry()
        for ticker, (_, query) in STOCKS.items():
            sources[ticker, "공시"] = partial(dart_items, db, config["DART_API_KEY"], ticker)
            sources[ticker, "뉴스"] = partial(news_items, ticker, query, retry)
        failed = False
        for (ticker, source), fetch in sources.items():
            try:
                items = fetch()
                sent = deliver(db, config, ticker, source, items)
                print(f"{ticker} {source}: 조회 {len(items)}건, 발송 {sent}건")
            except Exception as exc:
                detail = str(exc) if type(exc) is RuntimeError else type(exc).__name__
                print(f"{ticker} {source} 조회·발송 오류: {detail}", file=sys.stderr)
                failed = True
        try:
            send_close_thresholds(db, config, datetime.now(KST))
        except Exception as exc:
            detail = str(exc) if type(exc) is RuntimeError else type(exc).__name__
            print(f"장 마감 기준가 조회·발송 오류: {detail}", file=sys.stderr)
            failed = True
        db.close()
        return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as error:
        sys.exit(str(error))
