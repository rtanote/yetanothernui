from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

from light_controller.config import NotificationConfig
from light_controller.notifier import LineNotifier


def make_notifier(**kwargs) -> LineNotifier:
    defaults = {"channel_access_token": "tok", "user_id": "U123", "cooldown": 600}
    defaults.update(kwargs)
    return LineNotifier(NotificationConfig(**defaults))


@patch("light_controller.notifier.requests.post")
def test_notify_sends_push_message(mock_post):
    mock_post.return_value = MagicMock(status_code=200)
    notifier = make_notifier()
    assert notifier.notify("good night") is True

    _, kwargs = mock_post.call_args
    assert kwargs["headers"]["Authorization"] == "Bearer tok"
    assert kwargs["json"]["to"] == "U123"
    assert kwargs["json"]["messages"][0]["text"] == "good night"


@patch("light_controller.notifier.requests.post")
def test_cooldown_suppresses_second_notification(mock_post):
    mock_post.return_value = MagicMock(status_code=200)
    notifier = make_notifier()
    t0 = datetime(2026, 8, 1, 3, 0)
    assert notifier.notify("first", now=t0) is True
    assert notifier.notify("second", now=t0 + timedelta(seconds=300)) is False
    assert notifier.notify("third", now=t0 + timedelta(seconds=600)) is True
    assert mock_post.call_count == 2


@patch("light_controller.notifier.requests.post")
def test_api_failure_returns_false_and_keeps_cooldown_open(mock_post):
    import requests as req

    mock_post.side_effect = req.ConnectionError("boom")
    notifier = make_notifier()
    t0 = datetime(2026, 8, 1, 3, 0)
    assert notifier.notify("msg", now=t0) is False
    # Failure should not start the cooldown
    assert notifier.can_notify(t0 + timedelta(seconds=1))


def test_missing_credentials():
    notifier = make_notifier(channel_access_token="", user_id="")
    assert notifier.notify("msg") is False


@patch("light_controller.notifier.requests.post")
def test_stateless_token_issued_from_channel_id_and_secret(mock_post):
    token_resp = MagicMock(status_code=200)
    token_resp.json.return_value = {"access_token": "stateless-tok", "expires_in": 900}
    push_resp = MagicMock(status_code=200)
    mock_post.side_effect = [token_resp, push_resp]

    notifier = make_notifier(
        channel_access_token="", channel_id="12345", channel_secret="sec"
    )
    assert notifier.notify("good night") is True

    token_call, push_call = mock_post.call_args_list
    assert token_call.kwargs["data"]["grant_type"] == "client_credentials"
    assert token_call.kwargs["data"]["client_id"] == "12345"
    assert push_call.kwargs["headers"]["Authorization"] == "Bearer stateless-tok"
