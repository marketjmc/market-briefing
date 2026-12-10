# 세계·한국 증시 브리핑

Python 수집기가 관측값과 출처를 날짜별 JSON으로 저장합니다. 정적 빌더가 최신 홈과 날짜별 HTML을 만들고, GitHub Actions가 GitHub Pages에 올립니다. 실행과 배포는 GitHub에서 이루어집니다.

## 설치와 배포

1. GitHub에서 `market-briefing` 저장소를 준비하고 이 프로젝트 파일을 기본 브랜치에 올립니다. 공개 저장소라면 GitHub Free의 표준 러너와 GitHub Pages가 무료입니다.
2. 저장소 **Settings → Pages → Build and deployment → Source**에서 **GitHub Actions**를 고릅니다. 조직 정책 또는 브랜치 보호가 Actions 봇의 날짜별 이력 커밋을 제한할 경우 관리자와 기본 브랜치 쓰기 정책을 확인합니다.
3. **Actions → Market briefing → Run workflow**에서 기본 브랜치를 선택합니다. `build`와 `deploy`가 성공하면 배포 작업의 `github-pages` 환경에 실제 URL이 표시됩니다. Android Chrome에서 열어 메뉴의 **홈 화면에 추가**로 바로가기를 만들 수 있습니다.

## 실행 및 운영

- 예약은 매일 한국 시간 **07:00 / 19:00**입니다. [워크플로](.github/workflows/briefing.yml)의 UTC `22:00` 및 `10:00` cron을 변경할 수 있습니다. 오전 07:00의 UTC 날짜는 전날입니다. 예약 시각은 실행 요청 시각이며 GitHub 대기열에서 지연되거나 드물게 누락될 수 있습니다.
- 같은 한국 날짜에는 마지막 실행본을 유지합니다. 날짜별 JSON은 `archive/`에 기록합니다. 빌드는 `_site/briefings/`에 날짜별 HTML과 JSON을 생성합니다.
- 일시적 네트워크 오류는 요청당 최대 두 번 재시도합니다. 서버가 `Retry-After`를 보내면 기다림을 적용하며 60초를 넘는 응답은 해당 실행에서 중단합니다. 개별 수집 실패를 격리하고, 전체 명령 실패는 워크플로가 한 번 더 실행합니다. Actions의 수집 로그 artifact는 14일간 남습니다. 배포 실패 시 Actions에서 재실행할 수 있습니다. 홈은 마지막 갱신 후 18시간부터 경고를 표시합니다.
- 배포판은 API 키가 필요 없습니다. 공급자를 교체할 때 키는 **Settings → Secrets and variables → Actions → Repository secrets**에 보관하고 필요한 단계의 환경 변수에만 주입합니다. 키를 URL, JSON, HTML 또는 로그에 쓰지 않습니다.

## 출처와 사용 범위

- 원·달러는 [ECB 공시 기준 환율](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)의 KRW/EUR과 USD/EUR로 계산합니다. 국내 서울외환시장 종가와 시각·값이 다를 수 있습니다. 미국 10년물은 [미국 재무부 일별 파 수익률](https://home.treasury.gov/resource-center/data-chart-center/interest-rates)입니다. 공공 출처의 관측일을 표시하며 원본에 시각 필드가 없으면 시각 확인 불가로 표시합니다.
- WTI와 브렌트유는 [미국 에너지정보청(EIA)의 일별 현물가](https://www.eia.gov/dnav/pet/pet_pri_spt_s1_d.htm)입니다. 수치는 선물 정산가와 다를 수 있습니다. [EIA 콘텐츠 이용 안내](https://www.eia.gov/about/copyrights_reuse.php)
- 경제 일정은 [미국 노동통계국](https://www.bls.gov/schedule/news_release/bls.ics)의 향후 14일 발표를 표시합니다. 뉴스는 유럽중앙은행·미국 경제분석국·연준·대한민국 정책브리핑의 RSS 제목과 링크, 게시일을 사용합니다. 기사 본문은 저장하지 않습니다.
- [Yahoo 이용약관](https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html)은 사전 허가 없는 자동 수집을 제한하고 [Yahoo Finance 안내](https://help.yahoo.com/kb/finance-for-web/SLN2310.html)는 재배포를 금지합니다. [네이버페이 증권 유의사항](https://finance.naver.com/rules.naver)도 게시 데이터의 무단 사용을 제한합니다. 기본 배포는 두 공급자의 시세·수급·업종 API를 호출하지 않습니다. 해당 값은 화면에 확인 불가로 표시됩니다.
- 두 공급자와 해당 거래소의 자동 수집 및 공개 재배포 권한을 확보한 경우에만 Actions 저장소 변수 `MARKET_QUOTES_LICENSED`를 `true`로 설정할 수 있습니다. 발급된 라이선스가 다른 인터페이스를 지정하면 `collect.py`의 공급자 함수와 `korea.py`를 그 인터페이스로 바꿉니다. 네이버 업종 응답에는 거래일과 시각이 없어 허가 모드에서도 날짜 미확인 참고 자료로만 표시합니다.
- 지수 검증은 거래소 캘린더의 최근 마감 세션과 비교합니다. 데이터가 해당 날짜와 맞지 않으면 이전 가격을 대신 노출하지 않습니다. 공식 경제 지표는 해당 원본의 최신 관측일을 항상 표시하고 4일을 넘는 값을 숨깁니다. 휴장일은 거래소 캘린더가 있는 지수에 표시합니다.
- 규칙 기반 요약은 확인된 지수 등락 분포로 작성합니다. 발표와 보도는 별도로 표시합니다. 보도 제목만으로 시장의 원인을 단정하거나 방향을 예측하지 않습니다. 현재 OpenAI API는 사용하지 않습니다. 요약 생성 방식을 바꾸려면 `collect.py`의 `summary`와 `build.py`의 `outlook`을 수정합니다.

## 로컬 검증

```sh
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
python collect.py
python build.py
python -m http.server 3000 --directory _site
```

`http://localhost:3000/`에서 확인합니다. 데이터가 없어도 `python build.py`는 빈 상태를 표시하는 페이지를 생성합니다. 기존 안내용 ChatGPT 알림은 이 저장소와 별도로 관리됩니다.
