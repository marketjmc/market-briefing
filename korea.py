"""Naver market-wide investor figures and industry breadth."""
import json
import logging
import math
from datetime import datetime, timezone

TREND = "https://m.stock.naver.com/api/index/{}/trend"
INDUSTRY = "https://finance.naver.com/market/stock/kr/industry"


def korean_market(get, exchange_state, licensed):
    result = {"flows": [], "sectors": {"ok": False, "url": INDUSTRY}}
    if not licensed:
        result["reason"] = "공개 사용 권한 미확인"
        return result
    try:
        expected, _, _ = exchange_state("XKRX")
    except Exception as error:
        logging.error("한국 거래소 일정: %s", error)
        return result
    for code, label in (("KOSPI", "코스피"), ("KOSDAQ", "코스닥")):
        row = {"name": label, "url": f"https://m.stock.naver.com/domestic/index/{code}", "ok": False}
        try:
            data = json.loads(get(TREND.format(code)))
            day = datetime.strptime(data["bizdate"], "%Y%m%d").date()
            row["date"] = day.isoformat()
            if day != expected:
                raise ValueError(f"{expected} 마감 기준 수급 미확인")
            values = {key: int(data[field].replace(",", ""))
                      for key, field in (("외국인", "foreignValue"), ("기관", "institutionalValue"),
                                         ("개인", "personalValue"))}
            row.update(ok=True, values=values)
        except Exception as error:
            logging.error("%s 수급: %s", label, error)
        result["flows"].append(row)
    try:
        data = json.loads(get("https://m.stock.naver.com/api/stocks/industry?page=1&pageSize=100"))
        groups = data["groups"]
        if len(groups) != data["totalCount"]:
            raise ValueError("업종 목록 일부 누락")
        ranked = sorted(
            ({"name": item["name"], "change": float(item["changeRate"])} for item in groups),
            key=lambda item: item["change"],
        )
        if not all(math.isfinite(item["change"]) for item in ranked):
            raise ValueError("유효하지 않은 업종 등락률")
        result["sectors"].update(
            observed=datetime.now(timezone.utc).isoformat(),
            provider_closed=data.get("marketStatus") == "CLOSE",
            rows=[item for item in reversed(ranked) if item["change"] > 0][:3]
                 + [item for item in ranked if item["change"] < 0][:3],
        )
    except Exception as error:
        logging.error("한국 업종: %s", error)
    return result
