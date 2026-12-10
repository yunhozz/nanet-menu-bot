# 식단 알림 자동 우회와 재시도 흐름·문구 정리 구현 계획

> **실행 담당:** Orchestrator가 작업마다 Implementer(Codex bridge, 작업별 allowedPaths) → 새 Tester → Orchestrator 수용·집중 커밋 순서로 조정한다. 모든 작업을 수용한 뒤 독립 Reviewer가 최종 전체 변경을 한 번 검토한다. 체크박스는 진행을 추적하는 용도일 뿐이며, 작업 하나가 집중 커밋 하나다.

- **목표:** 세 가지를 한다.
  - Firebase에서 Nanet 연결이 막히면 약 15초 안에 수집을 멈추고 GitHub Actions로 자동 우회한다.
  - 재시도 dispatch의 오판정과 무반응을 고친다.
  - 실패·재시도 문구를 쉬운 합니다체로 바꾼다.
- **구조:**
  - collector의 연속 연결 실패 조기 중단은 설정으로 켠다.
  - `errors.connection_pre_send_failure`가 우회 조건을 판정한다.
  - dispatch 판정은 `firebase_function._dispatch_workflow` 하나로 모으고, 예약 함수의 우회와 worker가 함께 쓴다.
  - 문구는 `formatter.describe_failure`와 실패 알림 formatter가 만든다.
- **기술:** Python, requests, Firebase Functions, pytest, responses/monkeypatch, Ruff. 새 의존성, 인프라, 저장 형식 변경은 없다.
- **승인 설계:** `docs/superpowers/specs/2026-12-10-nanet-auto-fallback-retry-ux-design.md` (SHA-256 `42f9b3013805ac6284762250d414ea489dfca4ab546c2d4def7be7989160e991`, 2026-12-10 사용자 "승인")
- **작성:** Planner 초안을 Orchestrator가 저장하고 검토했다.

## 전역 제약

- 작업 공간은 `/Users/ma-24-007/Desktop/workspace/nanet-menu-bot`, 브랜치 `fix/nanet-auto-fallback`, 기준 HEAD `1b31f0c`다.
- 하지 않는 일:
  - 배포
  - `.github/workflows/daily-menu.yml` 변경
  - Firestore 저장 형식(필드·스키마) 변경
  - 외부 서비스 실제 호출
- 변경하지 않는 파일: `src/nanet_menu/slack.py`, `tests/test_slack.py`, `tests/test_retry_store_emulator.py`, pdf_parser, image_search, date_range, models.
- GitHub CLI 경로(`__main__`)의 수집 설정은 그대로 둔다(`max_connect_failures=None`, 기존 5회).
- 자동 우회와 재시도 버튼은 게시 전 실패가 확인된 경우에만 허용한다. Firestore CAS 중복 방지는 유지하고, 자동 우회는 Firestore를 호출하지 않는다.
- 문구 규칙:
  - 설계 7절 표를 글자 그대로 쓴다.
  - 합니다체로 쓰고, 날짜는 `M월 D일(요일)`로 쓴다.
  - 기술 정보는 맨 아래 한 줄로 둔다. URL은 host로 바꾸고 150자로 자른다.
- 테스트에서는 HTTP, 시간(`time.sleep`, `time.monotonic`), 외부 서비스를 모의로 처리한다.
- 작업 경계에서 깨지는 기존 테스트는 그 작업의 allowedPaths 안에서 고친다.
- 작업별 Tester(task mode)는 그 작업의 관련 테스트 파일과 ruff만 실행한다. 전체 `pytest`는 최종 검증(V1)에서 실행한다(rev 2).

---

## T1: 연속 연결 실패 조기 중단과 우회 판정

**선행:** 계획 승인, 대상 브랜치·HEAD 확인

**목표:** 두 가지를 만든다.
- 설정으로 켜는 연속 연결 실패 조기 중단(설계 4절 첫 줄, 8절 config/collector/app)
- 우회 조건 판정 `connection_pre_send_failure`(4절 둘째 줄)

**파일(allowedPaths):**

| 파일 | 변경 여부 | 내용 |
|---|---|---|
| `src/nanet_menu/config.py` | 변경 | `Settings.max_connect_failures: int \| None = None` |
| `src/nanet_menu/collector.py` | 변경 | `NanetCollector._get` 조기 중단 |
| `src/nanet_menu/app.py` | 변경 | `run(target, *, dry_run, settings: Settings \| None = None)`가 `build_messages(target, collector=NanetCollector(settings), image_search=...)`를 호출한다. 게시 로직과 `DeliveryFailure` 의미는 바꾸지 않는다 |
| `src/nanet_menu/errors.py` | 변경 | `connection_pre_send_failure(error: Exception) -> bool` |
| `tests/test_collector.py`, `tests/test_app.py` | 변경 | 아래 테스트 추가 |
| `__main__.py` | 변경 없음 | CLI는 settings를 넘기지 않는다 |
| `firebase_function.py` | 변경 없음 | T4에서 연결한다 |

