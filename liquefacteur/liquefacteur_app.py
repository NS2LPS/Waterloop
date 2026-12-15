"""Lancement depuis ce dossier avec python liquefacteur_app.py."""
import asyncio
import json
import logging
import threading
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.request import Request, urlopen

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from mysql.connector import Error as MySQLError
from plotly.offline import get_plotlyjs
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from configuration import PARIS, Settings, load_settings
from publication import Publisher
from stockage import MySQL, Store, rule_key

WEB = Path(__file__).parent / "web"
logger = logging.getLogger("uvicorn.error")


class Measurement(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    sensor: str = Field(min_length=1, max_length=40)
    value: float
    qualite_opc: int | None = Field(default=None, ge=0, le=65535, strict=True)
    horodatage_opc_utc: AwareDatetime | None = None
    lecture_utc: AwareDatetime | None = None

    @field_validator("value", mode="before")
    @classmethod
    def numeric(cls, v):
        if isinstance(v, bool):
            raise ValueError("Mesure numérique requise")
        return v

    @field_validator("qualite_opc")
    @classmethod
    def good(cls, q):
        if q is not None and (q & 192) != 192:
            raise ValueError("Qualité OPC invalide")
        return q


def iso(date):
    return date.astimezone(timezone.utc).isoformat() if date else None


def notify(cfg, event):
    normal = event["level_name"] == "retour"
    moment = datetime.fromtimestamp(event["ts"], PARIS).strftime("%d/%m/%Y %H:%M:%S")
    if normal:
        message = f"Liquéfacteur · Tous les capteurs surveillés sont au vert le {moment} (Paris)."
    else:
        sensor = cfg.sensors[event["sensor"]]
        message = (f"{sensor.tag} · {sensor.label} · seuil {event['level_name']} dépassé\n"
                   f"{event['reading']:.{sensor.digits}f} {sensor.unit} le {moment} (Paris)")
    body = dict(topic=cfg.ntfy_topic, message=message,
                title="Retour à la normale" if normal else "Alarme liquéfacteur",
                tags=["white_check_mark" if normal else "warning"],
                priority=3 if normal else ["min","low","default","high","urgent"].index(cfg.ntfy_priority)+1)
    req = Request(cfg.ntfy_server.rstrip("/") + "/", data=json.dumps(body).encode(),
                  headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=5) as response:
            return 200 <= response.status < 300
    except (OSError, ValueError):
        logger.warning("Échec ntfy pour l'événement %s", event["id"])
        return False


def maintenance(store, stop):
    """Un seul processus, indépendant des navigateurs et des POST."""
    cfg = store.cfg
    next_archive = 0.0
    while not stop.is_set():
        try:
            now = int(time.time())
            if cfg.recovery_minutes:
                store.check_recovery()
            if cfg.notify:
                event = store.pending(now)
                if event:
                    store.delivery(event, notify(cfg, event), now)
            if time.monotonic() >= next_archive:
                moved = store.archive_batch(now - cfg.retention_days * 86400)
                if moved:
                    logger.info("Archivage de %s mesures", moved)
                if moved == cfg.batch_size:
                    stop.wait(0.25)
                    continue
                next_archive = time.monotonic() + cfg.archive_seconds
        except Exception:
            logger.exception("Maintenance du liquéfacteur interrompue, nouvel essai prévu")
        stop.wait(5)


def create_app(cfg: Settings, db=None, background=True):
    sensors = cfg.sensors

    @asynccontextmanager
    async def lifespan(api):
        store = Store(cfg, db if db is not None else MySQL(cfg))
        store.initialize()
        api.state.store = store
        api.state.publisher = None
        publishing = None
        stop = threading.Event()
        worker = threading.Thread(target=maintenance, args=(store, stop), daemon=True)
        if background:
            worker.start()
            if cfg.publish_token.get_secret_value().strip():
                api.state.publisher = Publisher(cfg)
                publishing = asyncio.create_task(api.state.publisher.run())
            else:
                logger.warning("Publication Cloudflare désactivée, PUBLISH_TOKEN absent")
        try:
            yield
        finally:
            stop.set()
            if publishing is not None:
                publishing.cancel()
                with suppress(asyncio.CancelledError):
                    await publishing
            if background:
                worker.join(timeout=10)

    api = FastAPI(title="Liquéfacteur", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    api.mount("/static", StaticFiles(directory=WEB), name="static")
    plotly = get_plotlyjs()

    @api.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        return JSONResponse({"detail": "Requête invalide. Vérifiez les champs, les dates, la valeur et la qualité OPC."}, 422)

    @api.exception_handler(MySQLError)
    async def db_error(request, exc):
        logger.error("MySQL indisponible, code %s", exc.errno)
        return Response("Base indisponible", status_code=503)

    @api.get("/", include_in_schema=False)
    @api.get("/archive", include_in_schema=False)
    @api.get("/alarmes", include_in_schema=False)
    def page():
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    @api.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(WEB / "favicon.ico", media_type="image/x-icon")

    @api.get("/plotly.js", include_in_schema=False)
    def local_plotly():
        return Response(plotly, media_type="application/javascript",
                        headers={"Cache-Control": "public, max-age=86400"})

    @api.post("/api/data")
    def ingest(payload: Measurement):
        tag = payload.sensor.strip().upper()
        if tag not in sensors:
            tag = tag.removeprefix("PCVUE_")
        if tag not in sensors:
            raise HTTPException(400, "Capteur inconnu")
        now = api.state.store.insert(tag, payload.value, payload.qualite_opc,
                                     iso(payload.horodatage_opc_utc), iso(payload.lecture_utc))
        if api.state.publisher is not None:
            api.state.publisher.submit(sensors[tag], payload.value)
        return {"status": "ok", "timestamp": now, "sensor": tag, "value": str(payload.value)}

    @api.get("/api/status")
    def status(limit: int = Query(12, ge=1, le=500), jours: Literal["1", "7", "30", "365", "0"] = "0",
               filtre: str = Query("", max_length=20)):
        now = int(time.time())
        since = now - int(jours) * 86400 if jours != "0" else 0
        rows, events = api.state.store.snapshot(limit, since, filtre)
        global_row = rows["GLOBAL"]
        episode = bool(global_row["confirmed"] and global_row["rule_key"] == api.state.store.rules)
        values = []
        for tag, sensor in sensors.items():
            row = rows[tag]
            value, ts = row["reading"], row["ts"]
            if ts is None:
                state = "absent"
            elif not 0 <= now - ts <= cfg.stale_seconds:
                state = "ancien"
            elif not sensor.alarm:
                state = "mesure"
            else:
                state = sensor.classify(value)
            same_rule = sensor.alarm and row["rule_key"] == rule_key(sensor, cfg)
            values.append(dict(**asdict(sensor), state=state, value=value, ts=ts,
                               quality=row["quality"], opc=row["opc_utc"], read=row["read_utc"],
                               confirmed=row["confirmed"] if same_rule else None,
                               streak=row["streak"] if same_rule else 0))
        return dict(now=now, demo=cfg.demo, notify=cfg.notify, episode=episode,
                    normal_since=global_row["normal_since"] if episode else None,
                    recovery_minutes=cfg.recovery_minutes,
                    confirmation=cfg.confirmation_count, stale=cfg.stale_seconds,
                    sensors=values, events=events)

    @api.get("/api/history")
    def history(start: int = Query(ge=0), end: int = Query(ge=0), sensor: str = "", traces: bool = False):
        tags = [sensor.upper()] if sensor else list(sensors)
        end = min(end, int(time.time()))
        if start >= end or any(tag not in sensors for tag in tags):
            raise HTTPException(400, "Période ou capteur incorrect")
        if traces:
            tags = [tag for tag in tags if sensors[tag].plot]
        return api.state.store.history(start, end, tags)

    return api


if __name__ == "__main__":
    import uvicorn
    settings = load_settings()
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, workers=1)
