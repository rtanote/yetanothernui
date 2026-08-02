# Light Auto-Control System - Raspberry Pi BLE Hub - Design

## Technical Architecture

### System Overview

```text
┌─────────────────────────────────────────────────────────────────┐
│                        Raspberry Pi                              │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐  │
│  │  BLE Module  │  │ Judge Engine │  │  Notification Module │  │
│  │              │──│              │──│                      │  │
│  │ - Scan      │  │ - Time check │  │  - LINE Notify API   │  │
│  │ - Connect   │  │ - Lux check  │  │  - Rate limiting     │  │
│  │ - Receive   │  │ - Detection  │  │                      │  │
│  │ - Send cmd  │  │              │  │                      │  │
│  └──────────────┘  └──────────────┘  └──────────────────────┘  │
│         │                 │                     │               │
│         └────────────┬────┴─────────────────────┘               │
│                      │                                          │
│              ┌───────▼───────┐                                  │
│              │  Config/Log   │                                  │
│              │  - YAML config│                                  │
│              │  - File logger│                                  │
│              └───────────────┘                                  │
└─────────────────────────────────────────────────────────────────┘
                              │
                           BLE UART
                              │
                    ┌─────────▼─────────┐
                    │  XIAO nRF52840    │
                    │  - Lux sensor     │
                    │  - IR transmitter │
                    └───────────────────┘
```

### Technology Stack

| Layer | Technology | Rationale |
| ------- | ------------ | ----------- |
| Language | Python 3.11+ | Available via uv on both macOS and Raspberry Pi |
| Package manager | uv | Fast, reproducible env via pyproject.toml + uv.lock, same tool on Mac and Pi |
| BLE | bleak | Cross-platform (CoreBluetooth on macOS, BlueZ on Pi), async support |
| Config | PyYAML | Human-readable configuration format |
| HTTP | requests | LINE Messaging API calls |
| Service | systemd | Process management, auto-start (production/Raspberry Pi only) |

### Environments

| | Development (macOS) | Production (Raspberry Pi) |
| --- | --- | --- |
| BLE backend | CoreBluetooth (device identified by macOS-local UUID; discover by name) | BlueZ |
| Run | `uv run python -m light_controller` | systemd service |
| Log path | `./logs/app.log` (relative, no root) | `/var/log/light-controller/app.log` |
| Notes | Bluetooth permission prompt on first run | `uv sync` on deploy |

---

## Component Design

### 1. BLE Module (`ble_client.py`)

Handles communication with BLE devices.

```python
class BLEClient:
    """BLE UART communication client"""
    
    async def scan_and_connect(self, device_name: str) -> bool:
        """Scan for and connect to device"""
        pass
    
    async def read_lux(self) -> int:
        """Receive illuminance value"""
        pass
    
    async def send_command(self, cmd: str) -> bool:
        """Send command (e.g., "off")"""
        pass
    
    async def disconnect(self) -> None:
        """Disconnect"""
        pass
```

#### BLE UART Service UUIDs (Nordic UART Service)

- Service: `6E400001-B5A3-F393-E0A9-E50E24DCCA9E`
- RX Characteristic (central writes commands): `6E400002-B5A3-F393-E0A9-E50E24DCCA9E`
- TX Characteristic (peripheral notifies lux/responses): `6E400003-B5A3-F393-E0A9-E50E24DCCA9E`

#### Device Discovery

The firmware's advertising packet is full (flags + tx power + 128-bit NUS UUID),
so the advertised name is truncated ("XIAO-Lux" → "XIAO-", verified 2026-08-02).
Discovery therefore matches on **NUS service UUID + name prefix**, not exact name.
(Hardware/firmware is fixed and cannot be changed to move the name to the scan
response.)

### 2. Judge Engine (`judge.py`)

Sleep detection and turn-off logic. Two rules; **Rule 1 (03:00 hard cutoff) takes priority over Rule 2 (1-hour reading timer)**.

```python
class JudgeEngine:
    """Sleep detection engine (Rule 1: 03:00 cutoff, Rule 2: reading timer)"""

    def __init__(self, config: Config):
        self.config = config
        self.reading_timer_start: Optional[datetime] = None
        self.below_threshold_since: Optional[datetime] = None
        self.force_off_fired_today: bool = False

    def is_in_judge_period(self, now: datetime) -> bool:
        """Check if now is within judgment period (handles midnight span)"""
        pass

    def update(self, lux: int, now: datetime) -> JudgeResult:
        """Receive illuminance value and update state.

        Order of evaluation:
        1. Rule 1: now >= FORCE_OFF_TIME (once per night) and lux > threshold
           -> TURN_OFF (reason=FORCE_OFF)
        2. OFF debounce: lux < threshold for >= OFF_DEBOUNCE -> light is OFF,
           clear reading timer
        3. ON transition (OFF -> ON edge, or ON at period start)
           -> (re)start reading timer
        4. Rule 2: reading timer elapsed >= READING_TIMEOUT and light still ON
           -> TURN_OFF (reason=READING_TIMEOUT)
        """
        pass
```

#### State Machine