**인터페이스:**
- `Settings(timeout=(5.0, 30.0), max_connect_failures=2)`: T4에서 쓴다.
- `connection_pre_send_failure(error) -> bool`: T2와 T4에서 쓴다.

**구현 규칙:**
- 카운터
  - 연속 연결 실패 카운터는 collector 인스턴스에 둔다. `_get`을 호출할 때 초기화하지 않으며, 후보를 넘어가도 이어진다.
  - `isinstance(exc, requests.ConnectionError)`일 때만 올린다. `ConnectTimeout`은 포함하고 `ReadTimeout`은 제외한다.
  - 응답을 받으면(성공, 4xx/5xx/429 포함) 0으로 되돌린다. `ReadTimeout`이 나도 0으로 되돌린다.
- 조기 중단
  - `max_connect_failures`가 None이 아니고 카운터가 그 값 이상이 되면, 대기 없이 즉시 `CollectionError`를 낸다.
  - 메시지는 기존 `HTTP 요청 실패(<예외명>): <url>` 형식을 따른다.
  - `failure.kind`는 `"connection"`이고, `attempts`는 그 `_get` 안에서 시도한 횟수다.
- `connection_pre_send_failure`
  - `confirmed_pre_send_failure(error)`가 참이어야 한다.
  - 그리고 `error.__cause__`가 아래 둘 중 하나여야 한다.
    - `failure.kind == "connection"`인 `CollectionError`
    - causes가 비어 있지 않고 모두 그런 `CollectionError`인 `MenuParseError`

**단계:**
- [ ] RED 테스트를 작성한다.
  - `test_collector.py`

    | 테스트 | 확인 내용 |
    |---|---|
    | `test_stops_after_consecutive_connect_failures` | 2회 실패하면 GET 2회, sleep 1회, `failure.kind == "connection"`, `attempts == 2` |
    | `test_read_timeout_and_5xx_not_counted` | ReadTimeout과 5xx는 집계하지 않는다 |
    | `test_success_resets_connect_counter` | 성공하면 카운터가 0으로 돌아간다 |
    | `test_counter_spans_get_calls` | 카운터가 `_get` 호출을 넘어 이어진다 |
    | `test_none_keeps_five_attempts` | 기본 설정이면 5회 시도한다 |

  - `test_app.py`

    | 테스트 | 확인 내용 |
    |---|---|
    | `test_run_passes_settings_to_collector` | settings가 collector에 전달된다 |
    | `test_connection_pre_send_failure_matrix` | connection CollectionError면 참, http 5xx면 거짓 |
    | | 전부 connection인 MenuParseError면 참, 섞이면 거짓, causes가 비면 거짓 |
    | | post 단계 DeliveryError면 거짓, DeliveryError가 아닌 예외면 거짓 |

- [ ] RED를 확인한다: `pytest tests/test_collector.py tests/test_app.py`
- [ ] 구현한다.
- [ ] GREEN을 확인하고 `pytest` 전체를 돌린다.
- [ ] 커밋: `fix(menu): 연속 연결 실패 시 수집 조기 중단`

**수용 기준:**
- 위 테스트가 통과한다.
- 기본 Settings의 기존 테스트가 수정 없이 통과한다.
- 필수 확인(관련 테스트, ruff)이 녹색이다.

**관련 테스트:**
- test_collector: 재시도와 예산
- test_app: run과 원인 집계
- test_main: CLI 회귀

**필수 확인(Tester, task mode):**
- `.venv/bin/pytest tests/test_collector.py tests/test_app.py tests/test_main.py`
- `.venv/bin/ruff check .`
- `.venv/bin/ruff format --check .`

---

## T2: 실패 알림 문구와 describe_failure

**선행:** T1

**목표:** 설계 7절을 반영한다.
- 문구 교체
- `describe_failure`
- hint `block_id`
- 날짜 형식
- note 인자
- 일부 게시, 결과 불명, 웹훅 문구

**파일(allowedPaths):**

| 파일 | 변경 여부 | 내용 |
|---|---|---|
| `src/nanet_menu/formatter.py` | 변경 | 위 목표 전체 |
| `src/nanet_menu/firebase_function.py` | 변경 | `_post_failure_alert`가 `str(error)` 대신 `error`를 넘긴다(호출 인자만) |
| `src/nanet_menu/__main__.py` | 변경 | `_post_failure_alert`가 `str(error)` 대신 `error`를 넘긴다(호출 인자만) |
| `tests/test_formatter.py` | 변경 | 아래 테스트 추가 |
| `tests/test_firebase_function.py` | 변경 | L83-105 블록 인덱스와 문구 단언 |
| `tests/test_main.py` | 변경 | 웹훅 문구 단언 |

