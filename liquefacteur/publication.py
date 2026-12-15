"""Publication des seules mesures PcVue nouvellement enregistrées."""
import asyncio
import logging
import math
import threading
import time
from email.utils import parsedate_to_datetime

import httpx

from configuration import Settings
from parametres import Sensor

URL = "https://remote-dashboard.waterloop-liquefier.workers.dev/api/liquefier/data"
EXPECTED_UNITS = {"PT612": "bar", "LT607": "%", "PT120": "bar"}
TIMEOUT = 10
logger = logging.getLogger("uvicorn.error")


def retry_after(response):
    value = response.headers.get("Retry-After", "")
    try:
        if value.isdecimal():
            return float(int(value))
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def compatible(data):
    """Format du Worker qui n'accepte un objet que pour PT612."""
    return {tag: item["value"] if tag != "PT612" and isinstance(item, dict) else item
            for tag, item in data.items()}


class Publisher:
    def __init__(self, cfg: Settings):
        self.token = cfg.publish_token
        self.period = cfg.publish_seconds
        self.max_age = min(cfg.stale_seconds, 180)
        self.pending = {}
        self.lock = threading.Lock()
        self.failures = 0
        self.legacy = False
        self.verified = set()
        self.enabled = {}
        for tag, sensor in cfg.sensors.items():
            if not sensor.cloudflare:
                continue
            unit = EXPECTED_UNITS.get(tag, sensor.unit)
            if sensor.unit != unit:
                logger.warning("Cloudflare ignore %s, unité attendue %s", tag, unit)
                continue
            if tag == "PT612" and not sensor.alarm:
                logger.warning("Cloudflare ignore PT612, aucune règle d'alarme active")
                continue
            self.enabled[tag] = unit

    def submit(self, sensor: Sensor, value: float):
        """Appelé depuis les threads FastAPI après validation et commit MySQL."""
        if (not sensor.cloudflare or self.enabled.get(sensor.tag) != sensor.unit
                or type(value) not in (int, float)
                or not math.isfinite(value)):
            return
        if sensor.alarm and (sensor.low is not None or sensor.high is not None):
            item = {"value": value, "alarm": sensor.classify(value) != "normal"}
        elif sensor.tag == "PT612":
            return
        else:
            item = value
        with self.lock:
            self.pending[sensor.tag] = (time.monotonic(), item)

    async def run(self):
        while True:
            try:
                async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
                    await asyncio.sleep(self.period)
                    while True:
                        delay = await self.flush(client)
                        await asyncio.sleep(delay)
            except Exception:
                # Ne jamais journaliser une exception qui pourrait contenir un en-tête.
                logger.error("Publication Cloudflare interrompue, nouvel essai prévu")
                await asyncio.sleep(max(self.period, 30))

    async def post(self, client, data):
        headers = {"Authorization": "Bearer " + self.token.get_secret_value()}
        return await asyncio.wait_for(client.post(URL, headers=headers, json=data), TIMEOUT)

    async def flush(self, client):
        """Un seul consommateur. Les nouvelles lectures remplacent les échecs en attente."""
        with self.lock:
            batch, self.pending = self.pending, {}
        now = time.monotonic()
        data = {tag: item for tag, (ts, item) in batch.items() if now - ts < self.max_age}
        if not data:
            return self.period
        basic = compatible(data)
        body = basic if self.legacy else data
        try:
            response = await self.post(client, body)
            if response.status_code in (400, 422) and body != basic and not retry_after(response):
                body = basic
                logger.warning("Lot refusé par Cloudflare, nouvel essai avec l'alarme PT612 uniquement")
                response = await self.post(client, body)
            status = response.status_code
            if status == 200 and response.json().get("ok") is True:
                self.failures = 0
                if body != data and not self.legacy:
                    self.legacy = True
                    logger.warning("Cloudflare accepte le format réduit. Seule l'alarme PT612 sera transmise jusqu'au redémarrage")
                if body.keys() - self.verified:
                    await self.verify(client, body)
                return self.period
            if status not in (408, 429) and status < 500:
                hint = {400: "vérifier le format", 401: "vérifier PUBLISH_TOKEN",
                        413: "lot trop volumineux", 415: "vérifier le type JSON"}
                logger.warning("Cloudflare HTTP %s, %s", status, hint.get(status, "réponse inattendue"))
                return max(self.period, retry_after(response))
            wait = retry_after(response)
            logger.warning("Cloudflare temporairement indisponible, HTTP %s", status)
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, AttributeError):
            wait = 0
            logger.warning("Cloudflare inaccessible ou réponse invalide")
        with self.lock:
            for tag in data:
                self.pending.setdefault(tag, batch[tag])
        self.failures = min(self.failures + 1, 6)
        return max(self.period, wait, min(300, 10 * 2 ** self.failures))

    async def verify(self, client, body):
        """Contrôle public après le premier succès, sans en-tête d'autorisation."""
        try:
            response = await asyncio.wait_for(client.get(URL), TIMEOUT)
            response.raise_for_status()
            measurements = response.json()["measurements"]
            for tag, item in body.items():
                actual = measurements[tag]
                value = item["value"] if isinstance(item, dict) else item
                if type(actual["value"]) not in (int, float) or actual["value"] != value or not actual["received_at"]:
                    raise ValueError
                if tag == "PT612" and actual["alarm"] is not item["alarm"]:
                    raise ValueError
        except (httpx.HTTPError, asyncio.TimeoutError, ValueError, KeyError, TypeError):
            logger.warning("Lecture publique Cloudflare non confirmée pour %s", ", ".join(body))
            return
        self.verified.update(body)
        logger.info("Publication Cloudflare vérifiée pour %s", ", ".join(body))
