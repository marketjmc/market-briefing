"""Send a published briefing to Telegram without logging credentials."""
import json
import os
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode

def main():
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat = os.environ["TELEGRAM_CHAT_ID"]
    page = os.environ["PAGE_URL"].rstrip("/") + "/"
    if not token or not chat or not page.startswith("https://"):
        raise SystemExit("Telegram configuration missing")
    # Fetch the exact deployed home and discover the newest archive from its links.
    import re
    from urllib.parse import urljoin
    with urlopen(page + "?run=" + str(time.time_ns()), timeout=30) as response:
        home = response.read().decode("utf-8")
    match = re.search(r'href="(briefings/[0-9-]+\.html)"', home)
    if not match:
        raise SystemExit("Published archive not found")
    report_url = urljoin(page, match.group(1))
    with urlopen(report_url[:-5] + ".json", timeout=30) as response:
        report = json.load(response)
    lines = report.get("summary", [])[:5]
    message = "세계·한국 증시 브리핑\n" + report["updated"] + "\n" + "\n".join(lines) + "\n\n" + report_url
    def send(method, data):
        for attempt in range(3):
            try:
                req = Request("https://api.telegram.org/bot" + token + "/" + method, data=urlencode(data).encode())
                with urlopen(req, timeout=30) as response:
                    if json.load(response).get("ok"):
                        return
                raise SystemExit("Telegram rejected request")
            except HTTPError as error:
                if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                    raise SystemExit("Telegram HTTP error " + str(error.code)) from None
                time.sleep(min(60, int(error.headers.get("Retry-After", "5"))))
            except (URLError, TimeoutError):
                if attempt == 2:
                    raise SystemExit("Telegram network error") from None
                time.sleep(5)
    send("sendMessage", {"chat_id": chat, "text": message[:4000], "disable_web_page_preview": True})
    print("Telegram notification sent")

if __name__ == "__main__":
    main()
