"""Extracción desde Jira -> tabla plana -> snapshot CSV (inicio / cierre / intermedio)."""
from __future__ import annotations

import re
from collections import Counter
from datetime import datetime
from pathlib import Path

import pandas as pd

from .config import build_jql, data_dir, load_env, normaliza_sprint, status_lookup
from .jira_client import BASE_FIELDS, JiraClient

TIPOS = ["inicio", "cierre", "intermedio"]

COLUMNAS = [
    "sprint", "snapshot_tipo", "snapshot_ts", "key", "summary", "issue_type",
    "status", "categoria", "status_category_jira", "assignee", "reporter", "priority",
    "componentes", "componente", "labels", "sprints", "sprint_actual",
    "num_sprints", "bloqueado", "flagged", "bloqueado_desde", "dias_bloqueado",
    "ultimo_comentario", "fecha_ultimo_comentario", "razon_bloqueo", "equipo_responsable", "eta", "proxima_accion",
    "created", "updated", "resolutiondate", "parent",
]


# ---------------------------------------------------------------- utilidades
def slug(text: str) -> str:
    s = re.sub(r"[^\w\-. ]", "", str(text)).strip().replace(" ", "_")
    return s or "sin_nombre"


def _val(v):
    """Convierte cualquier valor de campo de Jira en texto legible."""
    if v is None:
        return ""
    if isinstance(v, list):
        return "; ".join(x for x in (_val(i) for i in v) if x)
    if isinstance(v, dict):
        for k in ("value", "name", "displayName", "key"):
            if v.get(k):
                return str(v[k])
        if v.get("type") == "doc":  # Atlassian Document Format
            return _adf_text(v)
        return ""
    return str(v)


def _adf_text(node) -> str:
    if isinstance(node, dict):
        if node.get("type") == "text":
            return node.get("text", "")
        return " ".join(_adf_text(c) for c in node.get("content", []) or []).strip()
    if isinstance(node, list):
        return " ".join(_adf_text(c) for c in node)
    return ""


def parse_sprints(raw) -> list[dict]:
    """Normaliza el campo Sprint (Cloud = dicts, Server = strings greenhopper)."""
    out = []
    for s in raw or []:
        if isinstance(s, dict):
            out.append({"id": s.get("id"), "name": s.get("name", ""),
                        "state": str(s.get("state", "")).lower()})
        elif isinstance(s, str):
            d = dict(re.findall(r"(\w+)=([^,\]]*)", s))
            out.append({"id": d.get("id"), "name": d.get("name", ""),
                        "state": str(d.get("state", "")).lower()})
    return out


def pick_current_sprint(sprints: list[dict]) -> str:
    if not sprints:
        return ""
    activos = [s for s in sprints if s["state"] == "active"]
    if activos:
        return activos[-1]["name"]
    try:
        return sorted(sprints, key=lambda s: int(s["id"] or 0))[-1]["name"]
    except (TypeError, ValueError):
        return sprints[-1]["name"]


def componente_de(row_components: list[str], labels: list[str], field_val: str, cfg: dict) -> str:
    c = cfg.get("componentes", {})
    fuente = c.get("fuente", "components")
    valores = [str(v) for v in c.get("valores", [])]
    candidatos = {"components": row_components, "labels": labels}.get(
        fuente, [x.strip() for x in field_val.split(";")] if field_val else [])
    low = {v.lower(): v for v in valores}
    for cand in candidatos:
        if cand and cand.lower() in low:
            return low[cand.lower()]
    # coincidencia parcial (ej. "Test Automation" -> Automation)
    for cand in candidatos:
        for v in valores:
            if cand and v.lower() in cand.lower():
                return v
    return c.get("sin_componente", "Otro")


