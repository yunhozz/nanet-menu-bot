from datetime import date
from inspect import signature

import pytest

from nanet_menu import formatter
from nanet_menu.errors import (
    CollectionError,
    DeliveryError,
    DeliveryFailure,
    HttpFailure,
    MenuParseError,
    NanetMenuError,
    SlackError,
)
from nanet_menu.formatter import (
    format_failure_alert_payload,
    format_slack_payload,
    format_slack_payloads,
)
from nanet_menu.models import DailyMenu, MenuSection
from nanet_menu.retry_store import validate_retry_message


def test_slack_message_format():
    menu = DailyMenu(
        date(2026, 7, 29),
        (MenuSection("구내식당", "중식", ("김치찌개", "현미밥")),),
        "주간식단표",
        "https://example.test/notice",
    )

    payload = format_slack_payload(
        menu,
        {
            "김치찌개": "https://search.pstatic.net/kimchi.jpg",
            "현미밥": "https://search.pstatic.net/rice.jpg",
        },
    )

    assert "🍽️ 7월 29일 수요일 국회도서관 식단" in payload["text"]
    assert "- 김치찌개\n- 현미밥" in payload["text"]
    assert payload["mrkdwn"] is False
    assert payload["blocks"] == [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": "🍽️ 7월 29일 수요일 국회도서관 식단",
                "emoji": True,
            },
        },
        {
            "type": "rich_text",
            "elements": [
                {
                    "type": "rich_text_section",
                    "elements": [
                        {
                            "type": "text",
                            "text": "구내식당 · 중식",
                            "style": {"bold": True},
                        }
                    ],
                },
            ],
        },
        {
            "type": "section",
            "text": {"type": "plain_text", "text": "• 김치찌개", "emoji": True},
            "accessory": {
                "type": "image",
                "image_url": "https://search.pstatic.net/kimchi.jpg",
                "alt_text": "김치찌개 이미지",
            },
        },
        {
            "type": "section",
            "text": {"type": "plain_text", "text": "• 현미밥", "emoji": True},
            "accessory": {
                "type": "image",
                "image_url": "https://search.pstatic.net/rice.jpg",
                "alt_text": "현미밥 이미지",
            },
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": "<https://example.test/notice|주간식단표 원문 보기>",
                }
            ],
        },
    ]


def test_slack_message_includes_section_calories():
    menu = DailyMenu(
        date(2026, 7, 29),
        (MenuSection("구내식당", "중식", ("김치찌개", "현미밥"), (1278, 1102)),),
        "주간식단표",
        "https://example.test/notice",
    )

    payload = format_slack_payload(menu)

    heading = "구내식당 · 중식 · 1,278 / 1,102 kcal"
    assert heading in payload["text"]
    assert payload["blocks"][1]["elements"][0]["elements"][0]["text"] == heading


def test_priority_sections_come_first_without_reordering_the_rest():
    menu = DailyMenu(
        date(2026, 7, 29),
        (
            MenuSection("본관1식당", "조식", ("아침",)),
            MenuSection("도서관식당", "석식", ("도서관 저녁",)),
            MenuSection("회관1식당", "중식", ("회관 점심",)),
            MenuSection("박물관식당", "중식", ("박물관 점심",)),
            MenuSection("도서관식당", "중식", ("도서관 점심",)),
        ),
        "주간식단표",
        "https://example.test/notice",
    )

    payload = format_slack_payload(menu)

    headings = [
        "박물관식당 · 중식",
        "도서관식당 · 중식",
        "도서관식당 · 석식",
        "본관1식당 · 조식",
        "회관1식당 · 중식",
    ]
    heading_texts = [
        block["elements"][0]["elements"][0]["text"]
        for block in payload["blocks"]
        if block["type"] == "rich_text"
    ]
    heading_indexes = [heading_texts.index(heading) for heading in headings]
    assert heading_indexes == sorted(heading_indexes)


