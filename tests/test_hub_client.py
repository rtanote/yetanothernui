import json
from unittest.mock import MagicMock, patch

import requests as req

from light_controller.config import HubConfig
from light_controller.hub_client import HubClient


def make_client(tmp_path, retry_backoff: float = 0.0, **kwargs) -> HubClient:
    defaults = {
        "enabled": True,
        "url": "https://example.test/secret-path",
        "ingest_token": "ingest-tok",
        "outbox": str(tmp_path / "outbox.sqlite"),
    }
    defaults.update(kwargs)
    # No hold-off by default, so a test can retry in the same millisecond
    return HubClient(HubConfig(**defaults), retry_backoff=retry_backoff)


def sent_events(mock_post):
    """Every batch that reached the wire, as lists of records."""
    return [
        json.loads(call.kwargs["data"].decode("utf-8"))["events"]
        for call in mock_post.call_args_list
    ]


def ok():
    return MagicMock(status_code=200)


@patch("light_controller.hub_client.requests.post")
def test_record_ships_it_and_empties_the_outbox(mock_post, tmp_path):
    mock_post.return_value = ok()
    client = make_client(tmp_path)

    client.record("heartbeat", ble_connected=True, lux=120, in_judge_period=False)

    assert client.outbox.count() == 0
    call = mock_post.call_args
    assert call.args[0] == "https://example.test/secret-path/ingest"
    assert call.kwargs["headers"]["Authorization"] == "Bearer ingest-tok"
    (event,) = sent_events(mock_post)[0]
    assert event["type"] == "heartbeat"
    assert event["lux"] == 120
    assert event["app_version"]
    # An offset is required; the hub rejects a naive timestamp
    assert event["ts"][-6] in "+-"


@patch("light_controller.hub_client.requests.post")
def test_unreachable_hub_queues_and_resends_the_same_id(mock_post, tmp_path):
    mock_post.side_effect = req.ConnectionError("no route")
    client = make_client(tmp_path)

    event_id = client.record("light_state", state="off", lux=3)
    assert client.outbox.count() == 1

    mock_post.side_effect = None
    mock_post.return_value = ok()
    assert client.flush() is True
    assert client.outbox.count() == 0

    # Same id on the resend: that is what makes the hub ignore a duplicate
    (event,) = sent_events(mock_post)[-1]
    assert event["id"] == event_id


@patch("light_controller.hub_client.requests.post")
def test_a_failed_send_holds_off_instead_of_stalling_every_record(mock_post, tmp_path):
    mock_post.side_effect = req.ConnectionError("no route")
    client = make_client(tmp_path, retry_backoff=60.0)

    client.record("heartbeat", lux=1)
    assert mock_post.call_count == 1

    # Each later record would otherwise wait out a connection timeout of its own
    # -- including the one written just before the LINE notification
    client.record("light_state", state="off", lux=0)
    client.record("error", kind="x", message="y")
    assert mock_post.call_count == 1
    assert client.outbox.count() == 3

    client._retry_after = 0.0
    mock_post.side_effect = None
    mock_post.return_value = ok()
    assert client.flush() is True
    assert client.outbox.count() == 0


@patch("light_controller.hub_client.requests.post")
def test_batches_stay_under_the_byte_limit_and_go_oldest_first(mock_post, tmp_path):
    limit = 400
    mock_post.side_effect = req.ConnectionError("offline")
    client = make_client(tmp_path, max_batch_bytes=limit)

    ids = [client.record("light_state", state="on", lux=i) for i in range(8)]
    assert client.outbox.count() == 8

    # Only what goes out once the hub answers again counts; the failed attempts
    # while queueing are on the mock too
    mock_post.reset_mock()
    mock_post.side_effect = None
    mock_post.return_value = ok()
    assert client.flush() is True
    assert client.outbox.count() == 0

    batches = sent_events(mock_post)
    assert len(batches) > 1, "the limit should have forced more than one batch"
    for call in mock_post.call_args_list:
        body = call.kwargs["data"]
        assert body.startswith(b'{"events":[')
        assert len(body) <= limit
    assert [e["id"] for batch in batches for e in batch] == ids


@patch("light_controller.hub_client.requests.post")
def test_a_rejected_batch_is_dropped_rather_than_retried_forever(mock_post, tmp_path):
    mock_post.return_value = MagicMock(
        status_code=400, text='{"error":"unknown type","index":0}'
    )
    client = make_client(tmp_path)

    client.record("heartbeat", lux=1)

    # The hub keeps whatever was valid; a record it refuses would otherwise
    # block every later record behind it
    assert client.outbox.count() == 0


@patch("light_controller.hub_client.requests.post")
def test_404_keeps_everything_queued(mock_post, tmp_path):
    mock_post.return_value = MagicMock(status_code=404, text="Not Found")
    client = make_client(tmp_path)

    client.record("heartbeat", lux=1)

    # Wrong token or wrong path: a human has to fix it, so nothing is thrown away
    assert client.outbox.count() == 1


@patch("light_controller.hub_client.requests.post")
def test_a_record_too_big_for_one_batch_is_dropped(mock_post, tmp_path):
    mock_post.return_value = ok()
    client = make_client(tmp_path, max_batch_bytes=64)

    client.record("error", kind="x", message="y" * 200)

    assert client.outbox.count() == 0
    assert mock_post.call_count == 0


@patch("light_controller.hub_client.requests.post")
def test_unsynced_clock_is_reported(mock_post, tmp_path):
    mock_post.return_value = ok()
    client = make_client(tmp_path)

    with patch("light_controller.hub_client.subprocess.run") as run:
        run.return_value = MagicMock(stdout="no\n")
        client.record("heartbeat", lux=1)

    (event,) = sent_events(mock_post)[0]
    assert event["ntp_synced"] is False


@patch("light_controller.hub_client.requests.post")
def test_missing_timedatectl_reports_synced(mock_post, tmp_path):
    mock_post.return_value = ok()
    client = make_client(tmp_path)

    with patch("light_controller.hub_client.subprocess.run") as run:
        run.side_effect = FileNotFoundError("timedatectl")
        client.record("heartbeat", lux=1)

    (event,) = sent_events(mock_post)[0]
    assert event["ntp_synced"] is True


@patch("light_controller.hub_client.requests.post")
def test_disabled_hub_records_nothing(mock_post, tmp_path):
    client = make_client(tmp_path, enabled=False)

    assert client.record("heartbeat", lux=1) is None
    assert client.outbox.count() == 0
    assert mock_post.call_count == 0
