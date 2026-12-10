import sys
from datetime import date
from unittest.mock import Mock

import pytest

from nanet_menu import __main__, slack
from nanet_menu.errors import DeliveryError, DeliveryFailure, MenuParseError


@pytest.fixture
def failure_alerts(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["nanet-menu", "--date", "2026-07-29"])
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-bot-token")
    monkeypatch.setenv("SLACK_CHANNEL_ID", "C12345")
    monkeypatch.setenv("SLACK_ALERT_WEBHOOK_URL", "https://example.test/webhook")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/nanet-menu-bot")
    monkeypatch.setenv("GITHUB_RUN_ID", "1234")

    def fail_run(target: date, *, dry_run: bool):
        raise DeliveryError(
            "prepare", failure=DeliveryFailure(stage="prepare", pre_send_confirmed=True)
        )

    alerts = Mock()
    monkeypatch.setattr(__main__, "run", fail_run)
    monkeypatch.setattr(slack, "post_message_to_slack", alerts.channel)
    monkeypatch.setattr(__main__, "post_to_slack", alerts.webhook)
    return alerts


def test_failed_send_posts_alert_to_separate_webhook(monkeypatch):
    alert_webhook = "https://hooks.slack.test/services/ALERT/SECRET"
    monkeypatch.setattr(
        sys,
        "argv",
        ["nanet-menu", "--date", "2026-07-29"],
    )
    monkeypatch.setenv("SLACK_ALERT_WEBHOOK_URL", alert_webhook)
    monkeypatch.delenv("SLACK_BOT_TOKEN", raising=False)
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


def test_channel_alert_with_button_on_pre_send(failure_alerts):
    assert __main__.main() == 1

    failure_alerts.channel.assert_called_once()
    token, channel, payload = failure_alerts.channel.call_args.args
    assert (token, channel) == ("test-bot-token", "C12345")
    [actions] = [block for block in payload["blocks"] if block["type"] == "actions"]
    [button] = actions["elements"]
    assert button["action_id"] == "retry_daily_menu"
    assert button["value"] == "2026-07-29"


def test_channel_alert_without_button_post_send(monkeypatch, failure_alerts):
    def fail_run(target: date, *, dry_run: bool):
        raise DeliveryError("lost", failure=DeliveryFailure(stage="post", outcome_unknown=True))

    monkeypatch.setattr(__main__, "run", fail_run)

    assert __main__.main() == 1

    failure_alerts.channel.assert_called_once()
    payload = failure_alerts.channel.call_args.args[2]
    assert not any(block["type"] == "actions" for block in payload["blocks"])
    assert "Slack 전송 결과를 확인하지 못했습니다." in payload["text"]


@pytest.mark.parametrize("missing", ["SLACK_BOT_TOKEN", "SLACK_CHANNEL_ID"])
def test_channel_alert_skipped_without_tokens(monkeypatch, failure_alerts, missing):
    monkeypatch.delenv(missing)

    assert __main__.main() == 1

    failure_alerts.channel.assert_not_called()
    failure_alerts.webhook.assert_called_once()


def test_dry_run_sends_no_alerts(monkeypatch, failure_alerts):
    monkeypatch.setattr(sys, "argv", [*sys.argv, "--dry-run"])

    assert __main__.main() == 1

    assert failure_alerts.mock_calls == []


def test_webhook_still_sent(failure_alerts):
    assert __main__.main() == 1

    assert [invocation[0] for invocation in failure_alerts.mock_calls] == ["channel", "webhook"]


def test_channel_alert_includes_run_link(failure_alerts):
    assert __main__.main() == 1

    failure_alerts.channel.assert_called_once()
    payload = failure_alerts.channel.call_args.args[2]
    assert any(
        element.get("text")
        == "<https://github.com/example/nanet-menu-bot/actions/runs/1234|실행 기록 보기>"
        for block in payload["blocks"]
        if block["type"] == "context"
        for element in block["elements"]
    )


def test_webhook_still_sent_when_channel_alert_raises(failure_alerts, caplog):
    url = "https://example.test/private"
    token = "test-bot-token"
    failure_alerts.channel.side_effect = RuntimeError(f"{url} {token}")

    assert __main__.main() == 1

    assert [invocation[0] for invocation in failure_alerts.mock_calls] == ["channel", "webhook"]
    assert "채널 실패 알림 전송 실패" in caplog.text
    assert url not in caplog.text
    assert token not in caplog.text


def test_cli_retry_link_requires_confirmed_pre_send_failure(monkeypatch):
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