# ------------------------------------------------------------- normalización
def normalize(issues: list[dict], cfg: dict, snapshot_ts: datetime) -> pd.DataFrame:
    f = cfg.get("campos", {})
    lookup = status_lookup(cfg)
    bloqueo = cfg.get("bloqueo", {})
    blocked_labels = {str(x).lower() for x in bloqueo.get("labels", [])}
    rows = []
    for it in issues:
        fl = it.get("fields", {})
        status = _val(fl.get("status"))
        cat_jira = str(((fl.get("status") or {}).get("statusCategory") or {}).get("key", ""))
        categoria = lookup.get(status.lower())
        if not categoria:  # estado no mapeado -> por statusCategory
            categoria = {"new": "To Do", "indeterminate": "In Progress",
                         "done": "Done"}.get(cat_jira.lower(), "In Progress")
        comps = [c.get("name", "") for c in fl.get("components") or []]
        labels = [str(x) for x in fl.get("labels") or []]
        sprints = parse_sprints(fl.get(f.get("sprint"))) if f.get("sprint") else []
        flagged = _val(fl.get(f.get("flagged"))) if f.get("flagged") else ""
        comp_field = _val(fl.get(cfg.get("componentes", {}).get("campo"))) \
            if cfg.get("componentes", {}).get("fuente") == "campo" else ""

        bloqueado = (
            (bloqueo.get("por_estado", True) and categoria == "Blocked")
            or (bloqueo.get("por_flag", True) and bool(flagged))
            or bool(blocked_labels & {l.lower() for l in labels})
        )
        rows.append({
            "key": it.get("key"),
            "summary": _val(fl.get("summary")),
            "issue_type": _val(fl.get("issuetype")),
            "status": status,
            "categoria": categoria,
            "status_category_jira": cat_jira,
            "assignee": _val(fl.get("assignee")) or "Sin asignar",
            "reporter": _val(fl.get("reporter")),
            "priority": _val(fl.get("priority")),
            "componentes": "; ".join(comps),
            "componente": componente_de(comps, labels, comp_field, cfg),
            "labels": "; ".join(labels),
            "sprints": "; ".join(s["name"] for s in sprints),
            "sprint_actual": pick_current_sprint(sprints),
            "num_sprints": len(sprints),
            "bloqueado": bloqueado,
            "flagged": flagged,
            "bloqueado_desde": "",
            "dias_bloqueado": None,
            "ultimo_comentario": "",        # se llena en extract() sólo para bloqueados
            "fecha_ultimo_comentario": "",
            "razon_bloqueo": _val(fl.get(f.get("razon_bloqueo"))) if f.get("razon_bloqueo") else "",
            "equipo_responsable": _val(fl.get(f.get("equipo_responsable"))) if f.get("equipo_responsable") else "",
            "eta": _val(fl.get(f.get("eta"))) if f.get("eta") else "",
            "proxima_accion": _val(fl.get(f.get("proxima_accion"))) if f.get("proxima_accion") else "",
            "created": (fl.get("created") or "")[:19],
            "updated": (fl.get("updated") or "")[:19],
            "resolutiondate": (fl.get("resolutiondate") or "")[:19],
            "parent": (fl.get("parent") or {}).get("key", ""),
        })
    df = pd.DataFrame(rows, columns=[c for c in COLUMNAS if c not in ("sprint", "snapshot_tipo", "snapshot_ts")])
    return df


def _blocked_since(histories: list[dict], cfg: dict) -> str:
    """Fecha de la última vez que el ticket entró en bloqueo según el changelog."""
    blocked_status = {s.lower() for s in (cfg.get("mapeo_estados", {}).get("Blocked") or [])}
    blocked_labels = {str(x).lower() for x in cfg.get("bloqueo", {}).get("labels", [])}
    last = ""
    for h in sorted(histories, key=lambda h: h.get("created", "")):
        for item in h.get("items", []):
            field = str(item.get("field", "")).lower()
            to_s = str(item.get("toString") or "").lower()
            from_s = str(item.get("fromString") or "").lower()
            if field == "status" and to_s in blocked_status:
                last = h["created"]
            elif field == "flagged" and to_s:
                last = h["created"]
            elif field == "labels":
                nuevos = set(to_s.split()) - set(from_s.split())
                if nuevos & blocked_labels:
                    last = h["created"]
    return last[:19]


# ----------------------------------------------------------------- extracción
def client_from_env(cfg: dict) -> JiraClient:
    env = load_env()
    j = cfg.get("jira", {})
    return JiraClient(env["JIRA_URL"], env["JIRA_EMAIL"], env["JIRA_TOKEN"],
                      tipo=j.get("tipo", "cloud"), verify_ssl=j.get("verificar_ssl", True),
                      timeout=int(j.get("timeout_seg", 60)))


ORDEN_ESTADO_SPRINT = {"active": 0, "future": 1, "closed": 2}


