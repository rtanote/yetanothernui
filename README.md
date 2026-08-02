# Light Auto-Control System (yetanothernui)

Turns off the ceiling light automatically when the resident falls asleep.
A XIAO nRF52840 (firmware in `hardware/`, already complete) measures illuminance
and sends IR "off" commands; this Python hub receives lux data via BLE, applies
the sleep-detection rules, and sends LINE notifications.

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

Keep `config.yaml` permission at 600 (contains the LINE token).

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
| No LINE notification | Token/user ID set? Check logs for `LINE API call failed`; cooldown is 600s |