**인터페이스:**
- `describe_failure(error: BaseException) -> tuple[str, str]`
  - summary와 detail을 돌려준다.
  - detail은 `"기술 정보: ..."` 형식이고 150자 이하다.
- `format_failure_alert_payload(target, error: BaseException, run_url=None, retry_url=None, retry_date=None, retry_allowed=False, delivery_failure=None, *, note: str | None = None) -> SlackPayload`
- 상수(T3에서 사용)
  - `RETRY_HINT_BLOCK_ID = "nanet_retry_hint"`
  - `RETRY_HINT_TEXT = "다시 보내기를 누르면 식단을 다시 가져와 이 채널에 올립니다."`
  - `LEGACY_RETRY_HINT_TEXT = "버튼을 누르면 실패한 날짜의 식단을 다시 수집하고 전송합니다."`

**구현 규칙:**
- 원인 분류는 아래 순서로 판단한다.
  1. prepare가 아닌 단계의 `DeliveryError`이거나 `SlackError`이면 Slack 게시 오류다.
  2. 그 밖에는 `DeliveryError.__cause__`를 root로 보고 분류한다.

     | root | 분류 |
     |---|---|
     | connection `CollectionError` | 연결 실패 |
     | status 429 또는 ≥500인 `CollectionError` | 5xx/429 |
     | 그 밖의 `CollectionError` | 공지·PDF 수신 실패 |
     | causes가 전부 `CollectionError`인 `MenuParseError` | causes가 같은 범주면 그 범주, 섞이면 공지·PDF 수신 실패 |
     | 그 밖의 `MenuParseError` | 식단 미발견 |
     | `type(root) is NanetMenuError` | 환경변수 누락 |
     | 그 밖 | 기타 |

- detail
  - 형식은 `"기술 정보: " + " · ".join(parts)`이고 150자에서 자른다.
  - parts 순서
    1. 예외명: `failure.exception_type`, 없으면 클래스명
    2. URL host
    3. `{attempts}회 시도`: attempts가 1 이상일 때만
  - HttpFailure가 없으면 URL을 host로 바꾼 메시지를 덧붙인다.
  - post 이후 단계 실패면 `단계 {stage}`, `위치 {payload_index}`, `ts {..}`를 덧붙인다.
- 블록 순서
  1. header: `⚠️ {M월 D일(요일)} 식단 알림을 보내지 못했습니다`
  2. section: summary
  3. note section(note가 있을 때)
  4. 버튼(`retry_allowed`이고 `retry_date`가 있을 때)
     - hint context: `block_id=RETRY_HINT_BLOCK_ID`
     - actions: "다시 보내기" 버튼, `action_id="retry_daily_menu"`, value는 ISO 날짜, primary
  5. url 버튼(`retry_allowed`이고 `retry_url`이 있을 때)
     - context: "실행 화면에서 dry_run 체크를 해제한 뒤 실행하세요."
     - url 버튼: "GitHub에서 다시 실행"
  6. 안내 section(`retry_allowed`가 아닐 때). 아래에서 처음 맞는 것을 쓴다.
     - `posted_count`가 1 이상이면: `식단 메시지 {total}개 중 {posted}개만 올라갔습니다. 중복 게시를 막기 위해 다시 보내기 버튼은 없습니다. 채널을 확인한 뒤 관리자에게 알려 주세요.` total이 None이면 `식단 메시지 중 {posted}개만`으로 쓴다.
     - `outcome_unknown`이면: "Slack 전송 결과를 확인하지 못했습니다. 채널을 확인한 뒤 관리자에게 알려 주세요."
     - note가 없으면: "채널을 확인한 뒤 관리자에게 알려 주세요."
  7. `run_url` context: `<run_url|실행 기록 보기>`
  8. 마지막 줄: detail context
- text fallback은 제목, summary, note, 안내, 실행 기록 URL, detail 순서로 만든다. 버튼 안내 줄은 넣지 않는다.
- 전체 오류 원문은 로그에만 남긴다. 기존 `LOGGER.exception`을 유지한다.
- Orchestrator 확인: `validate_retry_message`(retry_store.py L421-475)는 context 블록의 `block_id`, mrkdwn 링크, section, actions 버튼(url 포함)을 허용한다. 따라서 위 레이아웃은 retry_store를 바꾸지 않아도 통과할 것으로 본다. 그래도 걸리면 retry_store를 고치지 말고 보고한다.

