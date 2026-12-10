# 식단 알림 자동 우회와 재시도 흐름·문구 정리 설계

- 작성: Architect 초안, Orchestrator 저장·검토
- 단계: Planned (짧은 설계, 계획 문서와 함께 커밋)
- 기준: `fix/nanet-auto-fallback`, base HEAD `1b31f0c`
- 승인: 2026-12-10 사용자 설계 승인

## 1. 배경과 근거

- E1: Firebase 로그에 따르면 2026-11-12와 11-17의 `post_daily_menu`가 Nanet 목록 URL에서 `ConnectTimeout`이 5회 연속 나며 실패했다. 걸린 시간은 약 2분이다.
- E2: 재시도 버튼으로 생성된 GitHub Actions 실행(11-17, 12-07, 12-09, 12-10)은 같은 URL에서 약 30초 만에 성공했다. Firebase(Cloud Run) egress에서만 연결이 막히는 것으로 보이며, 같은 호출 안에서 재시도해도 효과가 없다.
- E4: worker의 dispatch POST timeout `(0.5, 1.0)` 때문에 실제로 접수된 실행이 "불명"으로 오판정됐다(11-17, 12-10).
- E5: `_REJECTED_DISPATCH_CODES`가 비어 있어서 버튼 복원 경로에 도달할 수 없다.
- E6: 접수 후 GitHub 실행이 실패해도 채널에는 표시되지 않는다. 알림은 관리자 웹훅으로만 간다.
- E7: handoff 저장이 실패해도 누른 사람에게 아무 반응이 없다.
- 사용자 지적: 실패·재시도 문구가 어색하다. 예외 원문과 긴 URL이 노출되고, 버튼이 사라진 뒤에도 버튼 안내 줄이 남는다.

## 2. 목적과 범위

- 목적
  - Firebase에서 Nanet 연결이 막히는 날에도 사람이 버튼을 누르지 않아도 되게 한다. 같은 날 성공하던 GitHub Actions로 자동 우회한다.
  - 재시도 흐름의 오판정과 무반응을 고친다.
  - 알림 문구를 쉬운 말로 바꾼다.
- 하지 않는 것
  - 새 인프라나 추가 비용은 만들지 않는다.
  - GitHub 실행 결과로 원래 메시지를 갱신하지 않는다(D2).
  - 배포는 이번 범위에 넣지 않는다.
- 불변 조건
  - 게시 전 실패가 확인된 경우에만 자동 우회와 재시도 버튼을 허용한다.
  - Firestore CAS 중복 방지를 유지한다.
  - 자동 우회는 Firestore를 쓰지 않는다.

## 3. Approaches (결정 기록)

| ID | 방식 | 결과 |
|---|---|---|
| A | Firebase가 먼저 수집하고, 연결 실패가 확인되면 GitHub workflow_dispatch로 자동 우회 | **선택** (사용자: "추천대로") |
| B | 매일 실행을 GitHub Actions로 옮기고 Firebase는 dispatch만 담당 | 제외: 매일 GitHub에 의존하고 변경 범위가 크다 |
| C | 고정 egress IP(Cloud NAT) | 제외: 비용이 들고 효과가 보장되지 않는다 |
| - | GitHub schedule cron | 제외: 정각 실행이 수십 분씩 지연된다 |

사용자 결정은 다음과 같다.

- D1 = A
- 재시도 보완 ①~④는 제안대로 한다.
- D2 = 원래 메시지를 갱신하지 않는다.
- 문구 정리를 범위에 포함한다.
- 공개 저장소라서 GitHub Actions 비용은 없다.

## 4. 자동 우회 흐름

- Firebase 전용 수집 설정은 `Settings(timeout=(5.0, 30.0), max_connect_failures=2)`이다. 응답을 전혀 받지 못한 연결 실패(`requests.ConnectionError`, `ConnectTimeout` 포함, `ReadTimeout` 제외)가 2회 연속 나면 즉시 `CollectionError`를 낸다. 약 15초 걸린다. GitHub 쪽 CLI 설정(`max_connect_failures=None`)은 바꾸지 않는다.
- 우회 조건(`connection_pre_send_failure`)은 `confirmed_pre_send_failure`이면서 근본 원인이 `failure.kind == "connection"`인 `CollectionError`인 경우다. causes가 전부 그런 `MenuParseError`인 경우도 포함한다. 파싱 실패, 5xx, 429, 게시 후 실패는 기존 버튼 알림을 그대로 쓴다.
- `GITHUB_ACTIONS_TOKEN`이 없으면 우회하지 않고 기존 동작을 유지한다.
- 우회 dispatch의 결과별 처리는 다음과 같다.

