"""Render static HTML and copy dated JSON for GitHub Pages."""
import argparse
import json
import shutil
from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
KST = ZoneInfo("Asia/Seoul")


def fmt_time(value):
    return datetime.fromisoformat(value).astimezone(KST).strftime("%Y-%m-%d %H:%M KST") if value else "시각 확인 불가"


def link(url, label):
    return f'<a href="{escape(url)}" rel="noopener noreferrer">{escape(label)}</a>'


def signed(value, places=2, suffix="%"):
    if value is None:
        return '<span class="muted">확인 불가</span>'
    tone = "up" if value > 0 else "down" if value < 0 else "flat"
    return f'<span class="{tone}">{value:+,.{places}f}{suffix}</span>'


def market_table(rows):
    body = []
    for row in rows:
        val = row.get("value")
        if val is None:
            last = row.get("latest_source_date")
            price = f'확인 불가<small>공급자 최근 날짜 {escape(last)}</small>' if last else "확인 불가"
            prev = "—"
            date = ""
        else:
            price = f'{val:,.2f}<small>{escape(row["unit"])}</small>'
            prev = "확인 불가"
            if row.get("previous") is not None:
                prev = f'{row["previous"]:,.2f}<small>{escape(row["previous_date"])}</small>'
            date = f'<small>{escape(row["date"])} · {escape(row["basis_type"])} {fmt_time(row["basis"])}</small>'
        body.append(f'<tr><th scope="row">{escape(row["name"])}<small>{link(row["url"], row["source"])}</small>'
                    f'<small>{escape(row["session"])}</small></th><td>{price}{date}'
                    f'<small>{escape(row["status"])}</small></td><td>{prev}</td>'
                    f'<td>{signed(row.get("change"))}</td></tr>')
    return ('<div class="table-wrap"><table><thead><tr><th scope="col">지표</th>'
            '<th scope="col">최신 관측</th><th scope="col">직전 관측</th><th scope="col">등락률</th>'
            '</tr></thead><tbody>' + "".join(body) + '</tbody></table></div>')


def bars(rows):
    valid = [row for row in rows if row.get("change") is not None]
    if not valid:
        return '<p>브리핑에 표시할 수 있는 지수 등락률이 없습니다. <a href="#market-data">지수별 제공처에서 확인</a></p>'
    bound = max(max(abs(row["change"]) for row in valid), 0.01)
    items = []
    for row in valid:
        change = row["change"]
        width = min(abs(change) / bound * 50, 50)
        left = 50 - width if change < 0 else 50
        tone = "down" if change < 0 else "up"
        items.append(f'<li><span>{escape(row["name"])}</span><span class="bar-track" aria-hidden="true">'
                     f'<i class="{tone}" style="left:{left:.2f}%;width:{width:.2f}%"></i>'
                     f'</span>{signed(change)}</li>')
    return '<ul class="bars">' + "".join(items) + '</ul>'


def korea_section(report):
    korea = report["korea"]
    rows = []
    for row in korea["flows"]:
        source = link(row["url"], "네이버페이 증권")
        vals = "".join(f'<td>{signed(value, 0, "")}</td>' for value in row.get("values", {}).values())
        if not row["ok"]:
            vals = '<td colspan="3">확인 불가</td>'
        rows.append(f'<tr><th scope="row">{escape(row["name"])}<small>{source}</small></th>'
                    f'<td>{escape(row.get("date", "—"))}</td>{vals}</tr>')
    flows = ("<h3>투자자별 순매수</h3><p>단위 억 원 · 수집 시점의 공급자 집계</p>"
             '<div class="table-wrap"><table><thead><tr><th>시장</th><th>자료 거래일</th>'
             '<th>외국인</th><th>기관</th><th>개인</th></tr></thead><tbody>'
             + ("".join(rows) or '<tr><td colspan="5">확인 불가</td></tr>') + '</tbody></table></div>')
    sector = korea["sectors"]
    sectors = "<p>마감 거래일 업종 등락 확인 불가</p>"
    if sector.get("rows"):
        sectors += (f'<details><summary>거래일 미확인 참고 자료</summary>'
                    f'<p>조회 {fmt_time(sector["observed"])} · 공급자가 수치의 거래일과 기준 시각을 '
                    '제공하지 않아 최신 등락으로 판단할 수 없습니다.</p>'
                    + bars(sector["rows"]) + '</details>')
    reason = f'<p>{escape(korea["reason"])}</p>' if korea.get("reason") else ""
    return (reason + flows + '<h3>주요 상승·하락 업종</h3>' + sectors +
            f'<p>{link(sector["url"], "네이버페이 증권 업종")}</p>')


def news_section(feeds):
    sections = []
    for feed in feeds:
        entries = [f'<li>{link(item["url"], item["title"])}<small>{escape(item["source"])} · '
                   f'{fmt_time(item["published"])}</small></li>' for item in feed["items"]]
        empty = "최근 기사 없음" if feed["ok"] else "수집 결과 확인 불가"
        sections.append(f'<h3>{escape(feed["name"])}</h3><ul class="articles">'
                        + ("".join(entries) or f'<li>{empty}</li>') + '</ul>')
    return "".join(sections)


