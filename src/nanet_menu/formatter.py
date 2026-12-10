import re
from collections.abc import Mapping
from datetime import date
from typing import TypedDict
from urllib.parse import urlsplit

from nanet_menu.errors import (
    CollectionError,
    DeliveryError,
    DeliveryFailure,
    MenuParseError,
    NanetMenuError,
    SlackError,
)
from nanet_menu.models import DailyMenu

_WEEKDAYS = "월화수목금토일"
_SECTION_PRIORITY = {
    ("박물관식당", "중식"): 0,
    ("도서관식당", "중식"): 1,
    ("도서관식당", "석식"): 2,
}
_MAX_BLOCKS = 50
_URL = re.compile(r"""[A-Za-z][A-Za-z0-9+.-]*://[^\s<>"'|]+""")
_CONNECTION_SUMMARY = "국회도서관 사이트에 연결하지 못했습니다."
_HTTP_SUMMARY = "국회도서관 사이트가 응답하지 않았습니다."
_COLLECTION_SUMMARY = "국회도서관 사이트에서 식단 공지를 가져오지 못했습니다."
_SLACK_SUMMARY = "Slack에 식단을 올리는 중 문제가 생겼습니다."
_ADMIN_GUIDANCE = "채널을 확인한 뒤 관리자에게 알려 주세요."
RETRY_HINT_BLOCK_ID = "nanet_retry_hint"
RETRY_HINT_TEXT = "다시 보내기를 누르면 식단을 다시 가져와 이 채널에 올립니다."
LEGACY_RETRY_HINT_TEXT = "버튼을 누르면 실패한 날짜의 식단을 다시 수집하고 전송합니다."


class SlackPayload(TypedDict):
    text: str
    mrkdwn: bool
    blocks: list[dict[str, object]]


def _collection_summary(error: CollectionError) -> str:
    failure = error.failure
    if failure is not None:
        if failure.kind == "connection":
            return _CONNECTION_SUMMARY
        if failure.status is not None and (failure.status == 429 or failure.status >= 500):
            return _HTTP_SUMMARY
    return _COLLECTION_SUMMARY


def _failure_summary(root: BaseException) -> str:
    if isinstance(root, SlackError):
        return _SLACK_SUMMARY
    if isinstance(root, CollectionError):
        return _collection_summary(root)
    if isinstance(root, MenuParseError):
        collection_causes = [cause for cause in root.causes if isinstance(cause, CollectionError)]
        if collection_causes and len(collection_causes) == len(root.causes):
            summaries = {_collection_summary(cause) for cause in collection_causes}
            return summaries.pop() if len(summaries) == 1 else _COLLECTION_SUMMARY
        return "오늘 식단을 공지에서 찾지 못했습니다."
    if type(root) is NanetMenuError:
        return "봇 설정에 문제가 있습니다. 관리자 확인이 필요합니다."
    return "알 수 없는 오류로 식단을 보내지 못했습니다."


def _url_host(match: re.Match[str]) -> str:
    try:
        return urlsplit(match[0]).hostname or ""
    except ValueError:
        return ""


def describe_failure(error: BaseException) -> tuple[str, str]:
    delivery = error.failure if isinstance(error, DeliveryError) else None
    post_stage = delivery if delivery is not None and delivery.stage != "prepare" else None
    root = (error.__cause__ or error) if isinstance(error, DeliveryError) else error
    summary = _SLACK_SUMMARY if post_stage is not None else _failure_summary(root)

    failure = root.failure if isinstance(root, CollectionError) else None
    message = str(root)
    parts = [(failure.exception_type if failure else None) or type(root).__name__]
    if failure is not None:
        hosts = dict.fromkeys(filter(None, (_url_host(match) for match in _URL.finditer(message))))
        parts.extend(hosts)
        if failure.attempts >= 1:
            parts.append(f"{failure.attempts}회 시도")
    else:
        sanitized = " ".join(_URL.sub(_url_host, message).split())
        if sanitized:
            parts.append(sanitized)
    if post_stage is not None:
        parts.append(f"단계 {post_stage.stage}")
        if post_stage.payload_index is not None:
            parts.append(f"위치 {post_stage.payload_index}")
        if post_stage.message_timestamps:
            parts.append("ts " + ", ".join(post_stage.message_timestamps))
    return summary, ("기술 정보: " + " · ".join(parts))[:150]


