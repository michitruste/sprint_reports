"""Loading and saving of settings (config.yaml) and credentials (.env)."""
from __future__ import annotations

import copy
import os
import re
import shutil
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = BASE_DIR / "config.yaml"
ENV_PATH = BASE_DIR / ".env"

ENV_KEYS = ["JIRA_URL", "JIRA_EMAIL", "JIRA_TOKEN", "APP_PASSWORD"]


# ----------------------------------------------------------------- config.yaml
#
# config.yaml holds the settings shared by every team plus an `equipos` section with what each team
# changes (deep-merged over the shared settings; lists and the status mapping are replaced as a whole):
#
#   jira: {tipo: cloud, ...}
#   mapeo_estados: {...}
#   equipos:
#     qa-automation:
#       nombre: QA Automation
#       jira: {filtro_id: '12345'}
#       componentes: {valores: [Automation, Framework]}
#   equipo_default: qa-automation
#
# load_config(team) returns the merged settings of one team, with `_equipo: {id, nombre}` added; its data
# (snapshots, notes, Power BI, HTML) lives in <carpeta_datos>/teams/<id>/.

# Settings that always belong to the team (saved under equipos.<id>), even when edited from the app.
TEAM_PATHS = [("jira", "filtro_id"), ("jira", "jql"), ("jira", "sprints_auto"), ("componentes",),
              ("reconstruccion", "boards"), ("reconstruccion", "jql_alcance"), ("app", "equipo")]
# Dicts replaced as a whole by a team override instead of merged key by key.
WHOLE_KEYS = {"mapeo_estados", "estados_jira"}
_FALTA = object()


def _get(d, path):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return _FALTA
        d = d[k]
    return d


def _set(d, path, value):
    for k in path[:-1]:
        if not isinstance(d.get(k), dict):
            d[k] = {}
        d = d[k]
    d[path[-1]] = value


def _del(d, path):
    padres = []
    for k in path[:-1]:
        if not isinstance(d, dict) or k not in d:
            return
        padres.append((d, k))
        d = d[k]
    if isinstance(d, dict):
        d.pop(path[-1], None)
    for padre, k in reversed(padres):  # drop dicts left empty
        if padre[k] == {}:
            padre.pop(k)


def _paths(d: dict, prefix=(), depth=2):
    """Paths of a settings dict down to `depth` levels (WHOLE_KEYS count as one leaf)."""
    for k, v in d.items():
        p = prefix + (k,)
        if isinstance(v, dict) and v and len(p) < depth and k not in WHOLE_KEYS:
            yield from _paths(v, p, depth)
        else:
            yield p


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict) and k not in WHOLE_KEYS:
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def team_id(nombre: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(nombre).lower()).strip("-") or "team"


def load_raw_config() -> dict:
    """config.yaml as it is on disk (shared settings + `equipos`). Migrates older single-team files."""
    with open(CONFIG_PATH, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    if "equipos" not in raw:
        _migrar_a_equipos(raw)
    _migrar_datos(raw)
    return raw


def save_raw_config(raw: dict) -> None:
    raw = {k: v for k, v in raw.items() if k != "_equipo"}
    # backup copy in case something goes wrong
    if CONFIG_PATH.exists():
        (BASE_DIR / "config.backup.yaml").write_text(
            CONFIG_PATH.read_text(encoding="utf-8"), encoding="utf-8"
        )
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        yaml.safe_dump(raw, f, allow_unicode=True, sort_keys=False, width=120)


def _migrar_a_equipos(raw: dict) -> None:
    """Single-team config.yaml -> one team with that filter/components. Runs once, the first time a
    pre-teams config.yaml is loaded."""
    nombre = str((raw.get("app") or {}).get("equipo", "") or "My Team")
    tid = team_id(nombre)
    equipo = {"nombre": nombre}
    for path in TEAM_PATHS:
        v = _get(raw, path)
        if v is not _FALTA:
            if path != ("app", "equipo"):
                _set(equipo, path, v)
            _del(raw, path)
    raw["equipos"] = {tid: equipo}
    raw["equipo_default"] = tid
    save_raw_config(raw)


def _migrar_datos(raw: dict) -> None:
    """Data of a pre-teams installation (<carpeta_datos>/snapshots, notes, reports) -> folder of the
    default team. <carpeta_datos>/powerbi stays: it now holds every team stacked."""
    root = data_root(raw)
    tid = default_team(raw)
    if not tid or not (root / "snapshots").exists():
        return
    destino = root / "teams" / tid
    for nombre in ("snapshots", "reports", "notas_blockers.csv"):
        src = root / nombre
        if src.exists() and not (destino / nombre).exists():
            destino.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(destino / nombre))


def list_teams(raw: dict | None = None) -> list[dict]:
    raw = raw if raw is not None else load_raw_config()
    return [{"id": k, "nombre": (v or {}).get("nombre") or k} for k, v in (raw.get("equipos") or {}).items()]