| 결과 | 처리 |
|---|---|
| accepted | 채널에 게시하지 않고 warning 로그만 남긴다. 함수는 raise하지 않는다. GitHub 실행이 실패하면 GitHub 쪽에서 새 알림을 올린다 |
| not_created | 버튼이 있는 실패 알림과 note "자동 재시도를 시작하지 못했습니다."를 보내고 raise한다 |
| config | 버튼이 없는 알림과 note "자동 재시도 설정에 문제가 있어 관리자 확인이 필요합니다."를 보내고 raise한다 |
| unknown | 버튼이 없는 알림과 확인 불가 note를 보내고 raise한다 |

## 5. dispatch 판정 (우회와 worker 공통 `_dispatch_workflow`)

- POST timeout은 `(3.05, 10)`, `allow_redirects=False`다.

| GitHub 응답 | 판정 |
|---|---|
| 200/204 | accepted |
| `ConnectTimeout`(요청 미전송), 429 | not_created |
| 3xx, 429를 뺀 4xx(401/403/404/422 등) | config |
| `ReadTimeout`, 그 밖의 예외, 5xx | 실행 조회 후 결정: 발견하면 accepted, 발견하지 못하거나 조회에 실패하면 unknown |

- 조회 요청은 `GET .../actions/workflows/daily-menu.yml/runs?event=workflow_dispatch&created=>=<POST 직전 시각 - 5s, UTC ISO>&per_page=5`이고, 헤더는 POST와 같다.
- 조회는 2초 기다린 뒤 최대 3회, 3초 간격으로 한다. 각 요청 timeout은 `(2, 3)`이다.
- worker 기준 최악 소요는 약 43초이며, 함수 timeout 60초 안에 든다.
- worker의 판정별 처리는 다음과 같다.
  - not_created: `make_retryable(dispatch_status_code=code|None, reason=...)`, 버튼 복원, `_REJECTED`
  - config: `dispatching→blocked`(`dispatch_config_error`), `_BLOCKED`
  - accepted: `_ACCEPTED`
  - unknown: `_UNKNOWN`
- `retry_store.make_retryable`은 `dispatch_status_code: int | None`과 `reason` 인자를 받는다. 200/204는 계속 금지한다. 저장 필드는 바뀌지 않는다.

## 6. 그 밖의 보완

- `__main__`(GitHub 실행)에서 실패하고 `SLACK_BOT_TOKEN`과 `SLACK_CHANNEL_ID`가 있으면 `post_message_to_slack`으로 채널 알림을 올린다.
  - 실행 기록 링크를 포함한다.
  - 게시 전 실패가 확인된 경우에만 `retry_date` 버튼을 붙인다.
  - 웹훅 알림은 유지한다.
  - dry-run에서는 알림을 보내지 않는다.
- `retry_daily_menu`는 누른 사람에게만 보이는 안내를 `response_url`로 보낸다.
  - 허용하는 `response_url`은 host가 `hooks.slack.com`인 https뿐이다.
  - 진입부터 2.5초 예산을 지킨다. timeout은 `min((0.5, 0.8), 남은 시간)`으로 잡고, 남은 시간이 0.3초 미만이면 보내지 않는다.
  - ACK는 항상 빈 200을 반환한다.
  - 안내 문구

    | 경우 | 문구 |
    |---|---|
    | 저장 실패 또는 예외 | "요청을 저장하지 못했습니다. 잠시 후 다시 눌러 주세요." |
    | duplicate | "이미 다시 보내는 중입니다. 잠시만 기다려 주세요." |
    | stale | "지난 버튼입니다. 메시지의 최신 버튼을 눌러 주세요." |
    | blocked | "이 알림은 더 이상 다시 보낼 수 없습니다. 관리자에게 알려 주세요." |

- `_message_with_status`는 버튼을 지울 때 버튼 안내 context도 함께 지운다. 대상은 `block_id="nanet_retry_hint"`이거나 기존 안내 문구와 일치하는 context이며, 이미 채널에 있는 예전 알림에도 적용된다.

## 7. 문구

- 기술 정보(예외 이름, host, 시도 횟수)는 맨 아래 한 줄로 둔다.
- URL은 host로 바꾸고 150자로 자른다. 전체 오류는 로그에 남긴다.
- 날짜는 `M월 D일(요일)` 형식으로 쓴다.
- 문체는 합니다체로 통일한다.