def format_failure_alert_payload(
    target: date,
    error: BaseException,
    run_url: str | None = None,
    retry_url: str | None = None,
    retry_date: date | None = None,
    retry_allowed: bool = False,
    delivery_failure: DeliveryFailure | None = None,
    *,
    note: str | None = None,
) -> SlackPayload:
    summary, detail = describe_failure(error)
    korean_date = f"{target.month}월 {target.day}일({_WEEKDAYS[target.weekday()]})"
    title = f"⚠️ {korean_date} 식단 알림을 보내지 못했습니다"
    lines = [title]
    blocks: list[dict[str, object]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": title, "emoji": True},
        },
    ]

    def add_section(text: str) -> None:
        lines.append(text)
        blocks.append({"type": "section", "text": {"type": "plain_text", "text": text}})

    add_section(summary)
    if note:
        add_section(note[:3000])
    if retry_allowed and retry_date:
        blocks.extend(
            [
                {
                    "type": "context",
                    "block_id": RETRY_HINT_BLOCK_ID,
                    "elements": [{"type": "mrkdwn", "text": RETRY_HINT_TEXT}],
                },
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "다시 보내기", "emoji": True},
                            "action_id": "retry_daily_menu",
                            "value": retry_date.isoformat(),
                            "style": "primary",
                        }
                    ],
                },
            ]
        )
    if retry_allowed and retry_url:
        blocks.extend(
            [
                {
                    "type": "context",
                    "elements": [
                        {
                            "type": "mrkdwn",
                            "text": "실행 화면에서 dry_run 체크를 해제한 뒤 실행하세요.",
                        }
                    ],
                },
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {
                                "type": "plain_text",
                                "text": "GitHub에서 다시 실행",
                                "emoji": True,
                            },
                            "url": retry_url,
                            "style": "primary",
                        }
                    ],
                },
            ]
        )
    if not retry_allowed:
        if delivery_failure is None and isinstance(error, DeliveryError):
            delivery_failure = error.failure
        if delivery_failure is not None and delivery_failure.posted_count >= 1:
            total = delivery_failure.total_count
            count = f" {total}개" if total is not None else ""
            add_section(
                f"식단 메시지{count} 중 {delivery_failure.posted_count}개만 올라갔습니다. "
                f"중복 게시를 막기 위해 다시 보내기 버튼은 없습니다. {_ADMIN_GUIDANCE}"
            )
        elif (
            delivery_failure is not None
            and delivery_failure.outcome_unknown
            or isinstance(error, SlackError)
            and error.outcome_unknown
        ):
            add_section(f"Slack 전송 결과를 확인하지 못했습니다. {_ADMIN_GUIDANCE}")
        elif not note:
            add_section(_ADMIN_GUIDANCE)
    if run_url:
        lines.append(f"실행 기록 보기: {run_url}")
        blocks.append(
            {
                "type": "context",
                "elements": [{"type": "mrkdwn", "text": f"<{run_url}|실행 기록 보기>"}],
            }
        )
    lines.append(detail)
    blocks.append({"type": "context", "elements": [{"type": "plain_text", "text": detail}]})
    return {"text": "\n".join(lines), "mrkdwn": False, "blocks": blocks}


def format_slack_payloads(
    menu: DailyMenu,
    image_urls: Mapping[str, str] | None = None,
) -> list[SlackPayload]:
    target = menu.menu_date
    title = f"🍽️ {target.month}월 {target.day}일 {_WEEKDAYS[target.weekday()]}요일 국회도서관 식단"
    sections = sorted(
        menu.sections,
        key=lambda section: _SECTION_PRIORITY.get(
            (section.restaurant, section.meal),
            len(_SECTION_PRIORITY),
        ),
    )
    section_groups: list[tuple[list[str], list[dict[str, object]]]] = []
    for section in sections:
        heading = f"{section.restaurant} · {section.meal}"
        if section.calories:
            calories = " / ".join(f"{value:,}" for value in section.calories)
            heading = f"{heading} · {calories} kcal"
        lines = [
            heading,
            *(f"- {item}" for item in section.items),
        ]
        blocks: list[dict[str, object]] = [
            {
                "type": "rich_text",
                "elements": [
                    {
                        "type": "rich_text_section",
                        "elements": [
                            {
                                "type": "text",
                                "text": heading,
                                "style": {"bold": True},
                            }
                        ],
                    },
                ],
            }
        ]
        for item in section.items:
            item_block: dict[str, object] = {
                "type": "section",
                "text": {
                    "type": "plain_text",
                    "text": f"• {item}",
                    "emoji": True,
                },
            }
            image_url = image_urls.get(item) if image_urls else None
            if image_url:
                item_block["accessory"] = {
                    "type": "image",
                    "image_url": image_url,
                    "alt_text": f"{item} 이미지",
                }
            blocks.append(item_block)
        section_groups.append((lines, blocks))

    chunks: list[list[tuple[list[str], list[dict[str, object]]]]] = [[]]
    block_count = 2
    for group in section_groups:
        group_size = len(group[1]) + (1 if chunks[-1] else 0)
        if chunks[-1] and block_count + group_size > _MAX_BLOCKS:
            chunks.append([])
            block_count = 2
            group_size = len(group[1])
        if block_count + group_size > _MAX_BLOCKS:
            raise ValueError("하나의 식당·식사 구분이 Slack 50블록 제한을 초과합니다.")
        chunks[-1].append(group)
        block_count += group_size

    payloads: list[SlackPayload] = []
    for index, chunk in enumerate(chunks, start=1):
        chunk_title = f"{title} ({index}/{len(chunks)})" if len(chunks) > 1 else title
        lines = [chunk_title]
        blocks: list[dict[str, object]] = [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": chunk_title,
                    "emoji": True,
                },
            }
        ]
        for group_index, (section_lines, section_blocks) in enumerate(chunk):
            lines.extend(["", *section_lines])
            if group_index:
                blocks.append({"type": "divider"})
            blocks.extend(section_blocks)
        lines.extend(["", f"주간식단표 원문 보기: {menu.source_url}"])
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": f"<{menu.source_url}|주간식단표 원문 보기>",
                    }
                ],
            }
        )
        payloads.append({"text": "\n".join(lines), "mrkdwn": False, "blocks": blocks})
    return payloads


def format_slack_payload(
    menu: DailyMenu,
    image_urls: Mapping[str, str] | None = None,
) -> SlackPayload:
    payloads = format_slack_payloads(menu, image_urls)
    if len(payloads) != 1:
        raise ValueError("식단이 여러 Slack 메시지로 분할되었습니다.")
    return payloads[0]