def default_team(raw: dict | None = None) -> str | None:
    raw = raw if raw is not None else load_raw_config()
    ids = [t["id"] for t in list_teams(raw)]
    d = raw.get("equipo_default")
    return d if d in ids else (ids[0] if ids else None)


def load_config(equipo: str | None = None) -> dict:
    """Settings of one team (shared settings + its overrides). None = default team."""
    raw = load_raw_config()
    equipos = raw.get("equipos") or {}
    base = {k: v for k, v in raw.items() if k not in ("equipos", "equipo_default")}
    tid = equipo or default_team(raw)
    if tid not in equipos:
        if equipo:
            raise ValueError(f"Unknown team '{equipo}'. Teams: {', '.join(equipos) or '(none)'}")
        return base
    over = copy.deepcopy(equipos[tid] or {})
    nombre = str(over.pop("nombre", "") or tid)
    cfg = _merge(base, over)
    cfg.setdefault("app", {})["equipo"] = nombre
    cfg["_equipo"] = {"id": tid, "nombre": nombre}
    return cfg


def save_config(cfg: dict) -> None:
    """Saves the settings of one team: team paths (TEAM_PATHS + whatever the team already overrides)
    go to equipos.<id>; everything else to the shared settings."""
    eq = cfg.get("_equipo")
    if not eq:
        save_raw_config(cfg)
        return
    raw = load_raw_config()
    equipos = raw.get("equipos") or {}
    viejo = equipos.get(eq["id"]) or {}
    propios = set(TEAM_PATHS) | set(_paths({k: v for k, v in viejo.items() if k != "nombre"}))
    nuevo = {k: copy.deepcopy(v) for k, v in cfg.items() if k != "_equipo"}
    nombre = _get(nuevo, ("app", "equipo"))
    equipo = {"nombre": str(nombre).strip() if nombre is not _FALTA and str(nombre).strip() else eq["nombre"]}
    raw_base = {k: v for k, v in raw.items() if k not in ("equipos", "equipo_default")}
    for p in sorted(propios, key=len):
        v = _get(nuevo, p)
        if v is not _FALTA and p != ("app", "equipo"):
            _set(equipo, p, copy.deepcopy(v))
        anterior = _get(raw_base, p)
        if anterior is _FALTA:
            _del(nuevo, p)
        else:
            _set(nuevo, p, copy.deepcopy(anterior))
    nuevo["equipos"] = {**equipos, eq["id"]: equipo}
    nuevo["equipo_default"] = raw.get("equipo_default", eq["id"])
    save_raw_config(nuevo)


def create_team(nombre: str, filtro_id: str = "", jql: str = "") -> str:
    raw = load_raw_config()
    equipos = raw.setdefault("equipos", {})
    base_id = tid = team_id(nombre)
    n = 2
    while tid in equipos:
        tid, n = f"{base_id}-{n}", n + 1
    equipo = {"nombre": nombre.strip()}
    jira = {k: v for k, v in (("filtro_id", parse_filter_id(filtro_id)), ("jql", (jql or "").strip())) if v}
    if jira:
        equipo["jira"] = jira
    equipos[tid] = equipo
    raw.setdefault("equipo_default", tid)
    save_raw_config(raw)
    return tid


def delete_team(tid: str) -> None:
    """Removes the team from config.yaml (its data folder is kept)."""
    raw = load_raw_config()
    equipos = raw.get("equipos") or {}
    if tid in equipos and len(equipos) > 1:
        equipos.pop(tid)
        if raw.get("equipo_default") == tid:
            raw["equipo_default"] = next(iter(equipos))
        save_raw_config(raw)


def set_default_team(tid: str) -> None:
    raw = load_raw_config()
    if tid in (raw.get("equipos") or {}):
        raw["equipo_default"] = tid
        save_raw_config(raw)


def has_filter(cfg: dict) -> bool:
    j = cfg.get("jira", {}) or {}
    return bool((j.get("jql") or "").strip() or parse_filter_id(j.get("filtro_id", "")))


def uses_components(cfg: dict) -> bool:
    """False when the team reports no components (the component page and columns are hidden)."""
    return bool((cfg.get("componentes") or {}).get("valores"))


def data_root(cfg: dict) -> Path:
    d = Path((cfg.get("app") or {}).get("carpeta_datos", "data"))
    if not d.is_absolute():
        d = BASE_DIR / d
    d.mkdir(parents=True, exist_ok=True)
    return d


def data_dir(cfg: dict) -> Path:
    """Data folder of the team in `cfg` (<carpeta_datos>/teams/<id>), or the root without a team."""
    eq = cfg.get("_equipo")
    d = data_root(cfg) / "teams" / eq["id"] if eq else data_root(cfg)
    d.mkdir(parents=True, exist_ok=True)
    return d


# ----------------------------------------------------------------------- .env
def load_env() -> dict:
    """Reads .env (if present) and environment variables. Environment variables take priority."""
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
    lines = ["# Generated by the app. Do not share this file."]
    for k in ENV_KEYS:
        lines.append(f"{k}={current.get(k, '')}")
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        os.chmod(ENV_PATH, 0o600)
    except OSError:
        pass