| 위치 | 새 문구 |
|---|---|
| 제목 | ⚠️ 12월 10일(수) 식단 알림을 보내지 못했습니다 |
| 본문 | 원인 한 줄(아래 목록) |
| 버튼 | 다시 보내기 |
| 버튼 안내 | 다시 보내기를 누르면 식단을 다시 가져와 이 채널에 올립니다. |
| 기술 줄 | 기술 정보: ConnectTimeout · www.nanet.go.kr · 2회 시도 |
| 진행 중 | 다시 보내는 중입니다… |
| 접수 | 다시 보내기를 시작했습니다. 1~2분 안에 식단이 올라오고, 실패하면 새 알림으로 알려 드립니다. |
| 확인 불가 | 요청 결과를 확인하지 못해 중복 게시를 막으려고 버튼을 잠갔습니다. 몇 분 안에 식단이 올라오지 않으면 관리자에게 알려 주세요. |
| 설정 문제 | 봇 설정 문제로 다시 보내지 못했습니다. 관리자 확인이 필요합니다. |
| 거절(버튼 복원) | 다시 보내기 요청이 처리되지 않았습니다. 잠시 후 다시 눌러 주세요. |
| 일부만 게시 | 식단 메시지 3개 중 1개만 올라갔습니다. 중복 게시를 막기 위해 다시 보내기 버튼은 없습니다. 채널을 확인한 뒤 관리자에게 알려 주세요. (단계·위치·ts는 기술 줄로 이동) |
| 결과 불명 | Slack 전송 결과를 확인하지 못했습니다. |
| 자동 우회: 실행 안 됨 | 자동 재시도를 시작하지 못했습니다. (+ 버튼) |
| 자동 우회: 설정 오류 | 자동 재시도 설정에 문제가 있어 관리자 확인이 필요합니다. |
| 자동 우회: 확인 불가 | 자동으로 다시 보내기를 요청했지만 시작됐는지 확인하지 못했습니다. 중복 게시를 막기 위해 버튼은 없습니다. 몇 분 안에 식단이 올라오지 않으면 관리자에게 알려 주세요. |
| 웹훅 버튼 | GitHub에서 다시 실행 / 실행 화면에서 dry_run 체크를 해제한 뒤 실행하세요. |
| 실행 로그 링크 | 실행 기록 보기 |

원인 한 줄(`describe_failure(error) -> (summary, detail)`)은 다음과 같다.

| 원인 | 문구 |
|---|---|
| 연결 실패 | 국회도서관 사이트에 연결하지 못했습니다. |
| 5xx/429 | 국회도서관 사이트가 응답하지 않았습니다. |
| 공지·PDF 수신 실패 | 국회도서관 사이트에서 식단 공지를 가져오지 못했습니다. |
| 식단 미발견 | 오늘 식단을 공지에서 찾지 못했습니다. |
| 환경변수 누락 | 봇 설정에 문제가 있습니다. 관리자 확인이 필요합니다. |
| Slack 게시 오류 | Slack에 식단을 올리는 중 문제가 생겼습니다. |
| 기타 | 알 수 없는 오류로 식단을 보내지 못했습니다. |

## 8. 파일 범위

| 파일 | 변경 여부와 내용 |
|---|---|
| `src/nanet_menu/config.py` | 변경: `Settings.max_connect_failures: int \| None = None` |
| `src/nanet_menu/collector.py` | 변경: 연속 연결 실패 조기 중단. 성공하면 카운트 초기화 |
| `src/nanet_menu/app.py` | 변경: `run(..., settings=None)`을 `NanetCollector(settings)`에 전달. 게시 로직과 `DeliveryFailure` 의미는 불변 |
| `src/nanet_menu/errors.py` | 변경: `connection_pre_send_failure` |
| `src/nanet_menu/formatter.py` | 변경: `describe_failure`, 문구 교체, hint `block_id`, 날짜 형식, note 인자 |
| `src/nanet_menu/firebase_function.py` | 변경: `_dispatch_workflow`, 자동 우회, worker 매핑, ephemeral, 상태 문구, `post_daily_menu` secrets에 `GITHUB_ACTIONS_TOKEN` 추가 |
| `src/nanet_menu/retry_store.py` | 변경: `make_retryable` 인자만. 저장 형식은 불변 |
| `src/nanet_menu/__main__.py` | 변경: 채널 봇 알림, 새 문구 |
| `README.md` | 변경: 자동 우회, 토큰 secret 연결, 알림 의미 |
| `tests/test_collector.py`, `test_app.py`, `test_firebase_function.py`, `test_formatter.py`, `test_main.py`, `test_retry_store.py` | 변경 |
| `src/nanet_menu/slack.py` | 변경 없음: 기존 post/update를 재사용한다 |
| `.github/workflows/daily-menu.yml` | 변경 없음: inputs와 env가 이미 충분하다 |
| `tests/test_retry_store_emulator.py`, `tests/test_slack.py` | 변경 없음: 대상 코드와 저장 형식이 그대로다. 회귀 확인으로 실행만 한다 |
| pdf_parser, image_search, date_range, models | 변경 없음: 관련 없다 |

