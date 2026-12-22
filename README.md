# Light Auto-Control System (yetanothernui)

Turns off the ceiling light automatically when the resident falls asleep.
A XIAO nRF52840 (firmware in `hardware/`, already complete) measures illuminance
and sends IR "off" commands; this Python hub receives lux data via BLE, applies
the sleep-detection rules, records what happened to nui-hub, and falls back to
LINE when it cannot turn the light off.

```text
[Light] <── IR ── [XIAO nRF52840] <── BLE ── [This hub (Mac dev / Raspberry Pi prod)]
                       │                          │
                  Lux sensor                 LINE Messaging API
```

## Turn-Off Rules

- **Rule 1 (priority): 03:00 hard cutoff** — if the light is ON at 03:00, turn it
  off immediately. Fires once per night.
- **Rule 2: reading timer** — a light turned ON during 23:00–06:00 starts a
  1-hour timer; if still ON when it expires, turn it off. Turning the light on
  again restarts the timer.

Details: [docs/requirements.md](docs/requirements.md), [docs/design.md](docs/design.md)

## Development (macOS)

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync                              # create venv + install deps
cp config.example.yaml config.yaml   # then fill in LINE credentials
chmod 600 config.yaml
uv run pytest                        # run unit tests
uv run python -m light_controller    # run (uses ./config.yaml)
```

Notes:

- Grant Bluetooth permission to your terminal app on first run
  (System Settings → Privacy & Security → Bluetooth).
- Devices are discovered by name ("XIAO-Lux"); macOS does not expose MAC addresses.

## Configuration

Edit `config.yaml`. Key parameters:

| Key | Default | Description |
| --- | --- | --- |
| `judge.lux_threshold` | 500 | Light-ON threshold (0–1023) |
| `judge.force_off_time` | "03:00" | Rule 1 hard cutoff |
| `judge.reading_timeout` | 3600 | Rule 2 timer (seconds) |
| `judge.off_debounce` | 60 | Seconds below threshold to count as OFF |
| `notification.channel_access_token` | — | LINE Messaging API token |
| `notification.user_id` | — | Push message destination |
| `hub.enabled` | false | Ship records to nui-hub (needs url + ingest_token) |
| `hub.url` | — | Hub base URL, without `/ingest` |
| `hub.ingest_token` | — | Write-only token (it cannot read; the read one cannot write) |
| `hub.outbox` | ./outbox.sqlite | Where records wait while the hub is unreachable |

Keep `config.yaml` permission at 600 (contains the LINE token).

## Recording to nui-hub

[nui-hub](https://github.com/rtanote/nui-hub) keeps the record, so Muse (or
Claude) can be asked "what time did the light go off last night?", "how often did
it switch off by itself this fortnight?" and "is the device alive?" over MCP. The
hub is read-only to them; the Pi is the only writer.

**A turn-off that worked is not announced on LINE.** It used to be, which meant
the phone buzzed for the thing that went right and stayed silent about the thing
that went wrong. The record is the hub's job now, and Muse -- which can be set to
check every half hour -- is what says the light went off. LINE is kept for the one
case nothing else will raise: the light still on after three tries, at an hour
when nobody is going to ask.

Set `hub.url` to the base the hub is published under (no `/ingest` -- the client
appends it) and `hub.ingest_token` to the write-only token, then `hub.enabled: true`.
With either value missing, shipping stays off and nothing is queued.

What gets sent:

| Record | When |
| --- | --- |
| `heartbeat` | Every `hub.heartbeat_interval` seconds (default 300), starting at launch |
| `light_state` | On the judge settling on on/off inside the judgment period, after the off-debounce |
| `turn_off` | Once per attempt, with `verified` and `attempts`, whether it worked or not |
| `error` | A wedged BLE scan, a failed send, a turn-off never confirmed |

Three things to leave alone when changing this:

- **Each record gets an id here and keeps it across resends.** The hub drops a
  second record with the same id, which is what makes resending a whole batch
  safe rather than a way to double-count a night.
- **Records go out oldest first.** The hub decides "the clock was not set when
  this happened" from the order it *received* things, so a newest-first flush
  would mark the wrong records.
- **`turn_off.rule` is `force_off` or `reading_timer`.** Not `reading_timeout`,
  which is what `JudgeResult` calls it; the hub answers 400 to anything else.
  `HUB_RULES` in `__main__.py` is the translation.

While the hub cannot be reached, records wait in `hub.outbox` (SQLite) and go out
together later, in batches of at most `hub.max_batch_bytes` (256 KiB, which is
also the hub limit). A send that fails stops further attempts for a minute --
without that, every record would wait out a connection timeout of its own,
including the one written just before the LINE notification.

The Pi has no RTC and gets its time from NTP, so every record carries
`ntp_synced` (from `timedatectl`). The hub marks records taken while it was
false, rather than quietly storing a wrong time -- which matters here, because
the whole point of the record is *what time* the light went off.


### Turning the light off on request

The hub can also be asked -- by Muse, through its MCP `turn_off` tool -- to have
the light switched off. **The Pi never opens a port for this.** It asks the hub
every `hub.command_poll_interval` seconds (default 60) whether anyone has asked
for anything, carries it out, and reports back the same way it reports a rule
firing. Nothing reaches in from the internet.

The hub hands a command over once and never again, so one that is fetched and
then dropped is a light that never goes off. Three things guard against the
failure that actually matters here -- the light going off at four in the morning
because of a request made at eight the previous evening:

- The hub does not hand over a command past its `expires_at` (five minutes by
  default).
- **This end checks `expires_at` too**, because a command can expire between
  being fetched and being acted on. It only checks when the clock has been set:
  with no RTC, judging an expiry against a 1970 clock would throw away every
  command rather than the stale ones.
- A commanded turn-off is reported with `rule: "command"` and the `command_id`,
  so the hub counts it apart from the ones the rules fired, and can say which
  request it was the result of.

A commanded turn-off says nothing on LINE either -- whoever asked is being
answered where they asked.

When the hub has no command path at all -- which is its default, and what it
does until someone gives it a command token -- it answers 404 here. That is
logged once and then asked about every ten minutes, so switching the hub's
command path on later needs nothing done to the Pi.

## LINE Messaging API Setup

LINE Notify was discontinued (2025-03-31); this project uses the Messaging API.

Since Sept 2024, Messaging API channels can no longer be created directly in the
LINE Developers console — create an Official Account first:

1. With a LINE Business ID, create a **LINE Official Account** at the
   [Official Account Manager](https://manager.line.biz/) (free plan is enough:
   200 push messages/month vs. a few per night for this system).
2. In the Official Account Manager: Settings → **Messaging API** → enable it and
   select/create a provider. This auto-generates the Messaging API channel.
3. Get credentials from the [LINE Developers console](https://developers.line.biz/console/) —
   either of:
   - **Channel ID + channel secret** ("Channel Basic settings" tab): the app
     auto-issues a stateless access token per notification (recommended, no
     token management), or
   - a **channel access token (long-lived)** ("Messaging API" tab, bottom).
4. Copy **your user ID** ("あなたのユーザーID", starts with `U`) from the
   "Channel Basic settings" tab.
5. Add the channel's bot as a friend (QR code in the "Messaging API" tab) —
   push messages are not delivered otherwise.
6. Set the token and user ID in `config.yaml`.

## Deployment (Raspberry Pi)

```bash
# copy the repo to /home/pi/light-controller, then:
./install.sh
sudo systemctl start light-controller
journalctl -u light-controller -f
```

Set `logging.file` to `/var/log/light-controller/app.log` in the production
`config.yaml`.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Device not found | XIAO powered? Red LED blinking = advertising. Bluetooth permission granted (macOS)? |
| Connected but no data | Green LED on XIAO should be lit when connected; check `lux:` lines on its serial console |
| Light doesn't turn off | IR LED aimed at the light? Firmware sends each command twice; hub retries 3 times |
| No LINE notification | Expected when a turn-off worked -- only failures notify. Otherwise: token/user ID set? Check logs for `LINE API call failed`; cooldown is 600s |
