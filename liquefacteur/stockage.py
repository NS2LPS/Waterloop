"""Lecture et archivage transactionnel. Toutes les dates en base sont des secondes UTC."""
import hashlib
import json
import math
import time
from contextlib import contextmanager, closing

from mysql.connector.pooling import MySQLConnectionPool

LIVE = "liquefacteur_mesures"
COLD = "liquefacteur_mesures_archive"
STATE = "liquefacteur_etats"
EVENTS = "liquefacteur_alarmes"


class MySQL:
    def __init__(self, cfg):
        self.pool = MySQLConnectionPool(
            pool_name="liquefacteur", pool_size=5, pool_reset_session=True,
            host=cfg.db_host, port=cfg.db_port, user=cfg.db_user, password=cfg.db_password,
            database=cfg.db_name, charset="utf8mb4", collation="utf8mb4_unicode_ci",
            autocommit=False, connection_timeout=5,
        )

    @contextmanager
    def transaction(self):
        with closing(self.pool.get_connection()) as db:
            try:
                with closing(db.cursor(dictionary=True, buffered=True)) as cur:
                    yield cur
                db.commit()
            except Exception:
                db.rollback()
                raise


def bucket_size(start, end):
    width = math.ceil((end - start + 1) / 2000)
    return next((n for n in (60, 300, 900, 1800, 3600, 10800, 21600, 43200, 86400, 604800)
                 if n >= width), width)


def rule_key(sensor, cfg):
    return json.dumps([sensor.low, sensor.high, cfg.demo])


def evolve(sensor, row, value, now, cfg):
    """Rouge au dépassement, notification après confirmation, retour après stabilité."""
    level = sensor.classify(value)
    rule = rule_key(sensor, cfg)
    fresh = row["ts"] is not None and 0 <= now - row["ts"] <= cfg.stale_seconds
    unchanged = row["rule_key"] == rule
    same = fresh and unchanged and level == row["level_name"]
    count = min(row["streak"] + 1, cfg.confirmation_count) if same else 1
    active = row["confirmed"] if unchanged else None
    event = None
    if level == "normal":
        active = None
    elif level != active and count >= cfg.confirmation_count:
        active = event = level
    return (level, count, active, rule), event


