from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Optional

import requests

from .config import NotificationConfig

logger = logging.getLogger(__name__)

PUSH_URL = "https://api.line.me/v2/bot/message/push"
TOKEN_URL = "https://api.line.me/oauth2/v3/token"


class LineNotifier:
    """LINE Messaging API push notification client (LINE Notify is discontinued).

    Auth: either a pre-issued channel access token, or channel_id +
    channel_secret, in which case a stateless token (15-min validity,
    unlimited issuance) is fetched for each notification.
    """

    def __init__(self, config: NotificationConfig):
        self.config = config
        self.last_notify: Optional[datetime] = None

    def can_notify(self, now: Optional[datetime] = None) -> bool:
        if self.last_notify is None:
            return True
        now = now or datetime.now()
        return now - self.last_notify >= timedelta(seconds=self.config.cooldown)

    def _has_credentials(self) -> bool:
        return bool(
            self.config.channel_access_token
            or (self.config.channel_id and self.config.channel_secret)
        )

    def _get_token(self) -> Optional[str]:
        if self.config.channel_access_token:
            return self.config.channel_access_token
        try:
            response = requests.post(
                TOKEN_URL,
                data={
                    "grant_type": "client_credentials",
                    "client_id": self.config.channel_id,
                    "client_secret": self.config.channel_secret,
                },
                timeout=10,
            )
            response.raise_for_status()
            return response.json()["access_token"]
        except (requests.RequestException, KeyError, ValueError) as e:
            logger.error("Failed to issue stateless channel access token: %s", e)
            return None

    def notify(self, message: str, now: Optional[datetime] = None) -> bool:
        now = now or datetime.now()
        if not self.can_notify(now):
            logger.info("Notification suppressed by cooldown")
            return False
        if not self._has_credentials() or not self.config.user_id:
            logger.error("LINE Messaging API credentials not configured")
            return False

        token = self._get_token()
        if token is None:
            return False

        try:
            response = requests.post(
                PUSH_URL,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json={
                    "to": self.config.user_id,
                    "messages": [{"type": "text", "text": message}],
                },
                timeout=10,
            )
            response.raise_for_status()
        except requests.RequestException as e:
            logger.error("LINE API call failed: %s", e)
            return False

        self.last_notify = now
        logger.info("LINE notification sent")
        return True