**단계:**
- [ ] RED 테스트를 작성한다(`test_formatter.py`).

  | 테스트 | 확인 내용 |
  |---|---|
  | `test_describe_failure_summaries` | 원인 7종 문구(parametrize) |
  | `test_detail_strips_url_and_limits_150` | `기술 정보: ConnectTimeout · www.nanet.go.kr · 2회 시도`, 길이 ≤150 |
  | `test_header_uses_korean_date` | `⚠️ 12월 10일(수) 식단 알림을 보내지 못했습니다` |
  | `test_retry_button_and_hint_block_id` | 버튼과 hint `block_id`, text fallback에 hint 없음 |
  | `test_note_section_and_no_button` | note 위치, `retry_allowed=False`면 actions 없음 |
  | `test_partial_post_copy_and_tech_line` | 일부 게시 문구, 단계·위치·ts는 마지막 context에만 |
  | `test_outcome_unknown_copy` | 결과 불명 문구 |
  | `test_webhook_copy` | 웹훅 버튼과 실행 기록 링크 문구 |
  | `test_payload_passes_validate_retry_message` | 블록 수 ≤50, header ≤150자, section ≤3000자 |

- [ ] RED를 확인한다: `pytest tests/test_formatter.py`
- [ ] 구현한다. 두 호출부의 인자를 바꾸고, `test_firebase_function.py` L83-105와 `test_main.py`의 단언을 갱신한다.
- [ ] `pytest tests/test_formatter.py tests/test_firebase_function.py tests/test_main.py`를 돌리고, 이어서 `pytest`를 돌린다.
- [ ] 커밋: `fix(menu): 실패 알림 문구를 쉬운 말로 정리`

**수용 기준:**
- 7절 문구가 글자 그대로 나온다.
- 예외 원문과 전체 URL이 본문에 노출되지 않는다.
- hint `block_id`가 붙는다.
- `validate_retry_message`를 통과한다.
- 필수 확인(관련 테스트, ruff)이 녹색이다.

**필수 확인(Tester, task mode):**
- `.venv/bin/pytest tests/test_formatter.py tests/test_firebase_function.py tests/test_main.py`
- `.venv/bin/ruff check .`
- `.venv/bin/ruff format --check .`

---

## T3: dispatch 판정 통합과 worker 매핑

**선행:** T2

**목표:**
- 설계 5절 전체
- 6절 마지막 항목(hint 제거)
- 7절 상태 문구

**파일(allowedPaths):**

| 파일 | 변경 여부 | 내용 |
|---|---|---|
| `src/nanet_menu/firebase_function.py` | 변경 | `_dispatch_workflow` 추가, `_classify_dispatch`와 `_REJECTED_DISPATCH_CODES` 제거, worker 매핑, `_message_with_status`, 상태 문구 |
| `src/nanet_menu/retry_store.py` | 변경 | `make_retryable` 인자만 |
| `tests/test_firebase_function.py` | 변경 | 아래 기존 테스트 갱신 참고 |
| `tests/test_retry_store.py` | 변경 | 아래 테스트 추가 |
| `tests/test_retry_store_emulator.py` | 변경 없음 | L154는 reason 기본값 덕분에 그대로 통과한다 |

- `tests/test_firebase_function.py`에서 고칠 기존 부분: fake `make_retryable`, 진행 문구, `_classify_dispatch` 사용처(L470, L553, L612/667/699/725/857, L887-893)

**인터페이스:**
- `class DispatchResult(NamedTuple)`
  - `outcome: Literal["accepted", "not_created", "config", "unknown"]`
  - `status_code: int | None`
  - `reason: str | None`
- `_dispatch_workflow(target_date: str, token: str) -> DispatchResult`
- `RetryStore.make_retryable(self, owner, *, next_generation: str, dispatch_status_code: int | None, reason: str = "dispatch_rejected") -> bool`

**구현 규칙:**
- POST
  - 헤더와 json은 기존과 같다.
  - `timeout=(3.05, 10)`, `allow_redirects=False`로 보낸다.
  - 보내기 직전 시각을 `started = datetime.now(UTC)`로 기록한다.
- 판정

  | 응답 | 결과 |
  |---|---|
  | 200/204 | `accepted` |
  | `requests.ConnectTimeout` | `("not_created", None, "dispatch_not_sent")` |
  | 429 | `("not_created", 429, "dispatch_rate_limited")` |
  | 3xx, 429를 뺀 4xx | `("config", code, "dispatch_config_error")` |
  | ReadTimeout, 그 밖의 예외, 5xx, 그 밖의 코드 | 실행 조회: 발견하면 `accepted`, 아니면 `("unknown", code, "dispatch_result_unknown")` |

