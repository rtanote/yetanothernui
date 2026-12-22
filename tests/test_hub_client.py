import asyncio
import json
import subprocess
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
def test_records_from_a_worker_thread(mock_post, tmp_path):
    """The hub is written to from asyncio.to_thread, never from the thread that
    opened the database. SQLite refuses that by default, and because the
    heartbeat task is not awaited the refusal would be swallowed whole."""
    mock_post.return_value = ok()
    client = make_client(tmp_path)

    async def record_off_the_loop():
        return await asyncio.to_thread(client.record, "heartbeat", None, lux=7)

    event_id = asyncio.run(record_off_the_loop())

    assert event_id is not None, "the record never made it into the outbox"
    assert client.outbox.count() == 0
    (event,) = sent_events(mock_post)[0]
    assert event["lux"] == 7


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


@patch("light_controller.hub_client.requests.get")
def test_fetch_command_returns_what_the_hub_handed_over(mock_get, tmp_path):
    mock_get.return_value = MagicMock(
        status_code=200, json=lambda: {"command": {"id": "cmd-1", "action": "turn_off"}}
    )
    client = make_client(tmp_path)

    got = client.fetch_command()

    assert got == {"id": "cmd-1", "action": "turn_off"}
    call = mock_get.call_args
    assert call.args[0] == "https://example.test/secret-path/commands/next"
    assert call.kwargs["headers"]["Authorization"] == "Bearer ingest-tok"


@patch("light_controller.hub_client.requests.get")
def test_fetch_command_with_nothing_to_do(mock_get, tmp_path):
    mock_get.return_value = MagicMock(status_code=200, json=lambda: {"command": None})
    assert make_client(tmp_path).fetch_command() is None


@patch("light_controller.hub_client.requests.get")
def test_a_hub_without_a_command_path_is_asked_rarely(mock_get, tmp_path):
    """404 is the hub saying it has no command endpoint -- its default, and the
    state it is in today. Asking every minute forever would be noise."""
    mock_get.return_value = MagicMock(status_code=404, text="Not Found")
    client = make_client(tmp_path)

    assert client.fetch_command() is None
    assert client.fetch_command() is None
    assert mock_get.call_count == 1, "the second ask should have been held back"

    # ... but it is asked again later, so turning the hub's command path on
    # needs nothing done to the Pi
    client._command_retry_after = 0.0
    mock_get.return_value = MagicMock(
        status_code=200, json=lambda: {"command": {"id": "cmd-2"}}
    )
    assert client.fetch_command() == {"id": "cmd-2"}


@patch("light_controller.hub_client.requests.get")
def test_an_unreachable_hub_yields_no_command(mock_get, tmp_path):
    mock_get.side_effect = req.ConnectionError("no route")
    assert make_client(tmp_path).fetch_command() is None


@patch("light_controller.hub_client.requests.get")
def test_a_disabled_hub_is_never_asked(mock_get, tmp_path):
    assert make_client(tmp_path, enabled=False).fetch_command() is None
    assert mock_get.call_count == 0


def expire_clock_cache(client):
    """Age the cached answer without forgetting it, as 30 s would."""
    when, value = client._ntp_cache
    client._ntp_cache = (when - 10_000, value)


@patch("light_controller.hub_client.requests.post")
def test_the_clock_is_read_from_the_timesyncd_stamp(mock_post, tmp_path):
    mock_post.return_value = ok()
    client = make_client(tmp_path)
    timesync = tmp_path / "timesync"
    timesync.mkdir()  # the directory is there, the stamp is not: clock unset

    with patch("light_controller.hub_client._TIMESYNC_DIR", timesync):
        client.record("heartbeat", lux=1)
        (event,) = sent_events(mock_post)[0]
        assert event["ntp_synced"] is False

        # ... and once systemd-timesyncd has set it
        (timesync / "synchronized").touch()
        expire_clock_cache(client)
        mock_post.reset_mock()
        client.record("heartbeat", lux=2)

    (event,) = sent_events(mock_post)[0]
    assert event["ntp_synced"] is True


@patch("light_controller.hub_client.requests.post")
def test_without_timesyncd_it_asks_timedatectl(mock_post, tmp_path):
    mock_post.return_value = ok()
    client = make_client(tmp_path)

    with patch("light_controller.hub_client._TIMESYNC_DIR", tmp_path / "absent"), patch(
        "light_controller.hub_client.subprocess.run"
    ) as run:
        run.return_value = MagicMock(stdout="no\n")
        client.record("heartbeat", lux=1)

    (event,) = sent_events(mock_post)[0]
    assert event["ntp_synced"] is False


@patch("light_controller.hub_client.requests.post")
def test_a_timed_out_timedatectl_does_not_claim_the_clock_is_fine(mock_post, tmp_path):
    """On the Pi Zero W timedatectl outran its timeout, and a timeout used to be
    reported as synced -- the one answer that must not be guessed."""
    mock_post.return_value = ok()
    client = make_client(tmp_path)

    with patch("light_controller.hub_client._TIMESYNC_DIR", tmp_path / "absent"), patch(
        "light_controller.hub_client.subprocess.run"
    ) as run:
        run.return_value = MagicMock(stdout="no\n")
        client.record("heartbeat", lux=1)  # learns: not synced
        expire_clock_cache(client)
        run.side_effect = subprocess.TimeoutExpired(cmd="timedatectl", timeout=15)
        client.record("heartbeat", lux=2)  # times out: keeps the last answer

    first, second = [e for batch in sent_events(mock_post) for e in batch]
    assert first["ntp_synced"] is False
    assert second["ntp_synced"] is False


@patch("light_controller.hub_client.requests.post")
def test_no_systemd_at_all_reports_synced(mock_post, tmp_path):
    mock_post.return_value = ok()
    client = make_client(tmp_path)

    with patch("light_controller.hub_client._TIMESYNC_DIR", tmp_path / "absent"), patch(
        "light_controller.hub_client.subprocess.run"
    ) as run:
        run.side_effect = FileNotFoundError("timedatectl")
        client.record("heartbeat", lux=1)

    (event,) = sent_events(mock_post)[0]
    assert event["ntp_synced"] is True


@patch("light_controller.hub_client.requests.post")
def test_disabled_hub_records_nothing_and_makes_no_file(mock_post, tmp_path):
    client = make_client(tmp_path, enabled=False)

    assert client.record("heartbeat", lux=1) is None
    assert client.outbox is None
    assert not (tmp_path / "outbox.sqlite").exists()
    assert mock_post.call_count == 0


@patch("light_controller.hub_client.requests.post")
def test_an_unusable_outbox_does_not_stop_the_turn_off(mock_post, tmp_path, caplog):
    mock_post.return_value = ok()
    # A directory where the SQLite file should be: opening it has to fail
    bad = tmp_path / "outbox.sqlite"
    bad.mkdir()

    client = make_client(tmp_path, outbox=str(bad))

    assert client.outbox is None
    # Recording is a no-op rather than an exception reaching handle_turn_off
    assert client.record("turn_off", rule="force_off", verified=True, attempts=1) is None
    assert client.flush() is True
    assert mock_post.call_count == 0


@patch("light_controller.hub_client.requests.post")
def test_a_broken_outbox_mid_run_does_not_raise(mock_post, tmp_path):
    mock_post.return_value = ok()
    client = make_client(tmp_path)
    client.outbox.close()  # as if the file went away under us

    assert client.record("heartbeat", lux=1) is None
    assert client.flush() is False
