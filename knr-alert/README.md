# 케이엔알시스템 텔레그램 알림

케이엔알시스템(199430)의 Google 뉴스 RSS와 OpenDART 공시를 매일 10분 간격으로 조회합니다. 실행 시각은 매시 03·13·23·33·43·53분입니다. 주말에도 실행됩니다. GitHub의 예약 작업은 지연되거나 누락될 수 있습니다. Google 뉴스는 한국시간 기준 당일 발행 기사만 확인합니다. 공시는 최근 약 7일을 조회하며, 최초 정상 조회에서는 기존 항목을 기준으로 저장합니다. 이후 새 항목의 제목, 날짜와 기사 링크를 보냅니다.

## 무료 설정

1. GitHub에 새 **공개** 저장소를 만든 뒤 `knr-alert/monitor.py`와 `.github/workflows/knr-alert.yml`을 기본 브랜치에 추가합니다. 공개 저장소에서 표준 GitHub 제공 실행기의 사용은 무료입니다.
2. 텔레그램에서 [@BotFather](https://t.me/BotFather)의 `/newbot`으로 봇을 만든 후 해당 봇의 채팅에서 **시작**을 누릅니다. 개인 채팅에서 봇에게 메시지를 보낸 뒤 Telegram Bot API의 `getUpdates` 응답에서 `message.chat.id` 값을 확인합니다. 봇 토큰은 로컬에서 사용하고 저장소 파일이나 채팅에 올리지 마세요. [Telegram Bot API](https://core.telegram.org/bots/api#getupdates)
3. [OpenDART](https://opendart.fss.or.kr/)에서 인증키를 발급받습니다.
4. GitHub 저장소의 **Settings → Secrets and variables → Actions → New repository secret**에 아래 3개를 등록합니다.
5. **Actions → KNR news and filings → Run workflow**에서 **Send a Telegram test message**를 체크하고 실행합니다. 테스트 메시지가 수신되면 체크를 해제한 상태로 한 번 더 실행해 최초 기준을 저장합니다.

| Secret | 값 |
|---|---|
| `TELEGRAM_BOT_TOKEN` | BotFather가 발급한 봇 토큰 |
| `TELEGRAM_CHAT_ID` | 수신할 채팅 ID |
| `DART_API_KEY` | OpenDART 인증키 |

GitHub Actions 캐시로 발송 이력을 이어갑니다. 캐시가 삭제되면 다음 정상 조회에서 기준을 다시 저장합니다. 공개 저장소에 60일간 활동이 없으면 GitHub가 예약 워크플로를 비활성화할 수 있습니다. [GitHub 예약 실행 문서](https://docs.github.com/actions/using-workflows/events-that-trigger-workflows#schedule)
