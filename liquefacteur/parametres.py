"""Lecture du catalogue de mesures du liquéfacteur."""
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Sensor:
    tag: str
    label: str
    unit: str
    alarm: bool
    plot: bool
    low: float | None = None
    high: float | None = None
    digits: int = 2
    cloudflare: bool = False

    def classify(self, value):
        if self.alarm:
            if self.low is not None and value < self.low:
                return "bas"
            if self.high is not None and value > self.high:
                return "haut"
        return "normal"


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"clé en double ({key})")
        obj[key] = value
    return obj


def _limit(section, key):
    value = section.get(key)
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{key} doit être un nombre fini ou null")
    return float(value)


def _sensor(tag, section):
    if not isinstance(section, dict):
        raise ValueError("objet JSON attendu")
    required = {"unite", "description", "alarme", "tracer"}
    unknown = set(section) - required - {"seuil_bas", "seuil_haut", "decimales", "cloudflare"}
    if unknown:
        raise ValueError("champ inconnu " + ", ".join(sorted(unknown)))
    for key in ("unite", "description"):
        if not isinstance(section.get(key), str) or not section[key].strip():
            raise ValueError(f"texte obligatoire ({key})")
    section = {"cloudflare": False, **section}
    for key in ("alarme", "tracer", "cloudflare"):
        if not isinstance(section.get(key), bool):
            raise ValueError(f"{key} doit valoir true ou false")
    unit = section["unite"].strip()
    if re.search(r'[\x00-\x1f<>{}]', unit) or len(unit) > 40:
        raise ValueError("unité incompatible avec le graphique")
    alarm = section["alarme"]
    low = _limit(section, "seuil_bas")
    high = _limit(section, "seuil_haut")
    if alarm and low is None and high is None:
        raise ValueError("alarme activée sans seuil bas ni seuil haut")
    if low is not None and high is not None and low >= high:
        raise ValueError("le seuil bas doit être inférieur au seuil haut")
    digits = section.get("decimales", 2)
    if type(digits) is not int or not 0 <= digits <= 9:
        raise ValueError("decimales doit être un entier de 0 à 9")
    return Sensor(tag, section["description"].strip(), unit, alarm, section["tracer"],
                  low if alarm else None, high if alarm else None, digits,
                  cloudflare=section["cloudflare"])


def load_sensors(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    except (OSError, ValueError) as exc:
        raise ValueError(f"Impossible de lire {path} ({exc})") from exc
    if not isinstance(data, dict) or not data:
        raise ValueError(f"{path} doit contenir au moins un repère PcVue")
    sensors = {}
    for name, section in data.items():
        tag = name.strip().upper()
        try:
            if not re.fullmatch(r"[A-Z0-9_][A-Z0-9_-]{0,19}", tag) or tag == "GLOBAL":
                raise ValueError("repère invalide ou réservé (nom court PcVue de 1 à 20 caractères)")
            if tag in sensors:
                raise ValueError("repère en double")
            sensors[tag] = _sensor(tag, section)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"{path.name} [{name}] — {exc}") from exc
    return sensors
