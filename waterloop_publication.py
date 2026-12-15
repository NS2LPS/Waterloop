"""Publish fresh, committed Waterloop readings without blocking FastAPI workers."""
import asyncio
import logging
import math
import threading
import time
from contextlib import suppress
from datetime import datetime
from email.utils import parsedate_to_datetime

import httpx
from pydantic import SecretStr

logger = logging.getLogger("uvicorn.error")
EXPECTED_UNITS = {"T1": "°C", "T2": "°C", "P1": "bar", "D2": "L/min"}
TIMEOUT = 10
MAX_AGE = 180


def retry_after(response: httpx.Response) -> float:
    value = response.headers.get("Retry-After", "").strip()
    try:
        if value.isdecimal():
            return float(int(value))
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def valid_date(value) -> bool:
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


class WaterloopPublisher:
    def __init__(self, url: str, token: SecretStr | None, period: int):
        self.url = url
        self.token = token
        self.period = period
        self.channels = {}
        self.pending = {}
        self.lock = threading.Lock()
        self.task = None
        self.failures = 0
        self.verified = set()

    def start(self, publish_list, sensors, monitored):
        if self.task and not self.task.done():
            return
        if not self.token or not self.token.get_secret_value().strip():
            logger.warning("Waterloop Cloudflare disabled, missing WATERLOOP_CLOUDFLARE_TOKEN or PUBLISH_TOKEN")
            return
        for name, key in publish_list:
            sensor = sensors.get(name)
            if (key not in EXPECTED_UNITS or getattr(sensor, "__unit__", None) != EXPECTED_UNITS[key]
                    or name not in monitored or not callable(getattr(sensor, "validate", None))):
                logger.warning("Waterloop Cloudflare skipping %s (%s), check key, unit and alarm rule", name, key)
                continue
            self.channels[name] = key
        if self.channels:
            self.task = asyncio.create_task(self.run(), name="waterloop-cloudflare")

    async def stop(self):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None
        self.channels.clear()
        with self.lock:
            self.pending.clear()

    def submit(self, name: str, value: float, alarm_state: int | None):
        key = self.channels.get(name)
        if key is None or alarm_state is None or not math.isfinite(value):
            return
        with self.lock:
            self.pending[key] = (time.monotonic(), {"value": value, "alarm": alarm_state != 0})

    async def run(self):
        while True:
            try:
                async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
                    delay = self.period
                    while True:
                        await asyncio.sleep(delay)
                        delay = await self.flush(client)
            except Exception:
                # Third party exceptions can contain authentication headers.
                logger.error("Waterloop Cloudflare worker error")
                await asyncio.sleep(max(self.period, 30))

    async def flush(self, client):
        with self.lock:
            batch, self.pending = self.pending, {}
        now = time.monotonic()
        data = {key: item for key, (ts, item) in batch.items() if now - ts < MAX_AGE}
        if not data:
            return self.period

        headers = {"Authorization": "Bearer " + self.token.get_secret_value().strip()}
        wait = 0
        try:
            response = await asyncio.wait_for(
                client.post(self.url, json=data, headers=headers), TIMEOUT
            )
            status = response.status_code
            wait = retry_after(response)
            if status == 200:
                result = response.json()
                if not isinstance(result, dict) or result.get("ok") is not True or not valid_date(result.get("updated_at")):
                    logger.warning("Waterloop Cloudflare HTTP 200 without confirmed write, check route and keys")
                    return max(self.period, wait)
                self.failures = 0
                logger.info("Waterloop Cloudflare HTTP 200 updated_at=%s", result["updated_at"])
                if data.keys() - self.verified:
                    await self.verify(client, data)
                return max(self.period, wait)
            if status not in (408, 429) and status < 500:
                hint = {400: "check keys, values and alarm flags", 401: "check token",
                        404: "check endpoint", 413: "body too large", 415: "check JSON content type"}
                logger.warning("Waterloop Cloudflare HTTP %s, %s", status, hint.get(status, "request rejected"))
                return max(self.period, wait)
            logger.warning("Waterloop Cloudflare temporarily unavailable, HTTP %s", status)
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError):
            logger.warning("Waterloop Cloudflare network error or invalid response")

        # Keep the original age and never overwrite readings received during the POST.
        with self.lock:
            for key in data:
                self.pending.setdefault(key, batch[key])
        self.failures = min(self.failures + 1, 6)
        return max(self.period, wait, min(300, self.period * 2 ** self.failures))

    async def verify(self, client, data):
        """Check each key on first success. Never replay a POST because of a failed GET."""
        missing = data.keys() - self.verified
        try:
            response = await asyncio.wait_for(client.get(self.url), TIMEOUT)
            response.raise_for_status()
            measurements = response.json()["measurements"]
            for key in missing:
                actual = measurements.get(key)
                if (isinstance(actual, dict) and type(actual.get("value")) in (float, int)
                        and actual["value"] == data[key]["value"]
                        and actual.get("alarm") is data[key]["alarm"]
                        and valid_date(actual.get("received_at"))):
                    self.verified.add(key)
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, KeyError, TypeError, AttributeError):
            pass
        unconfirmed = missing - self.verified
        if unconfirmed:
            logger.warning("Waterloop Cloudflare public read not confirmed for %s", sorted(unconfirmed))
        else:
            logger.info("Waterloop Cloudflare public read verified for %s", sorted(missing))
