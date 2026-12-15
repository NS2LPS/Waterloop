import json
from dataclasses import replace
import unittest
from unittest.mock import patch

from test_app import TestDB, Store, fixture, notify, TestClient, create_app


class RetourGlobal(unittest.TestCase):
    def setUp(self):
        self.db = TestDB()
        self.addCleanup(self.db.conn.close)
        self.cfg = fixture(demo=False, ntfy_server="https://example.invalid", ntfy_topic="essai")
        self.store = Store(self.cfg, self.db)
        self.store.initialize()

    def post(self, ts, **data):
        with patch("stockage.time.time", return_value=ts):
            for tag, val in data.items():
                self.store.insert(tag,val)

    def test_two_alerts_one_return(self):
        self.post(60, PT612=1, LT607=10, PT120=86)
        self.post(120, PT612=1, LT607=10)
        for tag in ("PT612","LT607"):
            event = self.store.pending(120)
            self.assertEqual(event["sensor"],tag)
            self.store.delivery(event,True,120)
        self.post(180, PT612=1.3)
        self.assertIsNone(self.store.pending(180))
        self.post(240, LT607=24)
        self.post(300, LT607=24,PT120=90,PT612=1.35)
        self.store=Store(self.cfg,self.db)
        self.store.initialize()
        event=self.store.pending(300)
        self.assertEqual(event["level_name"],"retour")
        with patch("liquefacteur_app.urlopen") as send:
            send.return_value.__enter__.return_value.status=200
            self.assertTrue(notify(self.cfg,event))
            self.assertEqual(json.loads(send.call_args.args[0].data)["title"],"Retour à la normale")
        self.store.delivery(event,True,300)
        self.post(360,PT612=1.3,LT607=25,PT120=86)
        self.assertIsNone(self.store.pending(360))
        self.assertEqual(len(self.store.snapshot()[1]),3)

    def test_missing_and_stale_block_recovery(self):
        self.post(1, PT612=1,LT607=25)
        self.post(61,PT612=1)
        self.store.delivery(self.store.pending(61),True,61)
        self.post(121,PT612=1.3)
        self.assertIsNone(self.store.pending(121))
        self.post(400,PT120=86)
        self.assertIsNone(self.store.pending(400))
        self.post(420, LT607=25, PT612=1.3)
        self.assertEqual(self.store.pending(420)["level_name"],"retour")

    def test_unmonitored_sensor_and_no_initial_clear(self):
        self.cfg.sensors["PT120"]=replace(self.cfg.sensors["PT120"],alarm=False,low=None,high=None)
        self.post(60,PT612=1.3,LT607=25)
        self.assertIsNone(self.store.pending(60))
        self.store = Store(self.cfg,self.db)
        self.post(120,PT612=1.7)
        self.post(180,PT612=1.8)
        self.store.delivery(self.store.pending(180),True,180)
        self.post(240,PT612=1.4)
        self.assertEqual(self.store.pending(240)["level_name"],"retour")

    def test_alarm_page(self):
        with TestClient(create_app(self.cfg,self.db,False)) as client:
            self.assertIn("Journal des alarmes",client.get("/alarmes").text)
            self.assertEqual(client.get("/api/status?limit=501").status_code,422)
            self.assertFalse(client.get("/api/status?limit=500").json()["episode"])

    def test_period_filter_before_limit(self):
        now=2000000
        self.post(now-90000,PT612=1,LT607=30,PT120=85)
        self.post(now-89940,PT612=1)
        self.post(now-120,LT607=90,PT612=1.3,PT120=85)
        self.post(now-60,LT607=90)
        self.post(now-5,LT607=40)
        with TestClient(create_app(self.cfg,self.db,False)) as client, patch("liquefacteur_app.time.time",return_value=now):
            def events(params):
                return client.get("/api/status?"+params).json()["events"]
            self.assertEqual([e["level_name"] for e in events("jours=1")],["retour","haut"])
            self.assertEqual(len(events("jours=7")),3)
            self.assertEqual(events("jours=7&filtre=PT612&limit=1")[0]["level_name"],"bas")
            self.assertEqual(events("jours=1&filtre=PT612"),[])
            self.assertEqual(len(events("jours=0&filtre=alarm")),2)
            self.assertEqual(len(events("jours=30&filtre=retour")),1)
            self.assertEqual(client.get("/api/status?jours=999").status_code,422)