class Store:
    def __init__(self, cfg, db):
        self.cfg, self.db = cfg, db
        self.sensors = cfg.sensors
        self.monitored = [s for s in self.sensors.values() if s.alarm]
        signature = sorted((s.tag, s.low, s.high) for s in self.monitored)
        self.rules = hashlib.sha256(json.dumps([signature, cfg.demo, cfg.notify]).encode()).hexdigest()

    def initialize(self):
        with self.db.transaction() as cur:
            for table, auto in ((LIVE, "AUTO_INCREMENT"), (COLD, "")):
                cur.execute(f"""CREATE TABLE IF NOT EXISTS {table} (
                    id BIGINT {auto} PRIMARY KEY, ts BIGINT NOT NULL,
                    sensor VARCHAR(20) NOT NULL, reading DOUBLE NOT NULL,
                    quality INT, opc_utc VARCHAR(40), read_utc VARCHAR(40),
                    INDEX by_sensor (sensor,ts), INDEX by_time (ts,id)
                ) ENGINE=InnoDB""")
            cur.execute(f"""CREATE TABLE IF NOT EXISTS {STATE} (
                sensor VARCHAR(20) PRIMARY KEY, ts BIGINT, reading DOUBLE,
                level_name VARCHAR(10), streak INT NOT NULL DEFAULT 0,
                confirmed VARCHAR(10), normal_since BIGINT, rule_key VARCHAR(120),
                quality INT, opc_utc VARCHAR(40), read_utc VARCHAR(40)
            ) ENGINE=InnoDB""")
            cur.execute(f"""CREATE TABLE IF NOT EXISTS {EVENTS} (
                id BIGINT AUTO_INCREMENT PRIMARY KEY, sensor VARCHAR(20) NOT NULL,
                ts BIGINT NOT NULL, reading DOUBLE, level_name VARCHAR(10) NOT NULL,
                demo TINYINT NOT NULL, delivery VARCHAR(20) NOT NULL, attempts INT DEFAULT 0,
                next_try BIGINT NOT NULL, INDEX by_delivery (delivery, next_try),
                INDEX by_time (ts,id)
            ) ENGINE=InnoDB""")
            for tag in [*self.sensors, "GLOBAL"]:
                cur.execute(f"INSERT INTO {STATE} (sensor) VALUES (%s) ON DUPLICATE KEY UPDATE sensor=sensor", (tag,))

    def _record(self, cur, tag, value, now, level):
        delivery = "pending" if self.cfg.notify else "off"
        cur.execute(f"""INSERT INTO {EVENTS}
            (sensor,ts,reading,level_name,demo,delivery,next_try)
            VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (tag, now, value, level, int(self.cfg.demo), delivery, now))

    def _green(self, row, sensor, now):
        return (row["ts"] is not None and 0 <= now - row["ts"] <= self.cfg.stale_seconds
                and sensor.classify(row["reading"]) == "normal")

    def _recovery(self, cur, global_row, now, opened=False, gap=False):
        """Le verrou GLOBAL sérialise les POST et le retour commun à la normale."""
        active = opened or (global_row["rule_key"] == self.rules and global_row["confirmed"])
        since = None if gap or opened else global_row["normal_since"]
        if not active:
            return
        cur.execute(f"SELECT * FROM {STATE} WHERE sensor <> 'GLOBAL'")
        rows = {r["sensor"]: r for r in cur.fetchall()}
        if not self.monitored or not all(self._green(rows[s.tag], s, now) for s in self.monitored):
            since = None
        else:
            if since is None:
                since = now
            if now - since >= self.cfg.recovery_minutes * 60:
                self._record(cur, "GLOBAL", None, now, "retour")
                active, since = False, None
        cur.execute(f"""UPDATE {STATE} SET confirmed=%s,normal_since=%s,rule_key=%s
                        WHERE sensor='GLOBAL'""", ("ouvert" if active else None, since, self.rules))

    @staticmethod
    def _lock(cur):
        cur.execute(f"SELECT * FROM {STATE} WHERE sensor='GLOBAL' FOR UPDATE")
        return cur.fetchone()

    def check_recovery(self):
        with self.db.transaction() as cur:
            self._recovery(cur, self._lock(cur), int(time.time()))

    def insert(self, tag, value, quality=None, opc=None, read=None):
        sensor = self.sensors[tag]
        with self.db.transaction() as cur:
            global_row = self._lock(cur)
            cur.execute(f"SELECT * FROM {STATE} WHERE sensor=%s FOR UPDATE", (tag,))
            previous = cur.fetchone()
            now = int(time.time())
            state, event = evolve(sensor, previous, value, now, self.cfg)
            cur.execute(f"""INSERT INTO {LIVE} (ts,sensor,reading,quality,opc_utc,read_utc)
                             VALUES (%s,%s,%s,%s,%s,%s)""", (now, tag, value, quality, opc, read))
            cur.execute(f"""UPDATE {STATE} SET ts=%s,reading=%s,level_name=%s,streak=%s,
                        confirmed=%s,rule_key=%s,quality=%s,opc_utc=%s,read_utc=%s
                        WHERE sensor=%s""", (now, value, *state, quality, opc, read, tag))
            if event:
                self._record(cur, tag, value, now, event)
            gap = sensor in self.monitored and (previous["ts"] is None or
                not 0 <= now - previous["ts"] <= self.cfg.stale_seconds)
            self._recovery(cur, global_row, now, opened=bool(event), gap=gap)
        return now

    def snapshot(self, limit=12, since=0, event_filter=""):
        where, params = "ts >= %s", [since]
        if event_filter == "alarm":
            where += " AND level_name <> 'retour'"
        elif event_filter == "retour":
            where += " AND level_name = 'retour'"
        elif event_filter:
            where += " AND sensor = %s"
            params.append(event_filter)
        with self.db.transaction() as cur:
            cur.execute(f"SELECT * FROM {STATE}")
            rows = {r["sensor"]: r for r in cur.fetchall()}
            cur.execute(f"""SELECT ts,sensor,reading,level_name,demo,delivery FROM {EVENTS}
                         WHERE {where} ORDER BY ts DESC,id DESC LIMIT %s""", (*params, limit))
            events = cur.fetchall()
        return rows, events

    def history(self, start, end, tags):
        width = bucket_size(start, end)
        count = (end - start) // width + 1
        series = {tag: [None] * count for tag in tags}
        if not tags:
            return dict(start=start, end=end, step=width, series=series)
        names = ",".join(["%s"] * len(tags))
        def query(table):
            return f"""SELECT sensor,ts,reading FROM {table}
                       WHERE ts BETWEEN %s AND %s AND sensor IN ({names})"""
        params = (start, end, *tags)
        with self.db.transaction() as cur:
            cur.execute(f"""SELECT sensor, ((ts - %s) DIV %s) AS bucket,
                    AVG(reading) AS mean_value
                FROM ({query(LIVE)} UNION ALL {query(COLD)}) AS samples
                GROUP BY sensor,bucket ORDER BY sensor,bucket""",
                (start, width, *params, *params))
            for r in cur.fetchall():
                series[r["sensor"]][int(r["bucket"])] = float(r["mean_value"])
        return dict(start=start, end=end, step=width, series=series)

    def archive_batch(self, cutoff):
        # Déplacer exactement les mêmes identifiants dans la même transaction.
        with self.db.transaction() as cur:
            cur.execute(f"""SELECT id FROM {LIVE} WHERE ts < %s ORDER BY ts,id
                           LIMIT %s FOR UPDATE""", (cutoff, self.cfg.batch_size))
            ids = tuple(r["id"] for r in cur.fetchall())
            if not ids:
                return 0
            marks = ",".join(["%s"] * len(ids))
            cols = "id,ts,sensor,reading,quality,opc_utc,read_utc"
            cur.execute(f"""INSERT INTO {COLD} ({cols})
                        SELECT {cols} FROM {LIVE} WHERE id IN ({marks})""", ids)
            if cur.rowcount != len(ids):
                raise RuntimeError("Copie incomplète du lot, annulation")
            cur.execute(f"DELETE FROM {LIVE} WHERE id IN ({marks})", ids)
            if cur.rowcount != len(ids):
                raise RuntimeError("Lot modifié, annulation")
        return len(ids)

    def pending(self, now):
        with self.db.transaction() as cur:
            cur.execute(f"""SELECT * FROM {EVENTS} WHERE delivery='pending'
                          ORDER BY id LIMIT 1""")
            event = cur.fetchone()
            if not event or event["next_try"] > now:
                return None
            if event["level_name"] != "retour":
                sensor = self.sensors.get(event["sensor"])
                if not sensor or not sensor.alarm or sensor.classify(event["reading"]) != event["level_name"]:
                    cur.execute(f"UPDATE {EVENTS} SET delivery='cancelled' WHERE id=%s", (event["id"],))
                    return None
            else:
                cur.execute(f"SELECT * FROM {STATE}")
                rows = {r["sensor"]: r for r in cur.fetchall()}
                cur.execute(f"""SELECT COUNT(*) AS n FROM {EVENTS}
                    WHERE delivery='sent' AND id < %s AND id > (
                        SELECT COALESCE(MAX(id),0) FROM {EVENTS} WHERE level_name='retour' AND id < %s
                    )""", (event["id"], event["id"]))
                delivered = cur.fetchone()["n"] > 0
                cur.execute(f"SELECT id FROM {EVENTS} WHERE id > %s LIMIT 1", (event["id"],))
                newer = cur.fetchone() is not None
                if (not delivered or newer or rows["GLOBAL"]["rule_key"] != self.rules
                        or not all(self._green(rows[s.tag], s, now) for s in self.monitored)):
                    cur.execute(f"UPDATE {EVENTS} SET delivery='cancelled' WHERE id=%s", (event["id"],))
                    return None
            return event

    def delivery(self, event, success, now):
        attempts = event["attempts"] + 1
        status = "sent" if success else ("failed" if attempts >= 5 else "pending")
        with self.db.transaction() as cur:
            cur.execute(f"""UPDATE {EVENTS} SET attempts=%s,delivery=%s,next_try=%s
                      WHERE id=%s""", (attempts, status, now + 15 * 2**(attempts - 1), event["id"]))
