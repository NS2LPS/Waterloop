"""Cloudflare simulé en mémoire. Aucun accès au Worker ni au secret du serveur."""
import asyncio
import json
import os
import secrets
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import httpx

from test_app import TestClient, TestDB, create_app, fixture, load_settings, load_sensors
from publication import Publisher, URL, retry_after


class Worker:
    def __init__(self):
        self.posts = []
        self.reads = 0
        self.measurements = {}

    def __call__(self, request):
        assert str(request.url) == "https://remote-dashboard.waterloop-liquefier.workers.dev/api/liquefier/data"
        if request.method == "GET":
            assert "authorization" not in request.headers
            self.reads += 1
            return httpx.Response(200, json={"measurements": self.measurements})
        assert request.method == "POST"
        assert request.headers["content-type"] == "application/json"
        assert request.headers["authorization"].startswith("Bearer ")
        body = json.loads(request.content)
        self.posts.append(body)
        for tag, item in body.items():
            obj = item if isinstance(item, dict) else {"value": item}
            self.measurements[tag] = {**obj, "received_at": "2026-12-15T10:12:34Z"}
        return httpx.Response(200, json={"ok": True, "updated_at": "2026-12-15T10:12:34Z"})


class Publication(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = fixture(publish_token=secrets.token_urlsafe(), publish_seconds=30)
        self.pub = Publisher(self.cfg)
        self.worker = Worker()

    def submit(self, **values):
        for tag, value in values.items():
            self.pub.submit(self.cfg.sensors[tag], value)

    async def flush(self, handler=None):
        transport = httpx.MockTransport(handler or self.worker)
        async with httpx.AsyncClient(transport=transport) as client:
            return await self.pub.flush(client)

    async def test_alarmes_et_fraicheur(self):
        self.submit(PT612=1.1, LT607=0, PT120=70)
        await self.flush()
        self.assertEqual(self.worker.posts, [{
            "PT612": {"value": 1.1, "alarm": True},
            "LT607": {"value": 0, "alarm": True},
            "PT120": {"value": 70, "alarm": False},
        }])
        self.assertTrue(self.pub.verified)
        await self.flush()
        self.assertEqual(len(self.worker.posts), 1)
        self.submit(PT612=1.2, LT607=50, PT120=111)
        await self.flush()
        self.assertIs(self.worker.posts[-1]["PT612"]["alarm"], False)
        self.assertIs(self.worker.posts[-1]["LT607"]["alarm"], False)
        self.assertIs(self.worker.posts[-1]["PT120"]["alarm"], True)
        self.submit(PT612=1.2)
        await self.flush()
        self.assertEqual(self.worker.posts[-1], {"PT612": {"value": 1.2, "alarm": False}})
        self.assertEqual(len(self.worker.posts), 3)
        self.assertEqual(self.worker.reads, 1)

    async def test_partiel_filtrage_et_sans_regle(self):
        sensor = self.cfg.sensors["PT612"]
        for bad in (None, float("inf"), float("nan"), True, "12"):
            self.pub.submit(sensor, bad)
        self.pub.submit(replace(sensor, unit="Pa"), 120000)
        self.pub.submit(replace(sensor, tag="INTERNE"), 2)
        self.pub.submit(replace(sensor, alarm=False, low=None, high=None), 1.3)
        await self.flush()
        self.assertEqual(self.worker.posts, [])
        self.pub.submit(replace(self.cfg.sensors["LT607"], alarm=False), 0)
        await self.flush()
        self.assertEqual(self.worker.posts, [{"LT607": 0}])

    async def test_selection_par_parametres_json(self):
        pressure = dict(unite="bar", description="Pression", alarme=True, seuil_bas=1, tracer=True)
        catalogue = {
            "PT612": dict(pressure, cloudflare=False),
            "LT607": dict(unite="%", description="Niveau", alarme=False, tracer=True),
            "PT120": dict(pressure, tracer=False, cloudflare=True),
            "TT555": dict(unite="°C", description="Température", alarme=False,
                          tracer=False, cloudflare=True),
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "parametres.json"
            path.write_text(json.dumps(catalogue), encoding="utf-8")
            self.cfg.sensors = load_sensors(path)
        self.pub = Publisher(self.cfg)
        self.submit(PT612=0, LT607=10, PT120=72, TT555=0)
        await self.flush()
        self.assertEqual(self.worker.posts, [{"PT120": {"value": 72, "alarm": False}, "TT555": 0}])
        self.assertFalse(self.cfg.sensors["LT607"].cloudflare)
        self.assertEqual(self.cfg.sensors["PT612"].classify(0), "bas")

    async def test_worker_strict(self):
        def strict(request):
            if request.method == "POST" and isinstance(json.loads(request.content)["LT607"], dict):
                return httpx.Response(400)
            return self.worker(request)
        self.submit(PT612=2, LT607=66, PT120=0)
        with self.assertLogs("uvicorn.error", "WARNING"):
            await self.flush(strict)
        self.assertEqual(self.worker.posts, [{"PT612": {"value": 2, "alarm": True},
                                             "LT607": 66, "PT120": 0}])
        self.assertTrue(self.pub.verified)
        self.submit(LT607=65)
        await self.flush()
        self.assertEqual(self.worker.posts[-1], {"LT607": 65})

    async def test_reprise_et_remplacement_pendant_envoi(self):
        def offline(request):
            self.submit(PT612=1.4)
            raise httpx.ConnectError("coupure")
        self.submit(PT612=1.1, LT607=20)
        self.assertEqual(await self.flush(offline), 30)
        self.assertEqual(await self.flush(lambda req: httpx.Response(503)), 40)
        self.submit(PT612=1.5)
        await self.flush()
        self.assertEqual(self.worker.posts, [{"PT612": {"value": 1.5, "alarm": False},
                                             "LT607": {"value": 20, "alarm": False}}])
        self.assertFalse(self.pub.pending)

    async def test_limitation_et_expiration(self):
        self.submit(PT612=1.3)
        delay = await self.flush(lambda req: httpx.Response(429, headers={"Retry-After": "210"}))
        self.assertEqual(delay, 210)
        ts, item = self.pub.pending["PT612"]
        self.pub.pending["PT612"] = (ts-delay, item)
        await self.flush()
        self.assertFalse(self.worker.posts)
        date = format_datetime(datetime.fromtimestamp(1200, timezone.utc), usegmt=True)
        with patch("publication.time.time", return_value=1000):
            self.assertEqual(retry_after(httpx.Response(503, headers={"Retry-After": date})), 200)

    async def test_erreurs_permanentes_sans_fuite(self):
        token = self.cfg.publish_token.get_secret_value()
        for code in (301, 400, 401, 413, 415):
            self.submit(PT612=1.3)
            with self.assertLogs("uvicorn.error", "WARNING") as logs:
                await self.flush(lambda req: httpx.Response(code, text=token))
            self.assertNotIn(token, str(logs.output))
            self.assertFalse(self.pub.pending)

    async def test_echec_get_ne_rejoue_pas_post(self):
        def handler(req):
            return self.worker(req) if req.method == "POST" else httpx.Response(200, json={"measurements": {}})
        self.submit(PT612=1.4)
        await self.flush(handler)
        await self.flush()
        self.assertFalse(self.pub.verified)
        self.assertEqual(len(self.worker.posts), 1)

    async def test_verification_des_lots_partiels(self):
        self.submit(LT607=32)
        await self.flush()
        self.assertEqual(self.pub.verified, {"LT607"})
        self.submit(PT612=1.6, PT120=72)
        await self.flush()
        self.assertEqual(self.pub.verified, {"PT612", "LT607", "PT120"})
        self.assertEqual(self.worker.reads, 2)

    async def test_delai_maximum_et_nouvelle_mesure(self):
        async def unresponsive(request):
            await asyncio.Event().wait()
        self.submit(PT612=1.7)
        with patch("publication.TIMEOUT", 0.02):
            self.assertGreaterEqual(await self.flush(unresponsive), 30)
        self.submit(PT612=1.3)
        await self.flush()
        self.assertEqual(self.worker.posts, [{"PT612": {"value": 1.3, "alarm": False}}])


class Integration(unittest.TestCase):
    def test_secret(self):
        token = secrets.token_urlsafe()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"PUBLISH_TOKEN": token}, clear=True):
            root = Path(tmp)
            (root/"parametres.json").write_bytes((Path(__file__).resolve().parents[1]/"parametres.json").read_bytes())
            (root/"liquefacteur.env").write_text("LIQUEFACTEUR_PUBLISH_SECONDS=12\n")
            cfg = load_settings(root)
            self.assertEqual(cfg.publish_seconds, 12)
            self.assertTrue(cfg.publish_token.get_secret_value() == token)
            self.assertNotIn(token, repr(cfg))
            self.assertNotIn("publish_token", cfg.model_dump())
            self.assertNotIn(token, cfg.model_dump_json())

    def test_desactive_sans_secret(self):
        db = TestDB()
        self.addCleanup(db.conn.close)
        app = create_app(fixture(), db)
        with self.assertLogs("uvicorn.error", "WARNING") as logs, TestClient(app) as client:
            self.assertIsNone(app.state.publisher)
            client.post("/api/data", json={"sensor": "PT612", "value": 1.4}).raise_for_status()
        self.assertIn("PUBLISH_TOKEN", str(logs.output))

    def test_envoi_apres_commit_sans_bloquer(self):
        db = TestDB()
        self.addCleanup(db.conn.close)
        app = create_app(fixture(publish_token=secrets.token_urlsafe(), publish_seconds=1), db)
        started = threading.Event()
        cancelled = threading.Event()
        posted = []

        async def hold(self, client, data):
            posted.append(data)
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch.object(Publisher, "post", hold), TestClient(app) as client:
            for bad in ({"sensor": "PT612"}, {"sensor":"LT607","value":None},
                        {"sensor":"PT120","value":12,"qualite_opc":0}):
                self.assertEqual(client.post("/api/data", json=bad).status_code, 422)
            with patch.object(app.state.store, "insert", side_effect=RuntimeError("transaction annulée")):
                with self.assertRaises(RuntimeError):
                    client.post("/api/data", json={"sensor":"PT120", "value": 99})
            client.post("/api/data", json={"sensor":"pcvue_pt612", "value":"1.0"}).raise_for_status()
            self.assertTrue(started.wait(4))
            self.assertEqual(posted, [{"PT612":{"value":1, "alarm":True}}])
            client.post("/api/data", json={"sensor":"LT607","value":30}).raise_for_status()
            self.assertIn("LT607", app.state.publisher.pending)
        self.assertTrue(cancelled.is_set())