## 9. 검증

- V1: `pytest`(기본 마커 제외)
- V2: `ruff check .`, `ruff format --check .`
- V3: Firestore emulator 테스트(환경이 있을 때)
- V4: formatter 출력의 Block Kit 구조 확인(테스트 출력)
- V5: 배포 후 실제 동작 관찰. 범위 밖이며 사용자 결정이 필요하다.

영역별로 확인할 내용은 다음과 같다.

- collector: N회 중단, `ReadTimeout`과 5xx는 미집계, None이면 기존 5회
- app: settings 전달
- errors/formatter: 판정 매트릭스, 원인별 summary, URL 제거, 150자 제한, 날짜, hint `block_id`, 일부 게시, 웹훅 문구, `validate_retry_message` 통과
- firebase fallback: 우회 조건, accepted면 무게시·무raise, 결과별 note와 버튼 유무, 토큰이 없으면 기존 동작, Firestore 미호출
- dispatch 분류: 표의 각 행과 timeout 값
- worker: 판정별 store 호출, 문구, 버튼 복원, hint 제거
- ephemeral: 경우별 문구, host 제한, 예산, 실패해도 빈 200
- `__main__`: 버튼 유무, 토큰이 없으면 생략, dry-run이면 알림 없음
- `retry_store`: `make_retryable(None, reason)` 허용, 200/204 거부

## 10. 위험

| ID | 위험 | 대응 또는 영향 |
|---|---|---|
| R1 | GitHub 쪽 연결도 막힐 수 있다 | 버튼 알림으로 완화한다 |
| R2 | 실행 조회가 다른 실행을 보고 accepted로 오판할 수 있다 | 중복은 없고 버튼만 잠긴다 |
| R3 | 정상인 날 일시적 끊김으로 우회될 수 있다 | 1~2분 지연만 생긴다 |
| R4 | Slack 3초 ACK 예산 | 2.5초 상한을 둔다 |
| R5 | `GITHUB_ACTIONS_TOKEN`의 runs 조회 권한이 확인되지 않았다 | 401/403이면 unknown으로 처리해 안전하다 |
| R6 | 배포할 때 `post_daily_menu`에 secret을 바인딩해야 한다 | 바인딩하지 않으면 기존 동작이라 안전하다 |
| R7 | Cloud Scheduler가 at-least-once로 호출한다 | 기존 위험이며 이번 변경으로 커지지 않는다 |
| R8 | 예전 알림의 text fallback 줄은 남는다 | 경미하다 |

## 11. 작성자 판단

| ID | 판단 |
|---|---|
| J1 | 연결 계열만 우회한다 |
| J2 | Firebase만 connect 5초, 연속 2회에서 중단한다 |
| J3 | 우회 결과별 처리는 4절 표를 따르고, accepted면 알림을 보내지 않는다 |
| J4 | POST `(3.05, 10)`, 조회 방법과 수치, 발견하지 못하면 unknown |
| J5 | not_created는 `ConnectTimeout`과 429뿐이다 |
| J6 | GitHub 실패는 채널 봇 알림으로 알리고 웹훅은 유지한다 |
| J7 | ephemeral 2.5초 예산, `hooks.slack.com`만 허용한다 |
| J8 | 문구 톤과 형식 |
| J9 | 기술 정보는 한 줄로 두고 URL은 host로 바꾼다 |
| J10 | 버튼을 지울 때 hint도 지운다 |
| J11 | 우회가 accepted면 raise하지 않는다 |
| J12 | 토큰이 없으면 우회하지 않는다 |
| J13 | `run(settings=)`로 전달한다 |
| J14 | 새 reason 값(`dispatch_not_sent`, `dispatch_rate_limited`, `dispatch_config_error`)은 기존 identifier 필드의 값일 뿐 저장 형식 변경이 아니다. Orchestrator 확인: A2에 해당하지 않는다 |
| J15 | duplicate, stale, blocked ephemeral 안내를 포함한다 |
| J16 | 문서 파일명 |