def test_external_menu_text_is_not_interpreted_as_slack_markup():
    menu = DailyMenu(
        date(2026, 7, 29),
        (
            MenuSection(
                "*R&D* <본관>",
                "_중식_",
                ("<!here> & 생선", "`특식` ~한정~"),
            ),
        ),
        "주간식단표",
        "https://example.test/notice",
    )

    payload = format_slack_payload(menu)

    assert payload["mrkdwn"] is False
    assert "*R&D* <본관> · _중식_" in payload["text"]
    assert payload["blocks"][1] == {
        "type": "rich_text",
        "elements": [
            {
                "type": "rich_text_section",
                "elements": [
                    {
                        "type": "text",
                        "text": "*R&D* <본관> · _중식_",
                        "style": {"bold": True},
                    }
                ],
            }
        ],
    }
    assert payload["blocks"][2] == {
        "type": "section",
        "text": {
            "type": "plain_text",
            "text": "• <!here> & 생선",
            "emoji": True,
        },
    }
    assert payload["blocks"][3] == {
        "type": "section",
        "text": {
            "type": "plain_text",
            "text": "• `특식` ~한정~",
            "emoji": True,
        },
    }


def _delivery_error(cause, *, stage="prepare", **kwargs):
    error = DeliveryError("wrapper", failure=DeliveryFailure(stage=stage, **kwargs))
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    ("error", "summary"),
    [
        (
            CollectionError("timeout", failure=HttpFailure(kind="connection")),
            "국회도서관 사이트에 연결하지 못했습니다.",
        ),
        (
            CollectionError("unavailable", failure=HttpFailure(kind="http", status=503)),
            "국회도서관 사이트가 응답하지 않았습니다.",
        ),
        (
            CollectionError("too many requests", failure=HttpFailure(kind="http", status=429)),
            "국회도서관 사이트가 응답하지 않았습니다.",
        ),
        (
            CollectionError("missing attachment"),
            "국회도서관 사이트에서 식단 공지를 가져오지 못했습니다.",
        ),
        (MenuParseError("missing menu"), "오늘 식단을 공지에서 찾지 못했습니다."),
        (
            NanetMenuError("missing settings"),
            "봇 설정에 문제가 있습니다. 관리자 확인이 필요합니다.",
        ),
        (SlackError("channel unavailable"), "Slack에 식단을 올리는 중 문제가 생겼습니다."),
        (RuntimeError("unexpected"), "알 수 없는 오류로 식단을 보내지 못했습니다."),
    ],
)
def test_describe_failure_summaries(error, summary):
    describe_failure = getattr(formatter, "describe_failure", None)
    assert describe_failure is not None
    assert describe_failure(error)[0] == summary
    assert describe_failure(_delivery_error(error))[0] == summary
    assert describe_failure(_delivery_error(error, stage="post"))[0] == (
        "Slack에 식단을 올리는 중 문제가 생겼습니다."
    )


@pytest.mark.parametrize(
    ("causes", "summary"),
    [
        (
            (HttpFailure(kind="connection"), HttpFailure(kind="connection")),
            "국회도서관 사이트에 연결하지 못했습니다.",
        ),
        (
            (HttpFailure(kind="http", status=429), HttpFailure(kind="http", status=503)),
            "국회도서관 사이트가 응답하지 않았습니다.",
        ),
        (
            (HttpFailure(kind="connection"), HttpFailure(kind="http", status=503)),
            "국회도서관 사이트에서 식단 공지를 가져오지 못했습니다.",
        ),
    ],
)
def test_describe_failure_groups_collection_causes(causes, summary):
    error = MenuParseError(
        "no menu",
        causes=tuple(CollectionError("request failed", failure=failure) for failure in causes),
    )
    describe_failure = getattr(formatter, "describe_failure", None)
    assert describe_failure is not None
    assert describe_failure(_delivery_error(error))[0] == summary