- 실행 조회
  - URL: `_GITHUB_RUNS_URL = ".../actions/workflows/daily-menu.yml/runs"`
  - params: `{"event": "workflow_dispatch", "created": ">=" + (started - 5s).strftime("%Y-%m-%dT%H:%M:%SZ"), "per_page": 5}`
  - 헤더는 POST와 같다.
  - 먼저 `time.sleep(2)`를 하고 최대 3회 조회한다. 회차 사이에 `time.sleep(3)`을 둔다. 각 조회의 timeout은 `(2, 3)`이다.
  - 200이면서 `workflow_runs`가 비어 있지 않으면 발견으로 본다.
- 로그에는 토큰과 응답 본문을 남기지 않는다.
- worker: 기존 `requests.post` 블록을 `_dispatch_workflow`로 바꾸고, 결과별로 아래처럼 처리한다.

  | 결과 | 처리 |
  |---|---|
  | not_created | `make_retryable(..., dispatch_status_code=result.status_code, reason=result.reason)`, `_REJECTED`와 버튼 복원 |
  | config | `transition(dispatching→blocked, reason="dispatch_config_error", dispatch_status_code=code)`, `_BLOCKED` |
  | accepted, unknown | 기존 전이를 유지하고 새 문구로 표시 |

- 상수(설계 7절 그대로)

  | 상수 | 문구 |
  |---|---|
  | `_PROGRESS` | "다시 보내는 중입니다…" |
  | `_ACCEPTED` | "다시 보내기를 시작했습니다. 1~2분 안에 식단이 올라오고, 실패하면 새 알림으로 알려 드립니다." |
  | `_UNKNOWN` | "요청 결과를 확인하지 못해 중복 게시를 막으려고 버튼을 잠갔습니다. 몇 분 안에 식단이 올라오지 않으면 관리자에게 알려 주세요." |
  | `_BLOCKED` | "봇 설정 문제로 다시 보내지 못했습니다. 관리자 확인이 필요합니다." |
  | `_REJECTED` | "다시 보내기 요청이 처리되지 않았습니다. 잠시 후 다시 눌러 주세요." |
  | 복원 버튼 | "다시 보내기" |

- `_message_with_status`
  - 아래 둘 중 하나에 해당하는 context 블록은 제거한다.
    - `block_id == RETRY_HINT_BLOCK_ID`
    - element text가 `RETRY_HINT_TEXT` 또는 `LEGACY_RETRY_HINT_TEXT`와 같다
  - text 끝에 붙은 hint 문구도 기존 status 처리와 같은 방식으로 제거한다.
  - 버튼을 복원할 때 hint는 다시 넣지 않는다.
- `make_retryable`
  - `dispatch_status_code`는 None이거나 100–599 사이의 int다. 200과 204는 거부한다.
  - `_identifier(reason)`로 reason을 검증한다.
  - 저장 필드는 바뀌지 않는다.

**단계:**
- [ ] RED 테스트를 작성한다.
  - `test_retry_store.py`

    | 테스트 | 확인 내용 |
    |---|---|
    | `test_make_retryable_accepts_none_and_reason` | None 코드와 reason을 받는다 |
    | `test_make_retryable_rejects_accepted_codes` | 200/204를 거부한다 |
    | `test_make_retryable_default_reason` | 기본 reason이 `dispatch_rejected`다 |

  - `test_firebase_function.py`

    | 테스트 | 확인 내용 |
    |---|---|
    | `test_dispatch_workflow_matrix` | 200, 204, ConnectTimeout, 429, 301, 401, 403, 404, 422, 500+발견, 500+미발견, ReadTimeout+발견, ReadTimeout+조회 예외, 기타 예외+미발견 |
    | `test_dispatch_workflow_timeouts_and_lookup_params` | POST timeout과 redirect, 조회 `created` 값, `per_page`, 조회 timeout, sleep 순서 `[2, 3, 3]` |
    | `test_worker_not_created_restores_button` | 버튼 복원 |
    | `test_worker_config_blocks` | blocked 전이 |
    | `test_worker_accepted_and_unknown_copy` | 접수·불명 문구 |
    | `test_message_with_status_removes_hint` | 새 hint와 예전 hint 제거, 다른 context는 유지 |

  - 기존 테스트를 갱신한다: `_classify_dispatch` 대신 `_dispatch_workflow`를 monkeypatch하고, fake `make_retryable`에 `reason`을 추가하고, 진행 문구를 바꾼다.
- [ ] RED를 확인한다: `pytest tests/test_firebase_function.py tests/test_retry_store.py`
- [ ] 구현한다.
- [ ] GREEN을 확인하고 `pytest`를 돌린다.
- [ ] 커밋: `fix(menu): 재전송 dispatch 판정 보정과 버튼 안내 정리`

**수용 기준:**
- 5절 표의 모든 행과 timeout 값이 테스트로 고정된다.
- worker가 결과마다 맞는 store 호출과 문구를 낸다.
- not_created면 버튼이 복원된다.
- 버튼을 지울 때 hint도 지워진다.
- 저장 필드는 바뀌지 않는다.
- 필수 확인(관련 테스트, ruff)이 녹색이다.