```text
                 ┌──────────────┐
                 │     IDLE     │  (out of period, or light OFF)
                 └──────┬───────┘
                        │ ON transition in period
                        │ (or already ON at period start)
                        ▼
                 ┌──────────────┐
   lux < thresh  │    TIMING    │  reading timer (re)starts
   for >=        │              │◀────────────┐
   OFF_DEBOUNCE  └──────┬───────┘             │ new ON transition
      ┌─────────────────┤                     │ restarts timer
      ▼                 │ timer >= READING_TIMEOUT
┌──────────────┐        ▼
│     IDLE     │ ┌──────────────┐
└──────────────┘ │   DETECTED   │──── trigger turn off (Rule 2)
                 └──────────────┘

Overriding all of the above (Rule 1, priority):
  at FORCE_OFF_TIME (03:00), if lux > threshold -> trigger turn off immediately.
  Fires at most once per night. After it fires, Rule 2 governs any
  subsequent ON transitions until the judgment period ends.
```

Notes:

- Brief dips below the threshold (< OFF_DEBOUNCE, default 60s) are ignored so
  that sensor occlusion or flicker does not reset the reading timer.
- After an auto turn-off, a subsequent ON transition means the resident turned
  the light back on: Rule 2 restarts a fresh 1-hour timer (no infinite
  immediate re-off loop).

### 3. Notification Module (`notifier.py`)

Handles LINE notifications via the **LINE Messaging API** (LINE Notify was discontinued on 2025-03-31).

```python
class LineNotifier:
    """LINE Messaging API push notification client"""

    def __init__(self, channel_access_token: str, user_id: str, cooldown_sec: int):
        self.channel_access_token = channel_access_token
        self.user_id = user_id
        self.cooldown_sec = cooldown_sec
        self.last_notify: Optional[datetime] = None

    def notify(self, message: str) -> bool:
        """Send push message (considering cooldown)"""
        pass

    def can_notify(self) -> bool:
        """Check if notification is allowed (not in cooldown)"""
        pass
```

#### LINE Messaging API (push message)

```text
POST https://api.line.me/v2/bot/message/push
Headers:
  Authorization: Bearer {channel_access_token}
  Content-Type: application/json
Body:
  {
    "to": "{user_id}",
    "messages": [{"type": "text", "text": "{text}"}]
  }
```

Setup requires a LINE Developers account, a Messaging API channel, and the
resident adding the channel's bot as a friend (to obtain the user ID).

### 4. Config (`config.py`)

Configuration management.

```yaml
# config.yaml
ble:
  device_name: "XIAO-Lux"
  reconnect_interval: 5

judge:
  lux_threshold: 500
  start_time: "23:00"
  end_time: "06:00"
  force_off_time: "03:00"   # Rule 1: hard cutoff
  reading_timeout: 3600     # Rule 2: seconds from light-ON to turn-off
  off_debounce: 60          # seconds below threshold to count as OFF

notification:
  channel_access_token: "YOUR_TOKEN_HERE"  # LINE Messaging API
  user_id: "YOUR_USER_ID_HERE"
  cooldown: 600

logging:
  level: "INFO"
  file: "./logs/app.log"  # dev (macOS); use /var/log/light-controller/app.log in production
  max_bytes: 10485760
  backup_count: 5
```

---

## Sequence Diagrams

### Normal Operation (Forgotten Light Detection → Turn Off)

```text
┌──────┐     ┌──────────┐     ┌───────────┐     ┌──────────┐     ┌──────┐
│ XIAO │     │BLEClient │     │JudgeEngine│     │ Notifier │     │ LINE │
└──┬───┘     └────┬─────┘     └─────┬─────┘     └────┬─────┘     └──┬───┘
   │              │                 │                │              │
   │──lux:800────▶│                 │                │              │
   │              │──update(800)───▶│                │              │
   │              │                 │ (in period,    │              │
   │              │                 │  above thresh) │              │
   │              │                 │ start timer    │              │
   │              │                 │                │              │
   │   ... 1 hour passes (READING_TIMEOUT) ...     │              │
   │              │                 │                │              │
   │──lux:800────▶│                 │                │              │
   │              │──update(800)───▶│                │              │
   │              │◀──DETECTED─────│                │              │
   │              │                 │                │              │
   │◀──"off"─────│                 │                │              │
   │              │                 │                │              │
   │──lux:50─────▶│                 │──notify()────▶│              │
   │              │                 │               │──POST───────▶│
   │              │                 │               │◀─200 OK──────│
   │              │                 │◀──True────────│              │
```

---

## File Structure

```text
light-controller/
├── docs/
│   ├── requirements.md
│   ├── design.md
│   └── tasks.md
├── src/
│   └── light_controller/
│       ├── __init__.py
│       ├── __main__.py       # Entry point (uv run python -m light_controller)
│       ├── ble_client.py     # BLE communication
│       ├── judge.py          # Judgment logic
│       ├── notifier.py       # LINE notification
│       └── config.py         # Configuration management
├── tests/                    # pytest unit tests
├── config.yaml               # Configuration file
├── pyproject.toml            # Project metadata + dependencies (managed by uv)
├── uv.lock                   # Locked dependency versions
├── install.sh                # Installation script (Raspberry Pi)
└── light-controller.service  # systemd unit (Raspberry Pi)
```

---

## Error Handling

| Error | Handling |
| ----- | -------- |
| BLE connection failure | Wait 5 seconds then retry, log output |
| BLE disconnection | Automatic reconnection attempt |
| Illuminance parse error | Ignore and log output (command responses "OK:*" / "ERR:*" arrive on the same UART stream and are routed to response handling, not treated as errors) |
| LINE API failure | Log output, retry on next notification |
| Config file missing | Use default values, warning log |

---

## Security Considerations

- LINE Notify token managed in config file, permission 600
- BLE communication within radio range only (approx. 10m, no pairing required)
- Do not output sensitive information like tokens in logs