def test_detail_strips_url_and_limits_150():
    url = "https://www.nanet.go.kr/secret/path?token=hidden"
    error = CollectionError(
        f"HTTP 요청 실패(ConnectTimeout): {url}",
        failure=HttpFailure(kind="connection", exception_type="ConnectTimeout", attempts=2),
    )
    describe_failure = getattr(formatter, "describe_failure", None)
    assert describe_failure is not None
    assert describe_failure(_delivery_error(error))[1] == (
        "기술 정보: ConnectTimeout · www.nanet.go.kr · 2회 시도"
    )

    message = f"요청 주소: {url}\n" + "오류 " * 100
    detail = describe_failure(RuntimeError(message))[1]
    assert len(detail) == 150
    assert detail.startswith("기술 정보: RuntimeError · 요청 주소: www.nanet.go.kr 오류")
    assert "https://" not in detail and "token=hidden" not in detail
    assert "\n" not in detail


def test_header_uses_korean_date():
    payload = format_failure_alert_payload(date(2025, 12, 10), MenuParseError("missing menu"))
    assert payload["blocks"][0] == {
        "type": "header",
        "text": {
            "type": "plain_text",
            "text": "⚠️ 12월 10일(수) 식단 알림을 보내지 못했습니다",
            "emoji": True,
        },
    }
    assert payload["text"].splitlines()[0] == "⚠️ 12월 10일(수) 식단 알림을 보내지 못했습니다"


def test_retry_button_and_hint_block_id():
    target = date(2026, 12, 10)
    payload = format_failure_alert_payload(
        target, CollectionError("수집 실패"), retry_date=target, retry_allowed=True
    )

    hint = "다시 보내기를 누르면 식단을 다시 가져와 이 채널에 올립니다."
    assert payload["blocks"][2] == {
        "type": "context",
        "block_id": "nanet_retry_hint",
        "elements": [{"type": "mrkdwn", "text": hint}],
    }
    assert payload["blocks"][3] == {
        "type": "actions",
        "elements": [
            {
                "type": "button",
                "text": {"type": "plain_text", "text": "다시 보내기", "emoji": True},
                "action_id": "retry_daily_menu",
                "value": "2026-12-10",
                "style": "primary",
            }
        ],
    }
    assert hint not in payload["text"]


def test_note_section_and_no_button():
    target = date(2026, 12, 10)
    note = "자동 재시도 설정에 문제가 있어 관리자 확인이 필요합니다."
    options = {"retry_date": target, "retry_url": "https://example.test/retry", "note": note}
    assert "note" in signature(format_failure_alert_payload).parameters
    payload = format_failure_alert_payload(target, CollectionError("수집 실패"), **options)
    assert [block["type"] for block in payload["blocks"]] == [
        "header",
        "section",
        "section",
        "context",
    ]
    assert payload["blocks"][2]["text"] == {"type": "plain_text", "text": note}
    assert payload["text"].splitlines()[2] == note


@pytest.mark.parametrize(
    ("total", "count_copy"), [(3, "식단 메시지 3개 중 1개만"), (None, "식단 메시지 중 1개만")]
)
def test_partial_post_copy_and_tech_line(total, count_copy):
    error = _delivery_error(
        SlackError("post failed"),
        stage="post",
        posted_count=1,
        total_count=total,
        payload_index=2,
        message_timestamps=("123.456",),
        outcome_unknown=True,
    )
    payload = format_failure_alert_payload(
        date(2026, 12, 10), error, delivery_failure=error.failure
    )
    guidance = (
        f"{count_copy} 올라갔습니다. 중복 게시를 막기 위해 다시 보내기 버튼은 없습니다. "
        "채널을 확인한 뒤 관리자에게 알려 주세요."
    )
    assert payload["blocks"][2]["text"]["text"] == guidance
    detail = "기술 정보: SlackError · post failed · 단계 post · 위치 2 · ts 123.456"
    assert payload["blocks"][-1] == {
        "type": "context",
        "elements": [{"type": "plain_text", "text": detail}],
    }
    assert payload["text"].splitlines()[-2:] == [guidance, detail]


