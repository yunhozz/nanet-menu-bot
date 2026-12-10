# GitHub 실행 확인 정확도 개선 설계

- 기준: `fix/nanet-auto-fallback`, HEAD `b554230`
- 작업 크기: Scoped

## 1. 배경과 목표

GitHub에 게시를 요청했는데 응답이 모호하면(`ReadTimeout`, 5xx 등) 실행 목록을 조회한다. 지금은 조회 구간에 수동 실행이 하나라도 있으면 `accepted`로 본다. 그래서 다른 날짜 실행이나 dry-run을 우리 요청으로 착각할 수 있다. 이때 예약 전송은 알림 없이 끝나고, worker는 올라오지 않을 식단을 "시작했습니다"라고 안내한다.

- **N1**: 요청한 날짜를 실제로 게시하는 실행만 `accepted`로 본다. 찾지 못하면 `unknown`이고, 버튼은 되살리지 않는다.
- **N2**: 자동 우회가 `accepted`여도 처음 실패한 원인을 로그에 남긴다.

**바꾸지 않는 것**: POST 응답 분류와 요청 내용, 대기 시간과 timeout, Firestore 형식, Slack 문구, 토큰과 응답 본문을 로그에 남기지 않는 규칙.

## 2. 접근안

| 안 | 장점 | 단점 |
|---|---|---|
| **A. 실행 이름에 종류와 날짜를 넣고 비교 (채택)** | 날짜와 dry-run을 구분한다. 배포 순서와 무관하게 안전하다 | workflow와 함수의 이름 형식이 같아야 한다 |
| B. 조회를 없애고 모호하면 항상 `unknown` | workflow를 고치지 않는다. 가장 단순하다 | 실제로 시작된 실행도 "확인하지 못했다"고 알린다 |
| C. 요청마다 고유 ID를 새 입력값으로 전달 | 우리 요청을 정확히 찾는다 | 함수를 먼저 배포하면 GitHub가 모르는 입력값을 422로 거절해 우회가 멈춘다 |

같은 날짜의 실제 게시라면 누가 시작했든 식단은 올라온다. C만큼 정확할 필요가 없으므로 A를 쓴다.

## 3. 변경 내용

### 3.1 실행 이름 (`.github/workflows/daily-menu.yml`)

`name` 아래에 한 줄을 추가한다.

```yaml
run-name: "Daily menu ${{ inputs.dry_run && 'dry-run' || 'post' }} ${{ inputs.target_date || 'today' }}"
```

### 3.2 실행 조회 (`_dispatch_workflow`)

조회 응답이 200이고, 다음 두 조건을 모두 만족하는 실행이 하나라도 있으면 `accepted`다.

1. `display_title`이 `Daily menu post <target_date>`와 정확히 같다.
2. `conclusion`이 `null`(대기 중이거나 실행 중) 또는 `success`다.

없으면 기존 간격대로 다시 조회하고, 3회 모두 없으면 `unknown`이다. 비교는 기존 `try` 안에서 하므로 응답 형식이 이상해도 `unknown`이 된다.

| 조회된 실행 | 판정 |
|---|---|
| 같은 날짜 실제 게시 (사람이 시작한 것 포함) | `accepted` |
| 다른 날짜, dry-run | 무시 |
| 날짜를 비운 실행 (이름이 `today`) | 무시. 봇은 항상 날짜를 보내므로 우리 요청이 아니다 |
| 새 이름이 없는 이전 workflow 실행 | 무시 |
| 같은 날짜지만 취소되거나 실패한 실행 | 무시 |

**`conclusion`을 보는 이유**: workflow는 한 번에 하나만 실행하고 하나만 대기시킨다. 대기 중에 새 실행이 들어오면 먼저 기다리던 실행이 취소된다. 취소된 실행은 이름이 맞아도 식단을 올리지 않는다.

**`per_page=5`는 그대로 둔다.** 조회 구간에 다른 실행이 5개 넘게 몰려야 우리 실행이 밀려나고, 그때도 결과는 `unknown`이라 안전하다.

### 3.3 원인 로그 (`_post_daily_menu`)