def sprints_en_filtro(cfg: dict, client: JiraClient | None = None) -> list[dict]:
    """Sprints que aparecen en el campo Sprint de los tickets del filtro/JQL.

    Devuelve [{id, name, state, originales}] sin repetir (name normalizado, originales = como
    viene en Jira): activos primero, luego futuros y cerrados,
    cada grupo del más reciente al más viejo (id de Jira).
    Lanza ValueError si el JQL necesita {sprint} (no se puede consultar sin el nombre).
    """
    campo = cfg.get("campos", {}).get("sprint")
    if not campo:
        raise ValueError("Configura el ID del campo Sprint en ⚙️ Configuración → Campos.")
    jql = build_jql(cfg)
    client = client or client_from_env(cfg)
    issues = client.search(jql, [campo], int(cfg.get("jira", {}).get("page_size", 100)))
    def _id(s):
        try:
            return int(s["id"] or 0)
        except (TypeError, ValueError):
            return 0

    # se agrupa por nombre normalizado ("QA PI34.1" y "PI34.1 Automation" -> "PI34.1")
    vistos: dict[str, dict] = {}
    for it in issues:
        for s in parse_sprints((it.get("fields") or {}).get(campo)):
            if not s["name"]:
                continue
            nombre = normaliza_sprint(s["name"], cfg)
            v = vistos.setdefault(nombre, {"id": s["id"], "name": nombre, "state": s["state"], "originales": []})
            if s["name"] not in v["originales"]:
                v["originales"].append(s["name"])
            if ORDEN_ESTADO_SPRINT.get(s["state"], 3) < ORDEN_ESTADO_SPRINT.get(v["state"], 3):
                v["state"] = s["state"]  # si alguna variante está activa, el sprint está activo
            if _id(s) > _id(v):
                v["id"] = s["id"]
    return sorted(vistos.values(), key=lambda s: (ORDEN_ESTADO_SPRINT.get(s["state"], 3), -_id(s)))


def requested_fields(cfg: dict) -> list[str]:
    f = cfg.get("campos", {})
    extra = [f.get(k) for k in ("sprint", "flagged", "razon_bloqueo",
                                 "equipo_responsable", "eta", "proxima_accion")]
    if cfg.get("componentes", {}).get("fuente") == "campo":
        extra.append(cfg["componentes"].get("campo"))
    return BASE_FIELDS + [x for x in extra if x]


def extract(cfg: dict, tipo: str, sprint: str | None = None, client: JiraClient | None = None,
            log=print) -> tuple[pd.DataFrame, Path]:
    """Corre la extracción completa y guarda el snapshot. Devuelve (df, ruta)."""
    if tipo not in TIPOS:
        raise ValueError(f"tipo debe ser uno de {TIPOS}")
    client = client or client_from_env(cfg)
    jql = build_jql(cfg, sprint)
    log(f"JQL: {jql}")
    issues = client.search(jql, requested_fields(cfg), int(cfg["jira"].get("page_size", 100)),
                           progress=lambda n: log(f"  {n} tickets descargados..."))
    ts = datetime.now()
    df = normalize(issues, cfg, ts)
    log(f"{len(df)} tickets normalizados.")

    # fecha de bloqueo desde el changelog (sólo para los bloqueados)
    for idx in df.index[df["bloqueado"]]:
        key = df.at[idx, "key"]
        try:
            since = _blocked_since(client.changelog(key), cfg)
        except Exception as e:  # no detenemos todo por un changelog
            log(f"  aviso: no se pudo leer changelog de {key}: {e}")
            since = ""
        df.at[idx, "bloqueado_desde"] = since or df.at[idx, "updated"]
        try:
            com = client.last_comment(key)
        except Exception as e:
            log(f"  aviso: no se pudo leer comentarios de {key}: {e}")
            com = None
        if com:
            texto = com["body"] if isinstance(com["body"], str) else _adf_text(com["body"])
            texto = " ".join(texto.split())  # una sola línea para la tabla / CSV
            if len(texto) > 500:
                texto = texto[:497] + "..."
            df.at[idx, "ultimo_comentario"] = f"{com['author']}: {texto}" if com["author"] else texto
            df.at[idx, "fecha_ultimo_comentario"] = str(com["created"])[:19].replace("T", " ")
    df = add_days_blocked(df, ts)

    if not sprint:
        nombres = [normaliza_sprint(s, cfg) for s in df["sprint_actual"] if s]
        sprint = Counter(nombres).most_common(1)[0][0] if nombres else f"Sprint_{ts:%Y%m%d}"
        log(f"Sprint detectado: {sprint}")
    sprint = normaliza_sprint(sprint, cfg)  # "QA - PI34.1 Automation" -> "PI34.1"
    path = save_snapshot(df, cfg, sprint, tipo, ts)
    log(f"Snapshot guardado en {path}")
    return df, path


