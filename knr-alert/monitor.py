#!/usr/bin/env python3
"""Poll OpenDART and Naver News and send new items to Telegram."""
import argparse
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import html
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET
from zipfile import ZipFile, is_zipfile
from io import BytesIO
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
DART = "https://opendart.fss.or.kr/api/"
NAVER = "https://openapi.naver.com/v1/search/news.json"
TICKER = "199430"


def request(service, url, params=None, headers=None, body=None):
    if params:
        url += "?" + urlencode(params)
    try:
        with urlopen(Request(url, headers=headers or {}, data=body), timeout=20) as response:
            return response.read()
    except HTTPError as exc:
        raise RuntimeError(f"{service} HTTP {exc.code}") from None
    except (URLError, TimeoutError):
        raise RuntimeError(f"{service} 접속 실패") from None


def dart_items(db, key):
    params = {"crtfc_key": key}
    cached = db.execute("SELECT value FROM settings WHERE name='corp_code'").fetchone()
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
        corp_code = next(
            (row.findtext("corp_code") for row in root.findall("list")
             if (row.findtext("stock_code") or "").strip() == TICKER), None
        )
        if not corp_code:
            raise RuntimeError("OpenDART 기업 고유번호를 찾지 못했습니다")
        db.execute("INSERT INTO settings VALUES ('corp_code', ?)", (corp_code,))
        db.commit()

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


def news_items(client_id, secret):
    headers = {"X-Naver-Client-Id": client_id, "X-Naver-Client-Secret": secret}
    items = {}
    cutoff = datetime.now(KST) - timedelta(days=7)
    for query in ("케이엔알시스템", "KNR시스템"):
        for start in range(1, 1000, 100):
            params = dict(query=query, display=100, start=start, sort="date")
            data = json.loads(request("Naver", NAVER, params, headers))
            for row in data["items"]:
                published = parsedate_to_datetime(row["pubDate"]).astimezone(KST)
                if published < cutoff:
                    return_to_next_query = True
                    break
                url = row.get("originallink") or row["link"]
                parts = urlsplit(url)
                if parts.scheme not in ("http", "https") or not parts.netloc:
                    continue
                identity = urlunsplit(parts._replace(fragment=""))
                title = html.unescape(re.sub(r"</?b>", "", row["title"]))
                items[identity] = (title, published.strftime("%Y-%m-%d %H:%M KST"), url)
            else:
                return_to_next_query = start + len(data["items"]) > data["total"] or not data["items"]
            if return_to_next_query:
                break
    return items


def send(config, message):
    url = f"https://api.telegram.org/bot{config['TELEGRAM_BOT_TOKEN']}/sendMessage"
    payload = urlencode(dict(chat_id=config["TELEGRAM_CHAT_ID"], text=message)).encode()
    data = json.loads(request("Telegram", url, body=payload))
    if not data.get("ok"):
        raise RuntimeError("Telegram 발송 실패")


def deliver(db, config, source, items):
    initial = not db.execute("SELECT 1 FROM settings WHERE name=?", (source,)).fetchone()
    if initial:
        with db:
            db.executemany("INSERT INTO seen VALUES (?, ?)", ((source, key) for key in items))
            db.execute("INSERT INTO settings VALUES (?, 'ready')", (source,))
        return
    for key, (title, date, url) in sorted(items.items(), key=lambda item: item[1][1]):
        if db.execute("SELECT 1 FROM seen WHERE source=? AND id=?", (source, key)).fetchone():
            continue
        send(config, f"케이엔알시스템 ({TICKER}) · {source}\n{title[:500]}\n{date}\n{url}")
        with db:
            db.execute("INSERT INTO seen VALUES (?, ?)", (source, key))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--test-telegram", action="store_true")
    args = parser.parse_args()
    names = ["TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"]
    if not args.test_telegram:
        names.extend(["DART_API_KEY", "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET"])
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
        sources = {
            "공시": lambda: dart_items(db, config["DART_API_KEY"]),
            "뉴스": lambda: news_items(config["NAVER_CLIENT_ID"], config["NAVER_CLIENT_SECRET"]),
        }
        failed = False
        for source, fetch in sources.items():
            try:
                deliver(db, config, source, fetch())
            except Exception as exc:
                detail = str(exc) if type(exc) is RuntimeError else type(exc).__name__
                print(f"{source} 조회·발송 오류: {detail}", file=sys.stderr)
                failed = True
        db.close()
        return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except RuntimeError as error:
        sys.exit(str(error))
