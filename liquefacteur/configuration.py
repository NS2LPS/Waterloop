"""Configuration locale. Seuls les paramètres de connexion MySQL sont hérités."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo
from parametres import Sensor, load_sensors

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator

ROOT = Path(__file__).resolve().parent
PARIS = ZoneInfo("Europe/Paris")


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    host: str = "0.0.0.0"
    port: int = Field(8082, ge=1, le=65535)
    db_host: str = "127.0.0.1"
    db_port: int = Field(3306, ge=1, le=65535)
    db_name: str = "waterloop"
    db_user: str = "waterloop"
    db_password: str = Field("", repr=False)
    retention_days: int = Field(4, ge=1)
    archive_seconds: int = Field(6 * 3600, ge=60)
    batch_size: int = Field(2000, ge=1, le=20000)
    stale_seconds: int = Field(300, ge=60)
    confirmation_count: int = Field(2, ge=1)
    recovery_minutes: int = Field(0, ge=0)
    publish_token: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    publish_seconds: int = Field(30, ge=1, le=120)
    ntfy_server: str = ""
    ntfy_topic: str = Field("", repr=False)
    ntfy_priority: str = Field("urgent", pattern="^(min|low|default|high|urgent)$")
    demo: bool = True
    sensors: dict[str, Sensor] = Field(default_factory=lambda: load_sensors(ROOT / "parametres.json"))

    @model_validator(mode="after")
    def check_notifications(self):
        if self.ntfy_topic and not self.ntfy_server.startswith(("http://", "https://")):
            raise ValueError("Renseigner NTFY_SERVER avec le protocole et le nom du serveur")
        return self

    @property
    def notify(self):
        return bool(self.ntfy_topic and self.ntfy_server and not self.demo)


def load_settings(root=ROOT):
    variables = {**dotenv_values(root / "liquefacteur.env"), **os.environ}
    args = {}
    for key in ("host", "port", "name", "user", "password"):
        name = "WATERLOOP_DB_" + key.upper()
        if name in os.environ:
            args["db_" + key] = os.environ[name]
    if (root.parent / ".env").is_file():
        for name, value in dotenv_values(root.parent / ".env").items():
            if name in {"WATERLOOP_DB_" + s.upper() for s in ("host", "port", "name", "user", "password")}:
                args.setdefault(name[10:].lower(), value)
    for name, value in variables.items():
        if name.startswith("LIQUEFACTEUR_"):
            key = name.removeprefix("LIQUEFACTEUR_").lower()
            args[key] = value
    args["publish_token"] = SecretStr((variables.get("PUBLISH_TOKEN") or "").strip())
    args["sensors"] = load_sensors(root / "parametres.json")
    return Settings(**args)