**필수 확인(Tester, task mode):**
- `.venv/bin/pytest tests/test_firebase_function.py tests/test_retry_store.py`
- `.venv/bin/ruff check .`
- `.venv/bin/ruff format --check .`
- V3는 최종 검증에서 수행

---

## T4: 예약 함수의 자동 우회

**선행:** T1, T2, T3

**목표:**
- 설계 4절 흐름과 결과 표
- `post_daily_menu` secrets에 `GITHUB_ACTIONS_TOKEN` 추가

**파일(allowedPaths):**

| 파일 | 변경 여부 | 내용 |
|---|---|---|
| `src/nanet_menu/firebase_function.py` | 변경 | 아래 구현 규칙 |
| `tests/test_firebase_function.py` | 변경 | L18-21, 45-49, 66-69, 113-117의 `run` 람다가 `settings` kwarg를 받게 한다 |
| `retry_store.py` | 변경 없음 | 우회는 Firestore를 쓰지 않는다 |

**구현 규칙:**
- `_FIREBASE_SETTINGS = Settings(timeout=(5.0, 30.0), max_connect_failures=2)`를 두고 `run(delivery_date, dry_run=False, settings=_FIREBASE_SETTINGS)`로 호출한다.
- `_post_failure_alert(target, error, *, note: str | None = None, allow_retry: bool = True)`
  - 버튼은 `allow_retry and confirmed_pre_send_failure(error)`일 때만 붙인다.
  - 기존 경로는 위치 인자 2개로 호출하던 방식을 그대로 쓴다.
- 우회 처리
  - `connection_pre_send_failure(error)`이고 `GITHUB_ACTIONS_TOKEN`이 있으면 `_dispatch_workflow(delivery_date.isoformat(), token)`를 호출한다. 예상하지 못한 예외는 unknown으로 본다.

    | 결과 | 처리 |
    |---|---|
    | accepted | `LOGGER.warning` 후 return. 게시하지 않고 raise하지 않는다 |
    | not_created | `note="자동 재시도를 시작하지 못했습니다."`로 알림을 보내고(버튼 있음) raise한다 |
    | config | `note="자동 재시도 설정에 문제가 있어 관리자 확인이 필요합니다."`, `allow_retry=False`로 알림을 보내고 raise한다 |
    | unknown | `note="자동으로 다시 보내기를 요청했지만 시작됐는지 확인하지 못했습니다. 중복 게시를 막기 위해 버튼은 없습니다. 몇 분 안에 식단이 올라오지 않으면 관리자에게 알려 주세요."`, `allow_retry=False`로 알림을 보내고 raise한다 |

  - 위 조건이 아니면 기존 동작을 유지한다.
- decorator secrets에 `"GITHUB_ACTIONS_TOKEN"`을 추가한다. 다른 옵션은 바꾸지 않는다.

**단계:**
- [ ] RED 테스트를 작성한다.

  | 테스트 | 확인 내용 |
  |---|---|
  | `test_scheduled_uses_firebase_settings` | 예약 실행이 Firebase 설정을 쓴다 |
  | `test_fallback_accepted_no_post_no_raise` | 게시하지 않고 raise하지 않으며 warning을 남긴다 |
  | `test_fallback_not_created_button_note_raises` | 버튼과 note가 붙고 raise한다 |
  | `test_fallback_config_and_unknown_no_button_note_raises` | config와 unknown(parametrize): 버튼 없이 note가 붙고 raise한다 |
  | `test_no_token_keeps_existing_behavior` | 토큰이 없으면 기존 동작이다 |
  | `test_non_connection_failure_not_fallback` | 파싱 실패, 5xx, post 단계 실패는 우회하지 않는다 |
  | `test_fallback_does_not_touch_firestore` | `_get_retry_store`가 호출되면 fail한다 |
  | `test_post_daily_menu_secrets_include_github_token` | secrets에 토큰이 들어 있다 |

- [ ] RED를 확인하고 구현한 뒤 `pytest tests/test_firebase_function.py`를 돌리고, 이어서 `pytest`를 돌린다.
- [ ] 커밋: `fix(menu): Nanet 연결 실패 시 GitHub Actions로 자동 우회`

**수용 기준:**
- 4절 표의 네 결과가 테스트로 고정된다.
- 토큰이 없으면 기존 동작이다.
- 우회는 Firestore를 호출하지 않는다.
- secrets에 토큰이 추가된다.
- 필수 확인(관련 테스트, ruff)이 녹색이다.

**필수 확인(Tester, task mode):**
- `.venv/bin/pytest tests/test_firebase_function.py`
- `.venv/bin/ruff check .`
- `.venv/bin/ruff format --check .`

