"""Carga y guardado de configuración (config.yaml) y credenciales (.env)."""
from __future__ import annotations

import copy
import os
import re
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.yaml"
ENV_PATH = BASE_DIR / ".env"

ENV_KEYS = ["JIRA_URL", "JIRA_EMAIL", "JIRA_TOKEN", "APP_PASSWORD"]


# ----------------------------------------------------------------- config.yaml
def load_config() -> dict:
    with open(CONFIG_PATH, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    return cfg


def save_config(cfg: dict) -> None:
    # copia de respaldo por si algo sale mal
    if CONFIG_PATH.exists():
        (BASE_DIR / "config.backup.yaml").write_text(
            CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8"
        )
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False, width=120)


def data_dir(cfg: dict) -> Path:
    d = Path(cfg.get("app", {}).get("carpeta_datos", "data"))
    if not d.is_absolute():
        d = BASE_DIR / d
    d.mkdir(parents=True, exist_ok=True)
    return d


# ----------------------------------------------------------------------- .env
def load_env() -> dict:
    """Lee .env (si existe) y variables de entorno. Las de entorno tienen prioridad."""
    values = {k: "" for k in ENV_KEYS}
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    for k in ENV_KEYS:
        if os.environ.get(k):
            values[k] = os.environ[k]
    return values


def save_env(values: dict) -> None:
    current = load_env()
    current.update({k: v for k, v in values.items() if v is not None})
    lines = ["# Generado por la app. No compartir este archivo."]
    for k in ENV_KEYS:
        lines.append(f"{k}={current.get(k, '')}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(ENV_PATH, 0o600)
    except OSError:
        pass


# -------------------------------------------------------------------- helpers
def parse_filter_id(value: str) -> str:
    """Acepta '12345' o un link completo '...issues/?filter=12345' y devuelve '12345'."""
    if not value:
        return ""
    value = str(value).strip()
    m = re.search(r"filter[=/](-?\d+)", value)
    if m:
        return m.group(1)
    m = re.fullmatch(r"-?\d+", value)
    return value if m else ""


def build_jql(cfg: dict, sprint: str | None = None) -> str:
    j = cfg.get("jira", {})
    jql = (j.get("jql") or "").strip()
    if jql:
        if "{sprint}" in jql:
            if not sprint:
                raise ValueError("El JQL usa {sprint} pero no se indicó el nombre del sprint.")
            jql = jql.replace("{sprint}", sprint)
        return jql
    fid = parse_filter_id(j.get("filtro_id", ""))
    if not fid:
        raise ValueError("Configura un filtro_id o un JQL en config.yaml / pestaña Configuración.")
    return f"filter = {fid}"


PATRON_SPRINT_DEFAULT = r"PI\s*\d+\.\d+"


def normaliza_sprint(nombre, cfg: dict) -> str:
    """Deja sólo la parte que identifica al sprint (ej. "QA - PI34.1 Automation" -> "PI34.1").

    El patrón (regex) se configura en sprints.patron; si no coincide se usa el nombre tal cual.
    """
    nombre = str(nombre or "").strip()
    patron = (cfg.get("sprints", {}) or {}).get("patron", PATRON_SPRINT_DEFAULT)
    if not nombre or not patron:
        return nombre
    try:
        m = re.search(patron, nombre, re.IGNORECASE)
    except re.error:
        return nombre
    return re.sub(r"\s+", "", m.group(0)).upper() if m else nombre


def status_lookup(cfg: dict) -> dict:
    """{'in qa': 'Verifying', ...} en minúsculas."""
    out = {}
    for bucket, statuses in (cfg.get("mapeo_estados") or {}).items():
        for s in statuses or []:
            out[str(s).strip().lower()] = bucket
    return out


def deep_copy(cfg: dict) -> dict:
    return copy.deepcopy(cfg)