# -------------------------------------------------------------------- helpers
def parse_filter_id(value: str) -> str:
    """Accepts '12345' or a full link '...issues/?filter=12345' and returns '12345'."""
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
                raise ValueError("The JQL uses {sprint} but no sprint name was given.")
            jql = jql.replace("{sprint}", sprint)
        return jql
    fid = parse_filter_id(j.get("filtro_id", ""))
    if not fid:
        raise ValueError("Set a filtro_id or a JQL in config.yaml / the Settings page.")
    return f"filter = {fid}"


def _patron_clausula_sprint(campo_sprint: str = "") -> re.Pattern:
    """Regex of a JQL condition on the Sprint field: `sprint in openSprints()`, `Sprint = "{sprint}"`,
    `sprint not in futureSprints()`, `cf[10020] in (1, 2)`, `sprint is EMPTY`..."""
    nombres = [r'"?sprint"?']
    m = re.fullmatch(r"customfield_(\d+)", str(campo_sprint or ""))
    if m:
        nombres.append(rf"cf\[{m.group(1)}\]")
    valor = r"""(?:\w+\s*\([^()]*\)|\([^()]*\)|"[^"]*"|'[^']*'|\{sprint\}|[\w.-]+)"""
    operador = r"(?:not\s+in|in|!=|=|is\s+not|is)"
    return re.compile(rf"(?<![\w.\"])(?:{'|'.join(nombres)})\s*{operador}\s*{valor}", re.IGNORECASE)


def jql_reemplaza_sprint(jql: str, clausula: str, campo_sprint: str = "") -> str:
    """Replaces every condition on the Sprint field of `jql` with `clausula`; if it has none,
    adds `AND clausula`. Keeps ORDER BY at the end.

    "project = QA AND sprint in openSprints() ORDER BY rank" + "sprint in (101, 102)"
    -> "project = QA AND sprint in (101, 102) ORDER BY rank"
    """
    jql = str(jql or "").strip()
    m = re.search(r"\s+order\s+by\s+.*$", jql, re.IGNORECASE | re.DOTALL)
    cuerpo, orden = (jql[:m.start()], jql[m.start():]) if m else (jql, "")
    nuevo, n = _patron_clausula_sprint(campo_sprint).subn(clausula, cuerpo)
    if not n:
        nuevo = f"({cuerpo}) AND {clausula}" if cuerpo.strip() else clausula
    return nuevo + orden


def tiene_clausula_sprint(jql: str, campo_sprint: str = "") -> bool:
    return bool(_patron_clausula_sprint(campo_sprint).search(str(jql or "")))


# Two capture groups (PI number, sprint number). Accepts "PI34.1", "PI 34-1", "PI-34.1",
# "PI39 | Sprint 4", "PI39 Sprint 4"... and they all become "PI<n>.<s>".
PATRON_SPRINT_DEFAULT = r"PI\s*[-_.]?\s*(\d{1,3})\s*(?:[._-]|[|:/-]?\s*Sprint\s*[-_#]?)\s*(\d{1,2})\b"
# Older defaults saved in config.yaml: replaced by the current default so they also benefit.
_PATRONES_ANTIGUOS = {r"PI\s*\d+\.\d+"}


def normaliza_sprint(nombre, cfg: dict) -> str:
    """Keeps only the part that identifies the sprint (e.g. "QA - PI34.1 Automation" -> "PI34.1").

    The pattern (regex) is set in sprints.patron. With two capture groups (PI number and sprint
    number) the result is "PI<n>.<s>" ("PI39 | Sprint 4" -> "PI39.4"); without groups, the matched
    text is used without spaces. If it does not match, the name is used as is.
    """
    nombre = str(nombre or "").strip()
    patron = (cfg.get("sprints", {}) or {}).get("patron", PATRON_SPRINT_DEFAULT)
    if patron in _PATRONES_ANTIGUOS:
        patron = PATRON_SPRINT_DEFAULT
    if not nombre or not patron:
        return nombre
    try:
        m = re.search(patron, nombre, re.IGNORECASE)
    except re.error:
        return nombre
    if not m:
        return nombre
    grupos = [g for g in m.groups() if g]
    if len(grupos) >= 2 and grupos[0].isdigit() and grupos[1].isdigit():
        return f"PI{int(grupos[0])}.{int(grupos[1])}"
    return re.sub(r"\s+", "", m.group(0)).upper()


# Jira statusCategory key -> its name in Jira (informative column of the Statuses settings).
JIRA_CAT = {"new": "To Do", "indeterminate": "In Progress", "done": "Done"}


def status_lookup(cfg: dict) -> dict:
    """{'in qa': 'Verifying', ...} in lower case."""
    out = {}
    for bucket, statuses in (cfg.get("mapeo_estados") or {}).items():
        for s in statuses or []:
            out[str(s).strip().lower()] = bucket
    return out


def deep_copy(cfg: dict) -> dict:
    return copy.deepcopy(cfg)