---

## T5: 재시도 버튼을 누른 사람에게만 보이는 안내

**선행:** T4(같은 파일이라 순서를 고정한다)

**파일(allowedPaths):** `src/nanet_menu/firebase_function.py`, `tests/test_firebase_function.py`

**구현 규칙:**
- 서명과 payload를 검증한 뒤 `response_url`을 꺼낸다. `urlsplit` 결과가 scheme `https`이고 hostname `hooks.slack.com`일 때만 쓴다.
- `claim_and_enqueue` 결과별 안내

  | 결과 | 안내 |
  |---|---|
  | duplicate, stale, blocked | 설계 6절 표의 해당 문구 |
  | claimed | 보내지 않는다 |
  | 예외 | "요청을 저장하지 못했습니다. 잠시 후 다시 눌러 주세요." |

- `_send_ephemeral(response_url, text, *, entered_at)`
  - 남은 시간은 `remaining = 2.5 - (time.monotonic() - entered_at)`이다. 0.3초 미만이면 보내지 않는다.
  - `requests.post(url, json={"response_type": "ephemeral", "replace_original": False, "text": text}, timeout=(min(0.5, remaining), min(0.8, remaining)), allow_redirects=False)`로 보낸다.
  - 모든 예외를 삼킨다. 로그에 URL은 남기지 않는다.
- ACK는 항상 `Response("", status=200)`이다. 검증 실패 응답 코드는 기존과 같다.

**단계:**
- [ ] RED 테스트를 작성한다.

  | 테스트 | 확인 내용 |
  |---|---|
  | `test_ephemeral_copy_per_outcome` | 결과별 문구 |
  | `test_ephemeral_not_sent_on_claimed` | claimed면 보내지 않는다 |
  | `test_ephemeral_host_restriction` | http, 다른 host, `hooks.slack.com.evil.com`, 기존 "secret-response-url"이면 보내지 않는다 |
  | `test_ephemeral_budget` | 0.29초 남으면 생략, 0.6초 남으면 timeout `(0.5, 0.6)` |
  | `test_ephemeral_failure_still_empty_200` | 전송이 실패해도 빈 200을 돌려준다 |

- [ ] RED를 확인하고 구현한 뒤 `pytest tests/test_firebase_function.py`를 돌리고, 이어서 `pytest`를 돌린다.
- [ ] 커밋: `fix(menu): 재전송 버튼 응답 안내 추가`

**수용 기준:**
- 결과별 문구, host 제한, 2.5초 예산, 빈 200이 테스트로 고정된다.
- 기존 response_url 비노출 단언(L193, L330-332, L746)이 유지된다.

**필수 확인(Tester, task mode):**
- `.venv/bin/pytest tests/test_firebase_function.py`
- `.venv/bin/ruff check .`
- `.venv/bin/ruff format --check .`

---

## T6: GitHub 실행 실패 채널 알림과 README

**선행:** T2, T4

**파일(allowedPaths):** `src/nanet_menu/__main__.py`, `tests/test_main.py`, `README.md`

**구현 규칙:**
- `_post_channel_alert(target, error)`
  - `SLACK_BOT_TOKEN`과 `SLACK_CHANNEL_ID`가 둘 다 있을 때만 `post_message_to_slack(token, channel, format_failure_alert_payload(target, error, run_url=_github_run_url(), retry_date=..., retry_allowed=confirmed_pre_send_failure(error), delivery_failure=...))`를 호출한다.
  - `retry_date`는 게시 전 실패가 확인된 경우에만 `target`을 넘긴다.
  - 예외는 로그만 남긴다.
- `main`은 dry-run이 아닐 때 채널 알림을 먼저 보내고, 이어서 기존 웹훅 알림을 보낸다. 한쪽이 실패해도 다른 쪽에 영향을 주지 않는다.
- README에 담을 내용
  - 자동 우회 조건과 결과별 알림 의미
  - 배포할 때 `post_daily_menu`에 `GITHUB_ACTIONS_TOKEN` secret을 바인딩해야 한다는 점. 바인딩하지 않으면 기존 동작이다
  - runs 조회에 actions read 권한이 필요하다는 점. 권한이 없으면 unknown이 된다
  - GitHub 실패 시 채널 알림을 보내고 웹훅도 유지한다는 점
  - 누른 사람에게만 보이는 안내
  - 배포는 이번 범위에 들어 있지 않다는 점

