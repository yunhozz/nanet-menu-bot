import sys
from datetime import date

from nanet_menu import __main__
from nanet_menu.errors import MenuParseError


def test_failed_send_posts_alert_to_separate_webhook(monkeypatch):
    alert_webhook = "https://hooks.slack.test/services/ALERT/SECRET"
    monkeypatch.setattr(
        sys,
        "argv",
        ["nanet-menu", "--date", "2026-07-29"],
    )
    monkeypatch.setenv("SLACK_ALERT_WEBHOOK_URL", alert_webhook)
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/nanet-menu-bot")
    monkeypatch.setenv("GITHUB_RUN_ID", "1234")

    def fail_run(target: date, *, dry_run: bool):
        raise MenuParseError("식단을 찾지 못했습니다.")

    sent = []
    monkeypatch.setattr(__main__, "run", fail_run)
    monkeypatch.setattr(
        __main__,
        "post_to_slack",
        lambda webhook_url, payload: sent.append((webhook_url, payload)),
    )

    assert __main__.main() == 1
    assert sent[0][0] == alert_webhook
    assert sent[0][1]["mrkdwn"] is False
    assert sent[0][1]["text"].splitlines()[:2] == [
        "⚠️ 7월 29일(수) 식단 알림을 보내지 못했습니다",
        "오늘 식단을 공지에서 찾지 못했습니다.",
    ]
    assert sent[0][1]["blocks"][-2]["elements"][0]["text"] == (
        "<https://github.com/example/nanet-menu-bot/actions/runs/1234|실행 기록 보기>"
    )


def test_failed_dry_run_does_not_post_alert(monkeypatch):
    monkeypatch.setattr(
        sys,
        "argv",
        ["nanet-menu", "--date", "2026-07-29", "--dry-run"],
    )
    monkeypatch.setenv(
        "SLACK_ALERT_WEBHOOK_URL",
        "https://hooks.slack.test/services/ALERT/SECRET",
    )

    def fail_run(target: date, *, dry_run: bool):
        raise MenuParseError("식단을 찾지 못했습니다.")

    monkeypatch.setattr(__main__, "run", fail_run)
    monkeypatch.setattr(
        __main__,
        "post_to_slack",
        lambda *args: raise_if_called(),
    )

    assert __main__.main() == 1


def raise_if_called():
    raise AssertionError("dry-run failure must not send a Slack alert")


def test_cli_retry_link_requires_confirmed_pre_send_failure(monkeypatch):
    from nanet_menu.errors import DeliveryError, DeliveryFailure

    sent = []
    monkeypatch.setenv("SLACK_ALERT_WEBHOOK_URL", "https://example.test/webhook")
    monkeypatch.setattr(__main__, "post_to_slack", lambda url, payload: sent.append(payload))
    target = date(2026, 7, 29)
    __main__._post_failure_alert(target, MenuParseError("unknown"))
    __main__._post_failure_alert(
        target,
        DeliveryError("prepare", failure=DeliveryFailure(stage="prepare", pre_send_confirmed=True)),
    )
    assert not any(block["type"] == "actions" for block in sent[0]["blocks"])
    assert sent[0]["blocks"][1]["text"]["text"] == "오늘 식단을 공지에서 찾지 못했습니다."
    blocks = sent[1]["blocks"]
    assert blocks[2]["elements"][0]["text"] == "실행 화면에서 dry_run 체크를 해제한 뒤 실행하세요."
    assert blocks[3]["elements"][0]["text"]["text"] == "GitHub에서 다시 실행"


def test_cli_unknown_delivery_shows_guidance_in_blocks(monkeypatch):
    from nanet_menu.errors import DeliveryError, DeliveryFailure

    sent = []
    monkeypatch.setenv("SLACK_ALERT_WEBHOOK_URL", "https://example.test/webhook")
    monkeypatch.setattr(__main__, "post_to_slack", lambda url, payload: sent.append(payload))
    failure = DeliveryFailure(stage="post", total_count=2, payload_index=1, outcome_unknown=True)
    __main__._post_failure_alert(date(2026, 7, 29), DeliveryError("lost", failure=failure))
    blocks = sent[0]["blocks"]
    assert blocks[2]["text"]["text"] == (
        "Slack 전송 결과를 확인하지 못했습니다. 채널을 확인한 뒤 관리자에게 알려 주세요."
    )
    assert not any(block["type"] == "actions" for block in blocks)
