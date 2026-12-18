from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from email.utils import format_datetime
from io import BytesIO, StringIO
import json
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import monitor


def error(code, retry_after=None):
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return HTTPError(monitor.GOOGLE_NEWS, code, "unavailable", headers, None)


class NewsRetryTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.enterContext(patch.object(monitor, "monotonic", side_effect=lambda: self.now))
        self.retry = monitor.NewsRetry()
        self.open = self.enterContext(patch.object(monitor, "urlopen"))
        self.sleep = self.enterContext(patch.object(monitor, "sleep", side_effect=self.advance_clock))
        self.enterContext(redirect_stderr(StringIO()))

    def advance_clock(self, seconds):
        self.now += seconds

    def fetch(self):
        return monitor.news_items_for_query('"SKC"', self.retry)

    def test_transient_errors_recover(self):
        self.open.side_effect = [
            error(429, "invalid"), error(503), BytesIO(b"<rss><channel/></rss>")
        ]
        self.assertEqual(self.fetch(), {})
        self.assertEqual(self.sleep.call_args_list, [call(2), call(4)])
        self.assertEqual(self.open.call_count, 3)

    def test_retry_after_seconds_and_http_date(self):
        self.open.side_effect = [
            error(429, "9"), error(503, "Thu, 17 Dec 2026 13:00:12 GMT"),
            BytesIO(b"<rss><channel/></rss>"),
        ]
        with patch.object(monitor, "datetime") as clock:
            clock.now.return_value = datetime(2026, 12, 17, 13, tzinfo=timezone.utc)
            self.fetch()
        self.assertEqual(self.sleep.call_args_list, [call(9), call(12)])

    def test_exhaustion_reports_failure_and_next_query_observes_cooldown(self):
        self.open.side_effect = [
            error(429), error(429), error(429, "10"), BytesIO(b"<rss><channel/></rss>")
        ]
        with self.assertRaisesRegex(RuntimeError, "HTTP 429"):
            self.fetch()
        self.assertEqual(self.open.call_count, 3)
        monitor.news_items_for_query('"에스케이씨"', self.retry)
        self.assertEqual(self.sleep.call_args_list, [call(2), call(4), call(10)])

    def test_cumulative_wait_is_bounded(self):
        self.open.side_effect = [error(429, "45"), error(503, "20")]
        with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
            self.fetch()
        with self.assertRaisesRegex(RuntimeError, "시간 한도"):
            self.fetch()
        self.sleep.assert_called_once_with(45)
        self.assertEqual(self.open.call_count, 2)

    def test_no_retry_for_permanent_errors_or_telegram(self):
        self.open.side_effect = [error(403), error(429)]
        with self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            self.fetch()
        with self.assertRaisesRegex(RuntimeError, "Telegram HTTP 429"):
            monitor.request("Telegram", "https://example.invalid", body=b"test")
        self.assertEqual(self.open.call_count, 2)
        self.sleep.assert_not_called()

    def mock_workflow(self):
        state = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(
            os.environ, KNR_STATE_DIR=state, DART_API_KEY="test",
            TELEGRAM_BOT_TOKEN="test", TELEGRAM_CHAT_ID="test",
        ))
        self.enterContext(patch("sys.argv", ["monitor.py"]))
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.object(monitor, "company_news_items", return_value={}))
        self.filings = self.enterContext(patch.object(monitor, "dart_items", return_value={}))
        self.enterContext(patch.object(monitor, "send_close_thresholds"))
        self.enterContext(patch.object(monitor, "article_body", return_value=""))
        self.send = self.enterContext(patch.object(monitor, "send"))

    def test_long_cooldown_does_not_block_filings(self):
        self.mock_workflow()
        def feed(request, timeout):
            if request.full_url.startswith(monitor.NAVER_STOCK_NEWS):
                raise error(503)
            raise error(429, "3600")

        self.open.side_effect = feed
        self.assertEqual(monitor.main(), 1)
        self.assertEqual(self.filings.call_count, len(monitor.STOCKS))
        self.assertEqual(self.open.call_count, 1 + len(monitor.STOCKS))
        self.sleep.assert_not_called()
        self.send.assert_not_called()

    def test_network_time_counts_against_google_budget(self):
        def unavailable(request, timeout):
            self.advance_clock(30)
            raise error(503)

        self.open.side_effect = unavailable
        with self.assertRaisesRegex(RuntimeError, "HTTP 503"):
            self.fetch()
        with self.assertRaisesRegex(RuntimeError, "시간 한도"):
            self.fetch()
        self.assertEqual(self.open.call_count, 2)

    def test_naver_fallback_and_google_recovery_do_not_duplicate_news(self):
        self.mock_workflow()
        now = datetime(2026, 12, 17, 13, tzinfo=monitor.KST)
        title = "아이엘, 공급 계약 체결"
        row = {
            "titleFull": title, "datetime": "202612171251", "officeName": "테스트신문",
            "mobileNewsUrl": "https://n.news.naver.com/mnews/article/001/0000000001",
        }
        older = dict(row, titleFull="아이엘, 과거 뉴스", datetime="202612161251",
                     mobileNewsUrl="https://n.news.naver.com/mnews/article/001/0000000002")
        empty = b"<rss><channel/></rss>"
        article = (
            f"<rss><channel><item><title>{title} - 테스트신문</title>"
            "<link>https://news.google.com/rss/articles/example</link>"
            f"<pubDate>{format_datetime(now)}</pubDate></item></channel></rss>"
        ).encode()
        self.open.side_effect = lambda *args, **kwargs: BytesIO(empty)
        self.assertEqual(monitor.main(), 0)

        def blocked(request, timeout):
            if request.full_url.startswith(monitor.GOOGLE_NEWS):
                raise error(503, "3600")
            items = [row, older] if "/307180?" in request.full_url else []
            return BytesIO(json.dumps([{"items": items}]).encode())

        def recovered(request, timeout):
            query, = parse_qs(urlsplit(request.full_url).query)["q"]
            return BytesIO(article if '"아이엘"' in query else empty)

        with patch.object(monitor, "datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            self.open.side_effect = blocked
            self.assertEqual(monitor.main(), 0)
            self.assertEqual(monitor.main(), 0)
            self.open.side_effect = recovered
            self.assertEqual(monitor.main(), 0)
        self.send.assert_called_once()
        message = self.send.call_args.args[1]
        self.assertIn("아이엘 (307180) · 뉴스 · 네이버 증권", message)
        self.assertIn(row["mobileNewsUrl"], message)

    def test_recovery_and_repeat_run_send_one_alert(self):
        self.mock_workflow()
        empty = b"<rss><channel/></rss>"
        now = datetime(2026, 12, 17, 13, tzinfo=monitor.KST)
        article = (
            "<rss><channel><item><title>KNR시스템 뉴스</title>"
            "<link>https://example.invalid/article</link>"
            f"<pubDate>{format_datetime(now)}</pubDate></item></channel></rss>"
        ).encode()
        self.open.side_effect = lambda *args, **kwargs: BytesIO(empty)
        self.assertEqual(monitor.main(), 0)  # Initialize the deduplication database.
        with patch.object(monitor, "datetime") as clock:
            clock.now.return_value = now
            for _ in range(2):
                self.open.side_effect = [
                    error(429), BytesIO(article), BytesIO(article),
                    BytesIO(empty), BytesIO(empty), BytesIO(empty), BytesIO(empty),
                ]
                self.assertEqual(monitor.main(), 0)
        self.send.assert_called_once()
        self.assertIn("KNR시스템 뉴스", self.send.call_args.args[1])

    def test_il_news_filters_titles_and_sends_only_new_matches(self):
        self.mock_workflow()
        ticker = monitor.IL_TICKER
        now = datetime(2026, 12, 17, 13, tzinfo=monitor.KST)
        titles = {"historic": "아이엘사이언스, 사업 확대"}
        searches = []

        def feed(request, timeout):
            query, = parse_qs(urlsplit(request.full_url).query)["q"]
            searches.append(query)
            if '"아이엘"' not in query:
                return BytesIO(b"<rss><channel/></rss>")
            items = "".join(
                f"<item><title>{title}</title><link>https://example.invalid/{key}</link>"
                f"<pubDate>{format_datetime(now)}</pubDate></item>"
                for key, title in titles.items()
            )
            return BytesIO(f"<rss><channel>{items}</channel></rss>".encode())

        self.open.side_effect = feed
        with patch.object(monitor, "datetime") as clock:
            clock.now.return_value = now
            self.assertEqual(monitor.main(), 0)
            self.send.assert_not_called()
            self.assertIn('"아이엘" OR "아이엘사이언스" when:1d', searches)
            self.assertIn(ticker, [args.args[2] for args in self.filings.call_args_list])
            titles.update({
                "new": "아이엘이 공급 계약 체결",
                "different_company": "아이엘로보틱스, 공급 계약 체결",
                "publisher_only": "공급 계약 체결 - 아이엘",
            })
            self.assertEqual(monitor.main(), 0)
            self.assertEqual(monitor.main(), 0)
        self.send.assert_called_once()
        self.assertIn(f"아이엘 ({ticker}) · 뉴스", self.send.call_args.args[1])
        self.assertIn("호재 가능성", self.send.call_args.args[1])


if __name__ == "__main__":
    unittest.main()