**단계:**
- [ ] RED 테스트를 작성한다.

  | 테스트 | 확인 내용 |
  |---|---|
  | `test_channel_alert_with_button_on_pre_send` | 게시 전 실패면 버튼이 붙는다 |
  | `test_channel_alert_without_button_post_send` | 게시 후 실패면 버튼이 없다 |
  | `test_channel_alert_skipped_without_tokens` | 토큰이 없으면 생략한다 |
  | `test_dry_run_sends_no_alerts` | dry-run이면 알림이 없다 |
  | `test_webhook_still_sent` | 웹훅도 보낸다 |
  | `test_channel_alert_includes_run_link` | 실행 기록 링크가 들어 있다 |

- [ ] RED를 확인하고 구현한 뒤 README를 고친다. `pytest tests/test_main.py`를 돌리고, 이어서 `pytest`를 돌린다.
- [ ] 커밋: `fix(menu): GitHub 실행 실패를 채널에 알림`

**수용 기준:**
- 버튼 유무, 토큰이 없을 때 생략, dry-run에서 알림 없음, 웹훅 유지가 테스트로 고정된다.
- README에 위 주제가 모두 들어간다.

**필수 확인(Tester, task mode):**
- `.venv/bin/pytest tests/test_main.py`
- `.venv/bin/ruff check .`
- `.venv/bin/ruff format --check .`

---

## 최종 검증

모든 작업을 수용하고 커밋한 뒤 final-mode Tester가 수행한다.

| ID | 검증 | 비고 |
|---|---|---|
| V1 | `pytest`(기본 마커 제외) | test_collector·test_app(T1), test_formatter(T2), test_main(T2, T6), test_firebase_function(T2–T5), test_retry_store(T3), test_slack(회귀) |
| V2 | `ruff check .`, `ruff format --check .` | |
| V3 | Firestore emulator가 있으면 `FIRESTORE_EMULATOR_HOST=<loopback>`을 지정해 `pytest -m firestore_emulator tests/test_retry_store_emulator.py` | L154 호환과 저장 필드 불변 확인. 환경이 없으면 미실행 사유를 기록한다 |
| V4 | Block Kit 구조 | T2·T3 테스트 출력으로 블록 타입, 순서, `block_id`, 길이 제한을 확인한다. 실제 Slack 렌더링은 확인하지 않는다 |
| V5 | 배포 후 관찰 | 범위 밖이다. 사용자 결정이 필요하다 |

- `integration` 마커(실제 사이트 호출)는 실행하지 않는다. 실제 Nanet, GitHub, Slack 호출은 모두 모의로 대체한다.
- 최종 Reviewer(Significant)는 모든 작업 수용과 final Tester 완료 뒤 한 번 전체를 본다. 중점은 다음과 같다.
  - 우회와 버튼이 게시 전 실패에만 허용되는지
  - accepted 판정이 안전한지
  - 토큰과 URL이 노출되지 않는지
  - ACK 예산을 지키는지
  - 저장 형식이 바뀌지 않았는지

## 작성자 판단

| ID | 판단 |
|---|---|
| J-P1 | 카운터는 collector 인스턴스 단위이고 후보를 넘어 이어진다. 응답을 받거나 ReadTimeout이 나면 0으로 돌아간다 |
| J-P2 | `connection_pre_send_failure`는 errors.py에 두고, 테스트는 test_app.py에 둔다 |
| J-P3 | 환경변수 누락은 `type(root) is NanetMenuError`로 판정한다 |
| J-P4 | 새 알림의 text fallback에는 hint를 넣지 않는다 |
| J-P5 | 버튼을 복원할 때 hint를 다시 넣지 않는다 |
| J-P6 | 일반 안내는 "채널을 확인한 뒤 관리자에게 알려 주세요."이고, 결과 불명 문구 뒤에도 덧붙인다 |
| J-P7 | 150자 제한은 기술 줄 전체에 적용한다 |
| J-P8 | 200/204가 아닌 2xx와 1xx는 실행 조회로 보낸다. 조회가 401/403이어도 3회를 모두 시도한다 |
| J-P9 | `make_retryable`의 reason 기본값은 `"dispatch_rejected"`다 |
| J-P10 | `_post_failure_alert`에는 keyword-only `note`와 `allow_retry`를 둔다 |
| J-P11 | `_dispatch_workflow`에서 예상하지 못한 예외가 나면 우회 쪽에서는 unknown으로 본다 |
| J-P12 | 채널 알림을 웹훅보다 먼저 보내고, 서로의 실패를 격리한다 |
| J-P13 | 작업은 6개로 나누고, Firebase Settings 연결은 T4에서 한다 |

## 개정 이력

| 버전 | 일자 | 내용 | 승인 |
|---|---|---|---|
| 2 | 2026-12-10 | 작업별 필수 확인을 ARC task mode 범위(관련 테스트 + ruff)로 축소하고, 전체 pytest는 최종 검증에서만 실행 | user:plan-revision-2:2026-12-10 |

## 진행 기록

(작업 수용 시 갱신)