def add_days_blocked(df: pd.DataFrame, ts: datetime) -> pd.DataFrame:
    since = pd.to_datetime(df["bloqueado_desde"].replace("", None), errors="coerce")
    dias = (pd.Timestamp(ts) - since).dt.days
    df["dias_bloqueado"] = dias.where(df["bloqueado"]).astype("Int64")
    return df


# ------------------------------------------------------------ almacenamiento
def snapshots_dir(cfg: dict) -> Path:
    d = data_dir(cfg) / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


def save_snapshot(df: pd.DataFrame, cfg: dict, sprint: str, tipo: str, ts: datetime) -> Path:
    df = df.copy()
    df.insert(0, "snapshot_ts", ts.strftime("%Y-%m-%d %H:%M:%S"))
    df.insert(0, "snapshot_tipo", tipo)
    df.insert(0, "sprint", sprint)
    folder = snapshots_dir(cfg) / slug(sprint)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{tipo}_{ts:%Y%m%d-%H%M%S}.csv"
    df.to_csv(path, index=False, encoding="utf-8-sig")
    return path


def list_snapshots(cfg: dict) -> pd.DataFrame:
    rows = []
    for p in sorted(snapshots_dir(cfg).glob("*/*.csv")):
        try:
            head = pd.read_csv(p, nrows=1, encoding="utf-8-sig")
            sprint = head["sprint"].iloc[0] if len(head) else p.parent.name
            ts = head["snapshot_ts"].iloc[0] if len(head) else ""
        except Exception:
            sprint, ts = p.parent.name, ""
        tipo = p.stem.split("_")[0]
        n = sum(1 for _ in open(p, encoding="utf-8-sig")) - 1
        # normalizado: snapshots viejos con el nombre largo se juntan con los nuevos del mismo sprint
        rows.append({"sprint": normaliza_sprint(sprint, cfg), "tipo": tipo, "fecha": ts, "tickets": n, "archivo": str(p)})
    df = pd.DataFrame(rows, columns=["sprint", "tipo", "fecha", "tickets", "archivo"])
    return df.sort_values(["fecha"], ascending=False) if len(df) else df


def load_snapshot(path: str | Path) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig", keep_default_na=False,
                     dtype={"key": str, "eta": str})
    # snapshots viejos traen story_points: ya no se usan
    df = df.drop(columns=["story_points"], errors="ignore")
    df["num_sprints"] = pd.to_numeric(df["num_sprints"], errors="coerce").fillna(0).astype(int)
    df["dias_bloqueado"] = pd.to_numeric(df["dias_bloqueado"], errors="coerce").astype("Int64")
    df["bloqueado"] = df["bloqueado"].astype(str).str.lower().isin(["true", "1", "yes"])
    return df


# ------------------------------------------------------- notas de blockers
NOTAS_COLS = ["key", "razon_bloqueo", "equipo_responsable", "eta", "proxima_accion", "actualizado"]


def notes_path(cfg: dict) -> Path:
    return data_dir(cfg) / "notas_blockers.csv"


def load_notes(cfg: dict) -> pd.DataFrame:
    p = notes_path(cfg)
    if p.exists():
        return pd.read_csv(p, encoding="utf-8-sig", dtype=str, keep_default_na=False)
    return pd.DataFrame(columns=NOTAS_COLS)


def save_notes(cfg: dict, edited: pd.DataFrame) -> None:
    notes = load_notes(cfg).set_index("key")
    edited = edited[[c for c in NOTAS_COLS if c in edited.columns and c != "actualizado"]].copy()
    edited["actualizado"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    edited = edited.set_index("key")
    notes = edited.combine_first(notes) if len(notes) else edited
    notes.reset_index().reindex(columns=NOTAS_COLS).to_csv(notes_path(cfg), index=False, encoding="utf-8-sig")
