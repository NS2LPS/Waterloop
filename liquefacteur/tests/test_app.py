"""Tests hors réseau avec MySQL simulé par SQLite et ntfy simulé en mémoire."""
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from configuration import Settings, load_settings
from parametres import Sensor, load_sensors
from liquefacteur_app import create_app, notify
from stockage import LIVE, COLD, EVENTS, Store, bucket_size


def fixture(**kwargs):
    sensors = {
        "PT612": Sensor("PT612", "Pression", "bar", True, True, 1.2, 1.6, 3, cloudflare=True),
        "LT607": Sensor("LT607", "Niveau", "%", True, True, 20., 80., cloudflare=True),
        "PT120": Sensor("PT120", "Pression", "bar", True, True, 60., 110., cloudflare=True)
    }
    return Settings(sensors=sensors, **kwargs)


class TestDB:
    """Traduction minimale du dialecte SQL pour les tests uniquement."""
    __test__ = False

    def __init__(self):
        self.conn = sqlite3.connect(":memory:", check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.Lock()

    @contextmanager
    def transaction(self):
        with self.lock, self.conn:
            yield SQLiteCursor(self.conn.cursor())


class SQLiteCursor:
    def __init__(self, cur):
        self.cur = cur

    def execute(self, query, args=()):
        query = query.replace(" DIV ", " / ").replace(" FOR UPDATE", "").replace("%s", "?")
        query = re.sub(r",\s*INDEX .*?\) ENGINE=InnoDB", ")", query, flags=re.S)
        query = query.replace(" ENGINE=InnoDB", "")
        query = query.replace("BIGINT AUTO_INCREMENT PRIMARY KEY", "INTEGER PRIMARY KEY AUTOINCREMENT")
        query = query.replace("ON DUPLICATE KEY UPDATE sensor=sensor", "ON CONFLICT(sensor) DO NOTHING")
        self.cur.execute(query, args)
        self.rowcount = self.cur.rowcount

    def fetchone(self):
        row = self.cur.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        return [dict(row) for row in self.cur.fetchall()]


class Tests(unittest.TestCase):
    def setUp(self):
        self.db = TestDB()
        self.addCleanup(self.db.conn.close)
        self.cfg = fixture(batch_size=2, recovery_minutes=2)
        self.store = Store(self.cfg, self.db)
        self.store.initialize()

    def insert(self, tag, value, ts):
        with patch("stockage.time.time", return_value=ts):
            self.store.insert(tag, value)

    def test_favicon(self):
        with TestClient(create_app(self.cfg, self.db, False)) as client:
            for path in ("/", "/archive", "/alarmes"):
                page = client.get(path).text
                self.assertIn('rel="icon" href="/static/favicon.svg"', page)
                self.assertIn('rel="icon" href="/favicon.ico"', page)
            svg = client.get("/static/favicon.svg")
            self.assertEqual(svg.headers["content-type"].split(";")[0], "image/svg+xml")
            self.assertIn("⁴He", svg.text)
            ico = client.get("/favicon.ico")
            self.assertEqual(ico.headers["content-type"], "image/x-icon")
            self.assertTrue(ico.content.startswith(b"\x00\x00\x01\x00"))

    def test_phone_footer(self):
        dashboard = "https://remote-dashboard.lps-monitoring.workers.dev/liquefier"
        qr = "/static/liquefier_dashboard_qr.png"
        with TestClient(create_app(self.cfg, self.db, False)) as client:
            for path in ("/", "/archive", "/alarmes"):
                page = client.get(path).text
                self.assertIn("lps-liquefier-8f4a92", page)
                self.assertIn(f'href="{dashboard}"', page)
                self.assertIn(f'href="{qr}" target="_blank"', page)
            image = client.get(qr)
            self.assertEqual(image.status_code, 200)
            self.assertEqual(image.headers["content-type"], "image/png")
            self.assertTrue(image.content.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_api(self):
        with TestClient(create_app(self.cfg, self.db, False)) as client:
            for path in ("/", "/archive", "/alarmes", "/static/dashboard.js", "/static/style.css", "/plotly.js"):
                self.assertEqual(client.get(path).status_code, 200)
            state = client.get("/api/status").json()
            self.assertTrue(all(x["state"] == "absent" for x in state["sensors"]))
            ts = state["now"]
            for name, value in [("pcvue_pt612", "1.34027779102325"), ("LT607","25.1446762084961"), ("PT120","86.1417846679688")]:
                res = client.post("/api/data", json=dict(sensor=name,value=value,qualite_opc=192,
                                    lecture_utc="2026-12-14T16:27:42.2919726Z",
                                    horodatage_opc_utc="2026-12-14T16:27:02.7680000Z"))
                self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(client.post("/api/data",json={"sensor":"o2_helium","value":12}).status_code,400)
            for bad in ({"value":"nan"},{"value":"inf"},{"value":True},{"qualite_opc":0},{"qualite_opc":64},{"value":None}):
                payload = dict(sensor="PT612",value="1.2")
                payload.update(bad)
                self.assertEqual(client.post("/api/data",json=payload).status_code,422)
            data = client.get("/api/status").json()
            self.assertTrue(all(s["state"]=="normal" for s in data["sensors"]))
            self.assertEqual(data["sensors"][-1]["unit"],"bar")
            result = client.get(f"/api/history?start={ts-86400}&end={ts+5}&sensor=PT120").json()
            self.assertEqual(list(result["series"]), ["PT120"])
            self.assertEqual(max(v for v in result["series"]["PT120"] if v),86.1417846679688)
            self.assertEqual(client.get("/api/history?start=50&end=2").status_code,400)
            self.assertEqual(client.get("/api/history?start=1&end=2&sensor=invalid").status_code,400)
            self.insert("LT607",23,ts-600)
            self.assertEqual(client.get("/api/status").json()["sensors"][1]["state"],"ancien")

    def test_archives(self):
        for t in (60,120,121,360,600):
            self.insert("PT120",float(t),t)
        before = self.store.history(60,600,["PT120"])
        self.assertEqual(before["series"]["PT120"][1],120.5)
        self.assertIsNone(before["series"]["PT120"][2])
        for n in (2,1,0):
            self.assertEqual(self.store.archive_batch(360),n)
        self.assertEqual(before,self.store.history(60,600,["PT120"]))
        self.assertEqual(self.db.conn.execute(f"SELECT COUNT(*) FROM {COLD}").fetchone()[0],3)
        self.assertEqual(self.db.conn.execute(f"SELECT COUNT(*) FROM {LIVE}").fetchone()[0],2)
        for t in [1,86400,7*86400,90*86400,20*365*86400]:
            self.assertLessEqual(t//bucket_size(0,t)+1,2000)

    def test_archive_rollback(self):
        self.insert("LT607",30,10)
        self.db.conn.execute(f"CREATE TRIGGER blocked BEFORE DELETE ON {LIVE} BEGIN SELECT RAISE(FAIL,'blocked'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.archive_batch(100)
        self.assertEqual(self.db.conn.execute(f"SELECT COUNT(*) FROM {LIVE}").fetchone()[0],1)
        self.assertEqual(self.db.conn.execute(f"SELECT COUNT(*) FROM {COLD}").fetchone()[0],0)

    def test_confirmation_and_recovery(self):
        for t,v in [(0,1.2),(60,1.6),(120,1.1),(500,1.1)]:
            self.insert("PT612",v,t)
        self.assertEqual(self.store.snapshot()[1],[])
        for t,v in [(560,1.1),(620,1.1),(680,1.3),(740,1.1),(800,1.3),(1200,1.3),(1260,1.3)]:
            self.insert("PT612",v,t)
        self.assertEqual(len(self.store.snapshot()[1]),1)
        self.insert("LT607",25,1260)
        self.insert("PT120",86,1260)
        self.insert("PT612",1.3,1380)
        self.assertEqual([r["level_name"] for r in self.store.snapshot()[1]],["retour","bas"])
        self.assertIsNone(self.store.pending(2000))
        self.assertEqual(self.store.snapshot()[1][0]["delivery"],"off")

    def test_ntfy(self):
        cfg=fixture(demo=False,ntfy_server="https://example.invalid",ntfy_topic="test")
        self.store=Store(cfg,self.db)
        for t in (10,70,130):
            self.insert("PT120",170,t)
        event=self.store.pending(130)
        self.assertEqual(event["level_name"],"haut")
        with patch("liquefacteur_app.urlopen",side_effect=TimeoutError()):
            self.assertFalse(notify(cfg,event))
        self.store.delivery(event,False,130)
        self.assertIsNone(self.store.pending(131))
        event=self.store.pending(150)
        with patch("liquefacteur_app.urlopen") as send:
            send.return_value.__enter__.return_value.status=200
            self.assertTrue(notify(cfg,event))
            self.assertIn(b"PT120",send.call_args.args[0].data)
        self.store.delivery(event,True,150)
        self.assertIsNone(self.store.pending(200))
        self.assertEqual(self.store.snapshot()[1][0]["delivery"],"sent")

    def test_config(self):
        with self.assertRaises(ValidationError):
            fixture(port=70000)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{},clear=True):
            path=Path(tmp)/"liquefacteur"
            path.mkdir()
            (path.parent/".env").write_text("WATERLOOP_DB_NAME=base_test\nWATERLOOP_NTFY_TOPIC=ne_pas_reprendre\n")
            (path/"liquefacteur.env").write_text("LIQUEFACTEUR_PORT=8099\n")
            (path/"parametres.json").write_text(json.dumps({
                "PT120":dict(unite="bar",description="Test",alarme=False,tracer=False)
            }))
            cfg=load_settings(path)
            self.assertEqual(cfg.port,8099)
            self.assertEqual(cfg.db_name,"base_test")
            self.assertFalse(cfg.ntfy_topic)
            self.assertEqual(cfg.sensors["PT120"].classify(500),"normal")
            self.assertTrue(cfg.demo)


    def test_json_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"parametres.json"
            path.write_text(json.dumps({
                "TT555":dict(unite="°C",description="Température",alarme=False,tracer=False),
                "PI012":dict(unite="bar",description="Pression",alarme=True,seuil_bas=1,tracer=True),
                "L1":dict(unite="%",description="Niveau",alarme=True,seuil_bas=None,seuil_haut=90,tracer=False),
                "F1":dict(unite="m³/h",description="Débit",alarme=False,tracer=True,seuil_bas=50)
            }))
            cfg=Settings(sensors=load_sensors(path),confirmation_count=1)
        with TestClient(create_app(cfg, self.db, False)) as client:
            for tag, value in [("TT555",200),("F1",0),("PI012",1),("L1",90)]:
                self.assertEqual(client.post("/api/data",json=dict(sensor=tag,value=value)).status_code,200)
            self.assertEqual(client.post("/api/data",json=dict(sensor="PT612",value=1)).status_code,400)
            status=client.get("/api/status").json()
            self.assertEqual([s["state"] for s in status["sensors"]],["mesure","normal","normal","mesure"])
            self.assertEqual(status["events"],[])
            t=status["now"]
            url=f"/api/history?start={t-60}&end={t+5}"
            self.assertEqual(list(client.get(url+"&traces=true").json()["series"]),["PI012","F1"])
            self.assertEqual(client.get(url+"&sensor=TT555&traces=true").json()["series"],{})
            self.assertEqual(Store(cfg,self.db).archive_batch(t+60),4)
            self.assertIn(200,client.get(url).json()["series"]["TT555"])
            for tag,value in [("PI012",0.9),("L1",95),("L1",80),("PI012",1.1)]:
                client.post("/api/data",json=dict(sensor=tag,value=value)).raise_for_status()
            events=client.get("/api/status").json()["events"]
            self.assertEqual([e["level_name"] for e in events],["retour","haut","bas"])

    def test_json_rejected(self):
        valid=dict(unite="%",description="Essai",alarme=True,tracer=True,seuil_haut=8)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"parametres.json"
            for changes in (dict(seuil_bas=8),dict(seuil_haut=None),dict(seuil_haut=True),
                            dict(seuil_haut=float("inf")),dict(tracer="oui"),dict(unite=""),
                            dict(cloudflare="true"),dict(cloudflare=1),dict(cloudflare=None),
                            dict(alarme=0),dict(decimales=10),dict(trace=True)):
                path.write_text(json.dumps({"L1":{**valid,**changes}}))
                with self.assertRaisesRegex(ValueError,"L1"):
                    load_sensors(path)
            for raw in ("{}", "[]", "{", '{"A":1,"A":2}', json.dumps({"a":valid,"A":valid}),
                        json.dumps({"GLOBAL":valid})):
                path.write_text(raw)
                with self.assertRaises(ValueError):
                    load_sensors(path)

    def test_removed_sensor_pending(self):
        cfg=fixture(demo=False,ntfy_server="https://example.invalid",ntfy_topic="test",confirmation_count=1)
        self.store=Store(cfg,self.db)
        self.insert("PT120",150,60)
        del cfg.sensors["PT120"]
        changed=Store(cfg,self.db)
        self.assertIsNone(changed.pending(90))
        self.assertEqual(changed.snapshot()[1][0]["delivery"],"cancelled")


if __name__=="__main__":
    unittest.main()