def outlook(report):
    schedule = report["calendar"]
    items = "".join(f'<li>{escape(item["title"])}<small>{fmt_time(item["date"])}</small></li>'
                    for item in schedule["items"])
    schedule_empty = "14일 내 등록된 발표 없음" if schedule["ok"] else "발표 일정 확인 불가"
    next_event = ""
    if schedule["items"]:
        first = schedule["items"][0]
        next_event = (f'<p>가장 가까운 등록 발표는 {fmt_time(first["date"])} '
                      f'{escape(first["title"])}입니다.</p>')
    return ('<h3>등락 배경</h3><p>가격과 뉴스 제목만으로 등락 원인을 확인할 수 없습니다. '
            '관련 보도와 연준 발표는 기사 링크에서 확인할 수 있습니다.</p>'
            '<h3>다음 거래일 관전 항목</h3><p>원·달러 환율, 미국 10년물 금리, 반도체 지수와 '
            '한국 외국인·기관 수급의 방향을 확인합니다.</p>' + next_event +
            f'<h3>향후 14일 미국 고용·물가 등 발표 일정</h3><ul class="articles">'
            f'{items or f"<li>{schedule_empty}</li>"}</ul><p>{link(schedule["url"], "미국 노동통계국 공식 일정")}</p>')


def render(report, dates, latest):
    prefix = "" if latest else "../"
    archive_links = "".join(f'<li><a href="{prefix}briefings/{day}.html">{day}</a></li>' for day in dates)
    if latest:
        home = ""
    else:
        home = '<a class="button" href="../">최신 브리핑</a>'
    body = "<p>아직 생성된 브리핑이 없습니다.</p>"
    header = ""
    if report:
        header = (f'<p class="dateline">브리핑 <time datetime="{report["date"]}">{report["date"]}</time>'
                  f'<span>업데이트 {fmt_time(report["updated"])}</span></p>')
        if latest:
            header += (f'<p id="freshness" class="notice" data-updated="{escape(report["updated"])}" hidden>'
                       '최근 업데이트가 18시간 이상 지났습니다. 위 업데이트 시간을 확인하세요.</p>')
        else:
            header += '<p class="notice">보관된 브리핑입니다.</p>'
        if report["missing"]:
            header += f'<p class="notice">시세 {report["missing"]}개 확인 불가</p>'
        summary = "".join(f"<li>{escape(line)}</li>" for line in report["summary"])
        indices = [row for region, rows in report["markets"].items() if region != "경제 지표" for row in rows]
        options = "".join(f'<option value="{escape(row["symbol"])}">{escape(row["name"])}</option>'
                          for row in indices if row["history"])
        trends = {row["symbol"]: row["history"] for row in indices if row["history"]}
        encoded = json.dumps(trends, ensure_ascii=False).replace("<", "\\u003c")
        charts = f'''<h3>최근 5·30거래일 추세</h3>
<label for="trend-index">지수 선택</label><select id="trend-index">{options}</select>
<div class="trend-grid">
<figure><figcaption>최근 5거래일</figcaption><canvas id="trend5" role="img"></canvas><p id="trend5-label"></p></figure>
<figure><figcaption>최근 30거래일</figcaption><canvas id="trend30" role="img"></canvas><p id="trend30-label"></p></figure>
</div><script type="application/json" id="trend-data">{encoded}</script>'''
        tables = "".join(f'<h3>{escape(region)}</h3>{market_table(rows)}'
                         + (korea_section(report) if region == "한국" else "")
                         for region, rows in report["markets"].items())
        body = f'''<section class="summary" aria-labelledby="summary"><h2 id="summary">핵심 요약</h2>
<ul>{summary}</ul></section>
<section><h2>주요 지수 등락률</h2>{bars(indices)}{charts}</section>
<section id="market-data"><h2>시장별 확인 데이터</h2>
<p>주요 주가지수는 최근 마감값입니다. 경제 지표는 공급자의 일별 관측값이며 장중 갱신될 수 있습니다.
WTI와 브렌트유는 EIA 현물가입니다. 원·달러는 ECB의 유로 기준 원화·달러 환율로 계산한 교차환율입니다. 금리 등락률은 직전 수익률 대비 상대 변화입니다. 시각은 한국 기준입니다.</p>
{tables}</section>
<section><h2>뉴스와 공식 발표</h2>{news_section(report["news"])}</section>
<section><h2>시장 해석과 발표 일정</h2>{outlook(report)}</section>'''
    return f'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="theme-color" content="#10243c"><title>세계·한국 증시 브리핑</title>
<link rel="stylesheet" href="{prefix}style.css"><link rel="manifest" href="{prefix}manifest.webmanifest">
<link rel="icon" href="{prefix}icon-192.png"><script defer src="{prefix}app.js"></script></head>
<body id="top"><header class="masthead"><div class="frame"><h1>세계·한국 증시 브리핑</h1>{header}
<div class="actions">{home}<button id="refresh" type="button">새로고침</button><a class="button" href="#archive">지난 브리핑</a></div>
</div></header><main class="frame">{body}
<section id="archive"><h2>지난 브리핑</h2><ul class="dates">{archive_links or "<li>저장된 브리핑 없음</li>"}</ul></section>
</main><a class="top button" aria-label="맨 위로 이동" href="#top">맨 위 ↑</a></body></html>'''


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=ROOT / "_site")
    args = parser.parse_args()
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / "web", output, dirs_exist_ok=True)
    (output / ".nojekyll").touch()
    (output / "briefings").mkdir(exist_ok=True)
    reports = sorted((ROOT / "archive").glob("????-??-??.json"), reverse=True)
    dates = [path.stem for path in reports]
    latest = None
    for path in reports:
        report = json.loads(path.read_text(encoding="utf-8"))
        if latest is None:
            latest = report
        (output / "briefings" / f"{path.stem}.html").write_text(render(report, dates, False), encoding="utf-8")
        shutil.copyfile(path, output / "briefings" / path.name)
    (output / "index.html").write_text(render(latest, dates, True), encoding="utf-8")


if __name__ == "__main__":
    main()