def test_outcome_unknown_copy():
    error = _delivery_error(SlackError("timeout"), stage="post", outcome_unknown=True)
    payload = format_failure_alert_payload(
        date(2026, 12, 10), error, delivery_failure=error.failure
    )
    assert payload["blocks"][2]["text"]["text"] == (
        "Slack 전송 결과를 확인하지 못했습니다. 채널을 확인한 뒤 관리자에게 알려 주세요."
    )


def test_webhook_copy():
    run_url = "https://github.com/example/nanet-menu-bot/actions/runs/1234"
    retry_url = "https://github.com/example/nanet-menu-bot/actions/workflows/daily-menu.yml"
    payload = format_failure_alert_payload(
        date(2026, 12, 10), MenuParseError("식단 조회 실패"), run_url, retry_url, retry_allowed=True
    )

    assert payload["mrkdwn"] is False
    assert payload["blocks"][1]["text"] == {
        "type": "plain_text",
        "text": "오늘 식단을 공지에서 찾지 못했습니다.",
    }
    instructions = "실행 화면에서 dry_run 체크를 해제한 뒤 실행하세요."
    assert payload["blocks"][2]["elements"] == [{"type": "mrkdwn", "text": instructions}]
    button = payload["blocks"][3]["elements"][0]
    assert button["text"]["text"] == "GitHub에서 다시 실행"
    assert button["url"] == retry_url
    assert "action_id" not in button
    assert payload["blocks"][4]["elements"] == [
        {"type": "mrkdwn", "text": f"<{run_url}|실행 기록 보기>"}
    ]
    assert payload["text"].splitlines()[-2:] == [
        f"실행 기록 보기: {run_url}",
        "기술 정보: MenuParseError · 식단 조회 실패",
    ]
    assert instructions not in payload["text"]
    assert retry_url not in payload["text"]


def test_payload_passes_validate_retry_message():
    target = date(2026, 12, 10)
    assert "note" in signature(format_failure_alert_payload).parameters
    payload = format_failure_alert_payload(
        target,
        CollectionError("수집 실패"),
        run_url="https://example.test/run",
        retry_url="https://example.test/retry",
        retry_date=target,
        retry_allowed=True,
        note="가" * 3001,
    )

    validate_retry_message(payload)
    assert len(payload["blocks"]) <= 50
    for block in payload["blocks"]:
        if block["type"] == "header":
            assert len(block["text"]["text"]) <= 150
        elif block["type"] == "section":
            assert len(block["text"]["text"]) <= 3000


def test_large_menu_is_split_without_cutting_sections():
    menu = DailyMenu(
        date(2026, 7, 29),
        tuple(
            MenuSection(f"{index}식당", "중식", tuple(f"{index}-{item}" for item in range(8)))
            for index in range(1, 9)
        ),
        "주간식단표",
        "https://example.test/notice",
    )

    payloads = format_slack_payloads(menu)

    assert len(payloads) == 2
    assert all(len(payload["blocks"]) <= 50 for payload in payloads)
    for index in range(1, 9):
        section_heading = f"{index}식당 · 중식"
        assert sum(section_heading in payload["text"] for payload in payloads) == 1


def test_unknown_delivery_suppresses_retry_arguments():
    payload = format_failure_alert_payload(
        date(2026, 7, 29),
        RuntimeError("unknown"),
        retry_date=date(2026, 7, 29),
        retry_url="https://example.test/retry",
    )
    assert not any(block["type"] == "actions" for block in payload["blocks"])
    assert "https://example.test/retry" not in payload["text"]
    assert payload["blocks"][2]["text"]["text"] == "채널을 확인한 뒤 관리자에게 알려 주세요."