`accepted`일 때 남기는 기존 WARNING 문구에 `exc_info=error`를 더한다. 처음 오류와 연결된 원인이 함께 기록된다.

- 우회에 성공했으므로 ERROR가 아니라 WARNING을 유지한다.
- 우회 요청보다 먼저 난 오류만 기록하므로 GitHub 토큰과 응답 본문은 들어가지 않는다. 오류 전문을 로그에 남기는 것은 기존 정책과 같다.

## 4. 배포 순서

어느 쪽을 먼저 배포해도 안전하다. workflow(`master`)를 먼저 반영하는 것을 권장한다.

| 상태 | 결과 |
|---|---|
| workflow만 반영 | 지금과 같다. 오판 가능성은 함수 배포 전까지 남는다 |
| 함수만 반영 | 모호한 응답은 모두 `unknown`이 된다. 200/204 응답은 영향이 없다 |

예약 함수와 worker가 같은 코드를 쓰므로 함께 배포한다.

**배포 후 확인**: 날짜를 넣어 dry-run을 한 번 실행하고, 실행 목록 API의 `display_title`이 `Daily menu dry-run <날짜>`인지 본다. 실행 이름이 이 필드로 오는지는 아직 확인하지 않은 가정이다. 가정이 틀리면 모호한 응답이 모두 `unknown`이 될 뿐, 잘못된 `accepted`는 생기지 않는다.

## 5. 파일 범위

| 파일 | 변경 |
|---|---|
| `.github/workflows/daily-menu.yml` | 변경: `run-name` 한 줄 |
| `src/nanet_menu/firebase_function.py` | 변경: 조회 조건, WARNING 로그 |
| `tests/test_firebase_function.py` | 변경: 6장 |
| `README.md` | 변경 없음: `accepted`와 `unknown` 설명이 그대로 맞다 |
| 이전 설계 문서 | 변경 없음: §5의 "발견하면 accepted"는 이 문서의 3.2가 대신한다 |

## 6. 테스트

- **기존 수정**: `test_dispatch_workflow_matrix`와 `test_dispatch_workflow_timeouts_and_lookup_params`의 조회 결과를 새 이름과 `conclusion`이 있는 실행으로 바꾼다. 401/403 조회 응답에도 일치하는 실행을 넣어 계속 무시하는지 본다.
- **무시해야 하는 실행**: 다른 날짜, dry-run, `today`, 이전 이름, `display_title` 없음, `cancelled`, `failure`. 모두 3회 조회 후 `unknown`이다.
- **찾아야 하는 실행**: 다른 실행과 섞인 경우, 같은 이름의 취소된 실행과 대기 중 실행이 함께 있는 경우, 이미 `success`인 경우, 두 번째 조회에서 나타난 경우. 모두 `accepted`다.
- **이름 형식**: workflow 파일에 3.1의 `run-name` 줄이 그대로 있는지 확인한다. 두 파일의 형식이 어긋나는 것을 막는다.
- **로그**: `test_fallback_accepted_no_post_no_raise`에 WARNING의 `exc_info`가 처음 오류인지, ERROR 로그와 토큰이 없는지 확인을 더한다.

## 7. 완료 기준

1. 요청한 날짜를 게시하는 실행이 있을 때만 조회 결과가 `accepted`다.
2. 일치하는 실행이 없으면 `unknown`이고, 버튼이 다시 나타나지 않는다.
3. 자동 우회가 `accepted`일 때 WARNING 로그에서 처음 실패한 원인을 볼 수 있다.
4. 1장의 "바꾸지 않는 것"이 그대로이고 전체 테스트가 통과한다.

## 8. 남는 위험

- **조회 뒤 취소**: 대기 중일 때 `accepted`로 본 실행도 나중에 새 실행에 밀려 취소될 수 있다. 이때는 식단도 실패 알림도 올라오지 않는다. 200/204 응답도 마찬가지인 기존 한계이며, 이번 범위에서는 다루지 않는다.
- **이름 변경**: 실행 이름을 바꾸면 조회가 항상 `unknown`이 된다. 6장의 이름 형식 테스트로 막는다.
