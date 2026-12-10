# nanet-menu

국회도서관 식단표 PDF에서 오늘의 박물관식당 중식 메뉴를 수집하고,
NAVER API HUB 이미지 검색 결과와 함께 Slack에 게시·고정하는 Python 3.12 프로젝트입니다.
Firebase가 평일 오전 10시(`Asia/Seoul`)에 실행하며, 한국 공휴일에는 건너뜁니다.

## 로컬 실행

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m nanet_menu --dry-run
python -m nanet_menu --date YYYY-MM-DD --dry-run
```

기본 날짜는 서울 시간의 오늘입니다. `--dry-run`은 인증 정보 없이 메시지 텍스트를 확인합니다.
실제 게시에는 아래 환경변수를 설정하고 `python -m nanet_menu`를 실행합니다.

| 환경변수 | 용도 |
| --- | --- |
| `SLACK_BOT_TOKEN` | Slack Bot User OAuth Token |
| `SLACK_CHANNEL_ID` | 게시할 채널 ID |
| `NAVER_API_HUB_CLIENT_ID` | NAVER API HUB Client ID |
| `NAVER_API_HUB_CLIENT_SECRET` | NAVER API HUB Client Secret |
| `SLACK_ALERT_WEBHOOK_URL` | CLI·GitHub Actions 오류 알림용 Incoming Webhook URL (선택) |

NAVER Cloud Platform에서 NAVER API HUB 애플리케이션을 등록해 인증 정보를 발급받습니다.
이미지 검색에 실패하면 해당 메뉴는 이미지 없이 게시합니다.

## Slack 설정

1. Slack 앱에 Bot Token Scope `chat:write`, `pins:write`를 추가하고 워크스페이스에 설치합니다.
2. 봇을 게시할 채널에 초대하고 토큰과 채널 ID를 확인합니다.
3. **Socket Mode**를 끄고 **Interactivity & Shortcuts**를 켭니다.
4. 아래 재시도 함수 배포 후 **Request URL**에 `retry_daily_menu`의 HTTPS URL을 저장합니다.

## Firebase 배포

Firebase CLI 로그인과 Blaze 요금제가 필요합니다. 대상 프로젝트는 `nanet-menu`,
함수 리전은 `asia-northeast3`입니다. Firestore Native `(default)` 데이터베이스와
Firestore·Eventarc 관련 API, 이벤트 전달 권한, 함수 실행 계정의 Firestore 읽기·쓰기
권한(예: `roles/datastore.user`) 및 Secret 접근 권한을 준비합니다.

Firebase Secret Manager에 아래 값을 등록합니다. 같은 Secret은 여러 함수가 공유합니다.

| 함수 | 필요한 Secret |
| --- | --- |
| `post_daily_menu` | `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID`, `NAVER_API_HUB_CLIENT_ID`, `NAVER_API_HUB_CLIENT_SECRET`, `GITHUB_ACTIONS_TOKEN` |
| `retry_daily_menu` | `SLACK_SIGNING_SECRET`, `SLACK_CHANNEL_ID` |
| `process_retry_outbox` | `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID`, `GITHUB_ACTIONS_TOKEN` |

표의 각 Secret 이름으로 아래 명령을 반복합니다.

```bash
firebase functions:secrets:set SLACK_BOT_TOKEN --project nanet-menu
```

`SLACK_SIGNING_SECRET`은 Slack 앱의 **Basic Information → App Credentials → Signing Secret**에서 확인합니다.
`GITHUB_ACTIONS_TOKEN`은 이 저장소에 **Actions: Read and write** 권한을 가진
fine-grained personal access token입니다. 예약 함수의 자동 우회와 재시도 worker가
GitHub Actions를 실행할 때 사용합니다. 자동 우회를 적용하려면 배포할 때
`post_daily_menu`에 `GITHUB_ACTIONS_TOKEN`을 바인딩합니다. 바인딩하지 않으면 예약 함수는
기존 방식으로 실패를 알립니다. 접수 여부를 확인하는 Actions 실행 목록 조회에는 토큰의
**Actions: Read** 권한이 필요하며, 조회 권한이 없으면 이 확인 결과는 `unknown`입니다.

먼저 아래 GitHub Actions 설정을 마치고 `daily-menu.yml`을 기본 브랜치에 반영합니다.
재시도 함수와 worker를 배포한 뒤 Slack의 Request URL을 저장하고 예약 함수를 배포합니다.

```bash
firebase deploy --project nanet-menu --only functions:retry_daily_menu,functions:process_retry_outbox
# Slack Interactivity Request URL 설정 후 실행
firebase deploy --project nanet-menu --only functions:post_daily_menu
```

## GitHub Actions

[Daily menu](.github/workflows/daily-menu.yml)는 `workflow_dispatch` 수동 실행만 제공합니다.
**Actions → Daily menu → Run workflow**에서 날짜(`target_date`)를 선택할 수 있으며,
기본값은 dry-run입니다. 실제 게시하려면 dry-run을 끕니다.

실제 게시에는 저장소의 Actions Secrets에 `SLACK_BOT_TOKEN`, `SLACK_CHANNEL_ID`,
`NAVER_API_HUB_CLIENT_ID`, `NAVER_API_HUB_CLIENT_SECRET`을 등록합니다.
오류 알림에는 선택적으로 `SLACK_ALERT_WEBHOOK_URL`을 추가합니다.
`GITHUB_ACTIONS_TOKEN`은 Firebase Secret Manager에 등록합니다.

실제 게시 실행이 실패하면 `SLACK_BOT_TOKEN`과 `SLACK_CHANNEL_ID`로 Slack 채널에
실행 기록 링크가 포함된 알림을 먼저 보냅니다. 메뉴 게시 전 실패가 확인된 경우에만
**다시 보내기** 버튼이 표시됩니다. `SLACK_ALERT_WEBHOOK_URL`을 설정했다면 기존 웹훅
알림도 보냅니다. dry-run에는 실패 알림을 보내지 않습니다.

## 실패 시 재시도

### 예약 전송 자동 우회

Firebase 예약 전송에서는 `ConnectTimeout`처럼 응답을 받기 전 연결 실패가 2회 연속 발생하면
약 15초 만에 수집을 멈춥니다. 연결 실패나 재시도를 모두 소진한 읽기 타임아웃처럼 응답을 받지
못해 게시 전 실패가 확인되면 GitHub Actions에 같은 날짜의 게시를 요청합니다. 수집 실패 원인이
여러 개라면 모두 응답을 받지 못한 실패여야 합니다. 파싱 오류, HTTP 5xx·429, 게시 후 실패는
기존 실패 알림 규칙을 따릅니다.

| 자동 우회 결과 | 실패 알림 |
| --- | --- |
| `accepted` | GitHub가 요청을 접수했습니다. Firebase는 경고 로그만 남기며, 이후 GitHub 실행이 실패하면 해당 실행에서 알립니다. |
| `not_created` | **다시 보내기** 버튼과 함께 “자동 재시도를 시작하지 못했습니다.”라고 안내합니다. |
| `config` | “자동 재시도 설정에 문제가 있어 관리자 확인이 필요합니다.”라고 안내하며 버튼은 표시하지 않습니다. |
| `unknown` | 자동 요청이 시작됐는지 확인하지 못했다고 안내합니다. 중복 게시를 막기 위해 버튼은 표시하지 않으며, 몇 분 안에 식단이 올라오지 않으면 관리자에게 알리도록 안내합니다. |

### Slack에서 다시 보내기

자동 우회를 적용하지 않는 예약 전송에서 게시 전 준비 실패가 확인되면 Slack 채널에
**다시 보내기** 버튼을 게시합니다. 채널 구성원 누구나 실패한 날짜의 재전송을 요청할 수 있습니다.
요청 안내는 버튼을 누른 사람에게만 표시됩니다. Firestore 원자 선점으로 같은 실패 알림의
중복 요청을 막고, worker가 버튼을 공유 진행 상태로 바꾼 뒤 GitHub Actions를 실행합니다.
화면 갱신 전 버튼이 잠시 보여도 추가 실행 요청은 차단됩니다.

메뉴 게시 결과가 불명확하거나 일부 게시 또는 고정이 실패한 경우 버튼을 제공하지 않습니다.
관리자는 Slack 채널의 실제 게시와 함수 로그를 확인하고 필요한 부분을 수동으로 조치해야 합니다.

### 운영 범위와 제약

이번 변경의 범위에는 배포가 포함되지 않습니다. 예약 함수의 최소 인스턴스 1개 설정은
배포 후 적용되며 이에 따른 유휴 비용이 발생합니다.
Scheduler 자동 재시도는 없으며 플랫폼 429로 예약 실행이 유실될 가능성이 남습니다.
정확히 한 번 게시를 보장하지 않습니다.

Nanet GET은 최대 5회와 5, 10, 20, 30초 대기를 사용합니다. 연결·읽기 timeout은
CLI와 GitHub Actions에서 (10, 30)초, Firebase 예약 전송에서 (5, 30)초입니다.
첫 GET부터 후보 전체에 공유되는 180초 예산을 확인하고 남은 시간으로 대기와 timeout을
제한합니다. 이는 협력적 제한으로 파싱 및 요청 내부 동작을 강제 중단하지 않으므로 엄격한
wall-clock 종료를 보장하지 않습니다.

GitHub 접수 여부가 불명확한 타임아웃·오류는 자동 재시도하지 않습니다.
관리자가 Actions 실행 내역과 함수 로그를 확인해야 합니다.
실제 Slack cold/warm 환경에서의 3초 이내 ACK 응답은 아직 검증하지 않았습니다.

## 개발 확인

```bash
ruff check .
ruff format --check .
pytest
```

기본 `pytest`는 외부 사이트 통합 검사(`integration`)와 Firestore Emulator 검사
(`firestore_emulator`)를 제외합니다.
