"""Jira extraction -> flat table -> snapshot CSV (start / close / mid-sprint)."""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

import pandas as pd

from .config import build_jql, data_dir, load_env, normaliza_sprint, status_lookup
from .jira_client import BASE_FIELDS, JiraClient

# Internal snapshot types (kept in Spanish: they are part of existing file names and scheduled tasks).
TIPOS = ["inicio", "cierre", "intermedio"]
# How each type is shown to people, and English aliases accepted on the command line.
TIPO_LABEL = {"inicio": "start", "cierre": "close", "intermedio": "mid-sprint"}
TIPO_ALIAS = {"start": "inicio", "close": "cierre", "mid": "intermedio", "mid-sprint": "intermedio"}

# Status category whose tickets get the "Verifying" page (time in verification + last comment).
CAT_VERIFYING = "Verifying"
# Categories of the transitions chart (page 2): any -> Ready for Acceptance, Ready for Acceptance -> Done
CAT_RFA, CAT_DONE = "Ready for Acceptance", "Done"

COLUMNAS = [
    "sprint", "snapshot_tipo", "snapshot_ts", "key", "summary", "issue_type",
    "status", "categoria", "status_category_jira", "assignee", "reporter", "priority",
    "componentes", "componente", "labels", "sprints", "sprint_actual",
    "num_sprints", "bloqueado", "flagged", "bloqueado_desde", "dias_bloqueado",
    "verificando_desde", "dias_verificando", "ultimo_comentario", "fecha_ultimo_comentario", "razon_bloqueo", "equipo_responsable", "eta", "proxima_accion",
    "created", "updated", "resolutiondate", "parent",
    # when the ticket entered / left the sprint (Jira history): entro_sprint in every snapshot read
    # with the history; salio_sprint only in rebuilt start snapshots (tickets taken out of the sprint)
    "entro_sprint", "salio_sprint",
    # when the current sprint started in Jira (for the 24 h rule of the report)
    "sprint_inicio",
    # last move into Ready for Acceptance (from another category) and last move Ready for Acceptance -> Done
    "entro_rfa", "rfa_a_done",
    # status category over time: "YYYY-MM-DD HH:MM:SS|Category; ..." (first one without date = since always)
    "historial_estados",
    # blocked or not over time (status category Blocked, Flagged, blocking labels): "|No; YYYY-MM-DD HH:MM:SS|Yes; ..."
    "historial_bloqueo",
    # comments written during the sprint (+ the last one before it) of the tickets blocked or in verifying at some
    # point: JSON [{"t": "YYYY-MM-DD HH:MM:SS" local, "a": author, "x": text}], oldest first
    "comentarios_sprint",
    # Jira sprints the snapshot covers ("Team A Sprint 12; Team A QA Sprint 12"), same value in every row
    "sprints_incluidos",
]


# ---------------------------------------------------------------- utilities
def slug(text: str) -> str:
    s = re.sub(r"[^\w\-. ]", "", str(text)).strip().replace(" ", "_")
    return s or "no_name"


def _val(v):
    """Turns any Jira field value into readable text."""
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
    """Normalizes the Sprint field (Cloud = dicts, Server = greenhopper strings)."""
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
    # partial match (e.g. "Test Automation" -> Automation)
    for cand in candidatos:
        for v in valores:
            if cand and v.lower() in cand.lower():
                return v
    return c.get("sin_componente", "Other")


# ------------------------------------------------------------- normalization
def categoria_de(status: str, cat_jira: str, lookup: dict) -> str:
    """Report category of a status; unmapped statuses fall back to Jira's statusCategory."""
    categoria = lookup.get(str(status).lower())
    if categoria:
        return categoria
    return {"new": "To Do", "indeterminate": "In Progress", "done": "Done"}.get(str(cat_jira).lower(), "In Progress")


def es_bloqueado(categoria: str, flagged: str, labels: list[str], bloqueo: dict, blocked_labels: set) -> bool:
    return bool(
        (bloqueo.get("por_estado", True) and categoria == "Blocked")
        or (bloqueo.get("por_flag", True) and bool(flagged))
        or (blocked_labels & {str(l).lower() for l in labels})
    )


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
        categoria = categoria_de(status, cat_jira, lookup)
        comps = [c.get("name", "") for c in fl.get("components") or []]
        labels = [str(x) for x in fl.get("labels") or []]
        sprints = parse_sprints(fl.get(f.get("sprint"))) if f.get("sprint") else []
        flagged = _val(fl.get(f.get("flagged"))) if f.get("flagged") else ""
        comp_field = _val(fl.get(cfg.get("componentes", {}).get("campo"))) \
            if cfg.get("componentes", {}).get("fuente") == "campo" else ""

        bloqueado = es_bloqueado(categoria, flagged, labels, bloqueo, blocked_labels)
        rows.append({
            "key": it.get("key"),
            "summary": _val(fl.get("summary")),
            "issue_type": _val(fl.get("issuetype")),
            "status": status,
            "categoria": categoria,
            "status_category_jira": cat_jira,
            "assignee": _val(fl.get("assignee")) or "Unassigned",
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
            "verificando_desde": "",
            "dias_verificando": None,
            "ultimo_comentario": "",        # filled in extract() for blocked / verifying tickets only
            "fecha_ultimo_comentario": "",
            "razon_bloqueo": _val(fl.get(f.get("razon_bloqueo"))) if f.get("razon_bloqueo") else "",
            "equipo_responsable": _val(fl.get(f.get("equipo_responsable"))) if f.get("equipo_responsable") else "",
            "eta": _val(fl.get(f.get("eta"))) if f.get("eta") else "",
            "proxima_accion": _val(fl.get(f.get("proxima_accion"))) if f.get("proxima_accion") else "",
            "created": (fl.get("created") or "")[:19],
            "updated": (fl.get("updated") or "")[:19],
            "resolutiondate": (fl.get("resolutiondate") or "")[:19],
            "parent": (fl.get("parent") or {}).get("key", ""),
            "entro_sprint": "", "salio_sprint": "", "sprint_inicio": "", "entro_rfa": "", "rfa_a_done": "", "historial_estados": "",
            "historial_bloqueo": "", "comentarios_sprint": "",
        })
    df = pd.DataFrame(rows, columns=[c for c in COLUMNAS if c not in ("sprint", "snapshot_tipo", "snapshot_ts")])
    return df


def _blocked_since(histories: list[dict], cfg: dict) -> str:
    """Date of the last time the ticket became blocked, according to the changelog."""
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


def transiciones(histories: list[dict], cfg: dict, estados: dict | None = None, hasta=None) -> tuple[str, str]:
    """(last time the ticket moved into Ready for Acceptance from another category,
        last time it moved from Ready for Acceptance to Done), local "YYYY-MM-DD HH:MM:SS" or "".
    `estados` = {status name in lowercase: Jira statusCategory key} for statuses not in the mapping;
    `hasta` = UTC Timestamp: changes after it are ignored (rebuilt snapshots)."""
    lookup, estados = status_lookup(cfg), estados or {}
    cat = lambda n: categoria_de(n, estados.get(str(n).lower(), ""), lookup) if n else ""
    rfa = done = None
    for h in histories or []:
        t = pd.to_datetime(h.get("created"), utc=True, errors="coerce")
        if pd.isna(t) or (hasta is not None and t > hasta):
            continue
        for item in h.get("items", []) or []:
            if str(item.get("field", "")).lower() != "status":
                continue
            de, a = cat(item.get("fromString")), cat(item.get("toString"))
            if a == CAT_RFA and de != CAT_RFA and (rfa is None or t > rfa):
                rfa = t
            if de == CAT_RFA and a == CAT_DONE and (done is None or t > done):
                done = t
    txt = lambda t: t.to_pydatetime().astimezone().strftime("%Y-%m-%d %H:%M:%S") if t is not None else ""
    return txt(rfa), txt(done)


def linea_estados(histories: list[dict], cfg: dict, actual: str = "", estados: dict | None = None,
                  hasta=None) -> str:
    """Status category of the ticket over time, from the changelog: "|To Do; 2026-11-02 10:00:00|In Progress; ..."
    (local time; the first entry has no date: the category before the first change, or the current one).
    `hasta` = UTC Timestamp: changes after it are ignored (rebuilt snapshots)."""
    lookup, estados = status_lookup(cfg), estados or {}
    cat = lambda n: categoria_de(n, estados.get(str(n).lower(), ""), lookup) if n else ""
    cambios = []
    for h in histories or []:
        t = pd.to_datetime(h.get("created"), utc=True, errors="coerce")
        if pd.isna(t):
            continue
        for item in h.get("items", []) or []:
            if str(item.get("field", "")).lower() == "status":
                cambios.append((t, item))
    cambios.sort(key=lambda x: x[0])
    # before the first change ever (even one after `hasta`), the ticket was in its "from" status
    linea = [("", cat(cambios[0][1].get("fromString")) if cambios else cat(actual))]
    for t, item in (c for c in cambios if hasta is None or c[0] <= hasta):
        c = cat(item.get("toString"))
        if c and c != linea[-1][1]:
            linea.append((t.to_pydatetime().astimezone().strftime("%Y-%m-%d %H:%M:%S"), c))
    return "; ".join(f"{t}|{c}" for t, c in linea if c)


def linea_bloqueo(histories: list[dict], cfg: dict, status: str = "", flagged: str = "", labels: str = "",
                  estados: dict | None = None, hasta=None) -> str:
    """Blocked or not over time, from the changelog of the status, Flagged and labels (same rule as the
    snapshot's `bloqueado` column): "|No; 2026-11-04 10:00:00|Yes; 2026-11-06 16:20:00|No" (local time; the
    first entry has no date: the state before the first change). `status`, `flagged`, `labels` = current
    values ("a; b" labels), used for fields that never changed. `hasta` = UTC Timestamp: later changes ignored."""
    f, bloqueo = cfg.get("campos", {}), cfg.get("bloqueo", {})
    blocked_labels = {str(x).lower() for x in bloqueo.get("labels", [])}
    lookup, estados = status_lookup(cfg), estados or {}
    flag_campos = {"flagged"} | ({str(f["flagged"]).lower()} if f.get("flagged") else set())
    cambios = []
    for h in histories or []:
        t = pd.to_datetime(h.get("created"), utc=True, errors="coerce")
        if pd.isna(t):
            continue
        for item in h.get("items", []) or []:
            nombres = {str(item.get("field", "")).lower(), str(item.get("fieldId", "")).lower()}
            tipo = "status" if "status" in nombres else "flag" if nombres & flag_campos else                 "labels" if "labels" in nombres else None
            if tipo:
                cambios.append((t, tipo, item))
    cambios.sort(key=lambda x: x[0])
    # before its first change each field had its "from" value; a field that never changed has the current one
    valor = {"status": str(status or ""), "flag": str(flagged or ""),
             "labels": " ".join(x.strip() for x in str(labels or "").split(";") if x.strip())}
    for tipo in valor:
        primero = next((it for _, k, it in cambios if k == tipo), None)
        if primero is not None:
            valor[tipo] = str(primero.get("fromString") or "")

    def bloqueado() -> bool:
        st = valor["status"]
        cat = categoria_de(st, estados.get(st.lower(), ""), lookup) if st else ""
        return es_bloqueado(cat, valor["flag"], valor["labels"].split(), bloqueo, blocked_labels)

    linea = [("", bloqueado())]
    for t, tipo, item in cambios:
        if hasta is not None and t > hasta:
            break
        valor[tipo] = str(item.get("toString") or "")
        b = bloqueado()
        if b != linea[-1][1]:
            linea.append((t.to_pydatetime().astimezone().strftime("%Y-%m-%d %H:%M:%S"), b))
    return "; ".join(f"{t}|{'Yes' if b else 'No'}" for t, b in linea)


def tramo_en(linea: str, momento: pd.Timestamp) -> tuple[str, pd.Timestamp | None]:
    """(value of a `linea_estados` / `linea_bloqueo` timeline at a (local, naive) moment, since when it has
    that value); since = None when it had it before the first recorded change. ("", None) if unknown."""
    actual, desde = "", None
    for parte in str(linea or "").split(";"):
        if "|" not in parte:
            continue
        t, c = parte.strip().split("|", 1)
        if t and pd.Timestamp(t) > momento:
            break
        if c != actual:
            actual, desde = c, (pd.Timestamp(t) if t else None)
    return actual, desde


def paso_por(linea: str, valor: str, desde: pd.Timestamp | None) -> bool:
    """The timeline had `valor` at some moment from `desde` (local, naive) on; any moment if desde is None."""
    actual = ""
    for parte in str(linea or "").split(";"):
        if "|" not in parte:
            continue
        t, c = parte.strip().split("|", 1)
        if desde is not None and t and pd.Timestamp(t) > desde and actual == valor:
            return True  # it had it at `desde`
        actual = c
        if c == valor and (desde is None or (t and pd.Timestamp(t) >= desde)):
            return True
    return actual == valor


def texto_comentario(body) -> str:
    """Comment body (text or Atlassian Document Format) on a single line, at most 500 characters."""
    texto = " ".join((body if isinstance(body, str) else _adf_text(body)).split())
    return texto[:497] + "..." if len(texto) > 500 else texto


def _comentario_local(c: dict) -> pd.Timestamp | None:
    t = pd.to_datetime(c.get("created"), utc=True, errors="coerce")
    return None if pd.isna(t) else pd.Timestamp(t.to_pydatetime().astimezone().replace(tzinfo=None))


def ultimo_comentario(comentarios: list[dict], hasta: pd.Timestamp | None = None) -> tuple[str, str]:
    """("Author: text", local "YYYY-MM-DD HH:MM:SS") of the latest comment up to `hasta` (local); ("", "")."""
    validos = [(t, c) for c in comentarios or [] if (t := _comentario_local(c)) is not None
               and (hasta is None or t <= hasta)]
    if not validos:
        return "", ""
    t, c = max(validos, key=lambda x: x[0])
    autor, texto = (c.get("author") or {}).get("displayName", ""), texto_comentario(c.get("body", ""))
    return (f"{autor}: {texto}" if autor else texto), t.strftime("%Y-%m-%d %H:%M:%S")


def comentarios_sprint(comentarios: list[dict], desde: pd.Timestamp | None,
                       hasta: pd.Timestamp | None = None) -> str:
    """JSON of the comments written from `desde` up to `hasta` (local, naive) plus the last one before
    `desde`, oldest first: [{"t", "a", "x"}]. Without `desde`, the last 30. "" if there are none."""
    lista = sorted(((t, c) for c in comentarios or [] if (t := _comentario_local(c)) is not None
                    and (hasta is None or t <= hasta)), key=lambda x: x[0])
    if desde is None:
        lista = lista[-30:]
    else:
        antes = [x for x in lista if x[0] < desde]
        lista = antes[-1:] + [x for x in lista if x[0] >= desde]
    out = [{"t": t.strftime("%Y-%m-%d %H:%M:%S"), "a": (c.get("author") or {}).get("displayName", ""),
            "x": texto_comentario(c.get("body", ""))} for t, c in lista]
    return json.dumps(out, ensure_ascii=False) if out else ""


def lee_comentarios(txt: str) -> list[tuple[pd.Timestamp, str, str]]:
    """comentarios_sprint column -> [(local time, author, text)], oldest first; [] if empty or unreadable."""
    try:
        return [(pd.Timestamp(c["t"]), c.get("a", ""), c.get("x", "")) for c in json.loads(txt or "[]")]
    except (ValueError, TypeError, KeyError):
        return []


def categoria_en(linea: str, momento: pd.Timestamp) -> str:
    """Category of a `linea_estados` timeline at a (local, naive) moment; "" if unknown."""
    actual = ""
    for parte in str(linea or "").split(";"):
        if "|" not in parte:
            continue
        t, c = parte.strip().split("|", 1)
        if t and pd.Timestamp(t) > momento:
            break
        actual = c
    return actual


def _category_since(histories: list[dict], cfg: dict, categoria: str) -> str:
    """Date the ticket last moved into a status of `categoria` (from another category)."""
    lookup = status_lookup(cfg)
    last = ""
    for h in sorted(histories, key=lambda h: h.get("created", "")):
        for item in h.get("items", []):
            if str(item.get("field", "")).lower() != "status":
                continue
            to_c = lookup.get(str(item.get("toString") or "").lower())
            from_c = lookup.get(str(item.get("fromString") or "").lower())
            if to_c == categoria and from_c != categoria:
                last = h["created"]
    return last[:19]


# ----------------------------------------------------------------- extraction
def client_from_env(cfg: dict) -> JiraClient:
    env = load_env()
    j = cfg.get("jira", {})
    return JiraClient(env["JIRA_URL"], env["JIRA_EMAIL"], env["JIRA_TOKEN"],
                      tipo=j.get("tipo", "cloud"), verify_ssl=j.get("verificar_ssl", True),
                      timeout=int(j.get("timeout_seg", 60)))


ORDEN_ESTADO_SPRINT = {"active": 0, "future": 1, "closed": 2}


def sprints_en_filtro(cfg: dict, client: JiraClient | None = None) -> list[dict]:
    """Sprints that appear in the Sprint field of the filter/JQL tickets.

    Returns [{id, name, state, originales}] without duplicates (name normalized, originales = as
    it comes from Jira): active first, then future and closed, each group newest to oldest (Jira id).
    Raises ValueError if the JQL needs {sprint} (it cannot be queried without the name).
    """
    campo = cfg.get("campos", {}).get("sprint")
    if not campo:
        raise ValueError("Set the Sprint field ID in Settings → Fields.")
    jql = build_jql(cfg)
    client = client or client_from_env(cfg)
    issues = client.search(jql, [campo], int(cfg.get("jira", {}).get("page_size", 100)))
    def _id(s):
        try:
            return int(s["id"] or 0)
        except (TypeError, ValueError):
            return 0

    # grouped by normalized name ("QA PI34.1" and "PI34.1 Automation" -> "PI34.1")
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
                v["state"] = s["state"]  # if any variant is active, the sprint is active
            if _id(s) > _id(v):
                v["id"] = s["id"]
    return sorted(vistos.values(), key=lambda s: (ORDEN_ESTADO_SPRINT.get(s["state"], 3), -_id(s)))


def sprints_abiertos_filtro(cfg: dict, client: JiraClient | None = None) -> tuple[list[dict], int]:
    """Open Jira sprints (active / future) in the Sprint field of the filter's tickets, one per Jira
    sprint (NOT grouped by normalized name): [{id, name, normalizado, state, tickets}], active first,
    newest first (Jira id). Also returns how many tickets have no open sprint (a sprint selection
    leaves them out). Raises ValueError if the JQL needs {sprint}."""
    campo = cfg.get("campos", {}).get("sprint")
    if not campo:
        raise ValueError("Set the Sprint field ID in Settings → Fields.")
    client = client or client_from_env(cfg)
    issues = client.search(build_jql(cfg), [campo], int(cfg.get("jira", {}).get("page_size", 100)))
    vistos: dict[str, dict] = {}
    sin_sprint = 0
    for it in issues:
        abiertos = [s for s in parse_sprints((it.get("fields") or {}).get(campo))
                    if s["id"] and s["state"] in ("active", "future")]
        sin_sprint += not abiertos
        for s in abiertos:
            v = vistos.setdefault(str(s["id"]), {"id": str(s["id"]), "name": s["name"], "state": s["state"],
                                                 "normalizado": normaliza_sprint(s["name"], cfg), "tickets": 0})
            v["tickets"] += 1
    def _id(s):
        return int(s["id"]) if str(s["id"]).isdigit() else 0
    return sorted(vistos.values(), key=lambda s: (ORDEN_ESTADO_SPRINT.get(s["state"], 3), -_id(s))), sin_sprint


# How the sprints of a snapshot are chosen when nobody picks them (scheduled runs, default of the app):
#   "todos"   = every ticket the filter returns (as always)
#   "reciente" = only the newest active Jira sprint (and the active ones with its same normalized name):
#                for teams that leave old sprints open
MODOS_SPRINTS_AUTO = {"todos": "Every ticket of the filter", "reciente": "Only the newest active sprint"}


def seleccion_auto(sprints: list[dict], modo: str) -> list[dict]:
    """Default sprints of a snapshot among `sprints` (from sprints_abiertos_filtro)."""
    if modo != "reciente":
        return list(sprints)
    activos = [s for s in sprints if s["state"] == "active"] or list(sprints)
    if not activos:
        return []
    nuevo = activos[0]  # already sorted newest first
    return [s for s in activos if s["normalizado"] == nuevo["normalizado"]]


def jql_con_sprints(jql: str, ids: list[str]) -> str:
    """`jql` limited to the Jira sprints `ids` (AND sprint in (...)), keeping ORDER BY at the end."""
    m = re.search(r"\s+order\s+by\s+.*$", jql, re.IGNORECASE | re.DOTALL)
    cuerpo, orden = (jql[:m.start()], jql[m.start():]) if m else (jql, "")
    return f"({cuerpo.strip()}) AND sprint in ({', '.join(str(i) for i in ids)}){orden}"


def requested_fields(cfg: dict) -> list[str]:
    f = cfg.get("campos", {})
    extra = [f.get(k) for k in ("sprint", "flagged", "razon_bloqueo",
                                 "equipo_responsable", "eta", "proxima_accion")]
    if cfg.get("componentes", {}).get("fuente") == "campo":
        extra.append(cfg["componentes"].get("campo"))
    return BASE_FIELDS + [x for x in extra if x]


def extract(cfg: dict, tipo: str, sprint: str | None = None, client: JiraClient | None = None,
            log=print, sprints_jira: list[dict] | None = None) -> tuple[pd.DataFrame, Path]:
    """Runs the full extraction and saves the snapshot. Returns (df, path).

    sprints_jira: Jira sprints to include ({id, name}, from sprints_abiertos_filtro); only the filter's
    tickets in them are taken. None = jira.sprints_auto of the team ("todos": the whole filter)."""
    tipo = TIPO_ALIAS.get(tipo, tipo)
    if tipo not in TIPOS:
        raise ValueError(f"snapshot type must be one of {list(TIPO_ALIAS)} (or {TIPOS})")
    client = client or client_from_env(cfg)
    jql = build_jql(cfg, sprint)
    modo = (cfg.get("jira", {}) or {}).get("sprints_auto", "todos")
    if sprints_jira is None and modo != "todos" and "{sprint}" not in (cfg.get("jira", {}).get("jql") or ""):
        abiertos, _ = sprints_abiertos_filtro(cfg, client)
        sprints_jira = seleccion_auto(abiertos, modo)
        log(f"Sprints chosen automatically ({MODOS_SPRINTS_AUTO.get(modo, modo)}): "
            + (", ".join(s["name"] for s in sprints_jira) or "none"))
    if sprints_jira:
        jql = jql_con_sprints(jql, [s["id"] for s in sprints_jira])
        if not sprint:  # named after the chosen active sprint with the most tickets (then the newest)
            sprint = max(sprints_jira, key=lambda s: (s.get("state") == "active", s.get("tickets", 0),
                                                      int(s["id"]) if str(s["id"]).isdigit() else 0))["name"]
    log(f"JQL: {jql}")
    issues = client.search(jql, requested_fields(cfg), int(cfg["jira"].get("page_size", 100)),
                           progress=lambda n: log(f"  {n} tickets downloaded..."))
    ts = datetime.now()
    df = normalize(issues, cfg, ts)
    log(f"{len(df)} tickets normalized.")

    if not sprint:
        nombres = [normaliza_sprint(s, cfg) for s in df["sprint_actual"] if s]
        sprint = Counter(nombres).most_common(1)[0][0] if nombres else f"Sprint_{ts:%Y%m%d}"
        log(f"Detected sprint: {sprint}")
    sprint = normaliza_sprint(sprint, cfg)  # "QA - PI34.1 Automation" -> "PI34.1"
    # Jira sprints this snapshot covers: the chosen ones, or the current sprint of the filter's tickets
    # (computed before the close adds the tickets that left the sprint)
    incluidos = [s["name"] for s in sprints_jira] if sprints_jira else \
        sorted({x for x in df["sprint_actual"].fillna("").astype(str) if x and x != "nan"})

    # previous sprints from the changelog: a ticket moved by hand keeps the sprint Jira removed
    # from its field (carry-in). Optional because it costs one Jira call per ticket.
    historiales, ctx = {}, {}
    if (cfg.get("reconstruccion", {}) or {}).get("carry_in_con_historial", True):
        from .reconstruct import sprints_desde_historial  # here: reconstruct imports this module
        historiales, ctx = sprints_desde_historial(cfg, client, issues, df, sprint, ts, log,
                                                   ids_actuales={str(s["id"]) for s in sprints_jira or []})

    # close: tickets of the start snapshot taken out of the sprint are kept with the date they left,
    # so the report can count the ones moved right before closing as carry over (24 h rule)
    if tipo == "cierre" and ctx:
        df = pd.concat([df, _salidas(cfg, client, ctx, df, sprint, log)], ignore_index=True)

    # blocked-since / verifying-since dates from the changelog (tickets blocked / in verifying now) + comments:
    # the last one, and those written during the sprint (also of the tickets blocked / in verifying earlier in
    # the sprint, for the day-by-day view of pages 4 and 5)
    verificando = df["categoria"] == CAT_VERIFYING
    inicio = pd.to_datetime(next((x for x in df["sprint_inicio"] if x), None), errors="coerce")
    inicio = None if pd.isna(inicio) else inicio
    pasaron = df["historial_bloqueo"].fillna("").map(lambda l: paso_por(l, "Yes", inicio)) \
        | df["historial_estados"].fillna("").map(lambda l: paso_por(l, CAT_VERIFYING, inicio))
    for idx in df.index[df["bloqueado"] | verificando | pasaron]:
        key = df.at[idx, "key"]
        if df.at[idx, "bloqueado"] or verificando[idx]:
            try:
                hist = historiales[key] if key in historiales else client.changelog(key)
            except Exception as e:  # one changelog must not stop everything
                log(f"  warning: could not read the changelog of {key}: {e}")
                hist = []
            if df.at[idx, "bloqueado"]:
                df.at[idx, "bloqueado_desde"] = _blocked_since(hist, cfg) or df.at[idx, "updated"]
            if verificando[idx]:
                df.at[idx, "verificando_desde"] = _category_since(hist, cfg, CAT_VERIFYING) or df.at[idx, "updated"]
        try:
            comentarios = client.comments(key)
        except Exception as e:
            log(f"  warning: could not read the comments of {key}: {e}")
            continue
        df.at[idx, "ultimo_comentario"], df.at[idx, "fecha_ultimo_comentario"] = ultimo_comentario(comentarios)
        df.at[idx, "comentarios_sprint"] = comentarios_sprint(comentarios, inicio)
    df = add_days(df, ts)
    df["sprints_incluidos"] = "; ".join(incluidos)

    path = save_snapshot(df, cfg, sprint, tipo, ts)
    log(f"Snapshot saved to {path}")
    return df, path


def _salidas(cfg: dict, client, ctx: dict, df: pd.DataFrame, sprint: str, log) -> pd.DataFrame:
    """Rows of the start-snapshot tickets that left the sprint (see reconstruct.salidas_del_sprint)."""
    from .reconstruct import salidas_del_sprint
    lst = list_snapshots(cfg)
    ini, _ = opciones_sprint(lst[lst["sprint"] == sprint]) if len(lst) else (lst, lst)
    if ini.empty:
        return pd.DataFrame(columns=df.columns)
    claves = sorted(set(load_snapshot(ini["archivo"].iloc[0])["key"]) - set(df["key"]))
    if not claves:
        return pd.DataFrame(columns=df.columns)
    log(f"Checking {len(claves)} ticket(s) of the start snapshot that are no longer in the filter...")
    try:
        filas = salidas_del_sprint(cfg, client, ctx, claves, log)
    except Exception as e:  # never stop the close for this
        log(f"  warning: could not check them ({e}); they count as removed.")
        return pd.DataFrame(columns=df.columns)
    if filas.empty:
        return pd.DataFrame(columns=df.columns)
    return filas.assign(sprint_inicio=df["sprint_inicio"].iloc[0] if len(df) else "")[df.columns]


def add_days(df: pd.DataFrame, ts: datetime) -> pd.DataFrame:
    """Days blocked (blocked tickets) and days in verification (Verifying tickets) at moment ts."""
    for desde, dias, mask in (("bloqueado_desde", "dias_bloqueado", df["bloqueado"]),
                              ("verificando_desde", "dias_verificando", df["categoria"] == CAT_VERIFYING)):
        since = pd.to_datetime(df[desde].replace("", None), errors="coerce")
        df[dias] = (pd.Timestamp(ts) - since).dt.days.where(mask).astype("Int64")
    return df


# ------------------------------------------------------------ storage
def snapshots_dir(cfg: dict) -> Path:
    d = data_dir(cfg) / "snapshots"
    d.mkdir(parents=True, exist_ok=True)
    return d


# Snapshots rebuilt from the Jira history end in this suffix: <tipo>_<date>_changelog.csv
SUFIJO_CHANGELOG = "_changelog"
FUENTE_SNAPSHOT, FUENTE_CHANGELOG = "snapshot", "changelog"


def save_snapshot(df: pd.DataFrame, cfg: dict, sprint: str, tipo: str, ts: datetime,
                  fuente: str = FUENTE_SNAPSHOT) -> Path:
    df = df.copy()
    df.insert(0, "snapshot_ts", ts.strftime("%Y-%m-%d %H:%M:%S"))
    df.insert(0, "snapshot_tipo", tipo)
    df.insert(0, "sprint", sprint)
    folder = snapshots_dir(cfg) / slug(sprint)
    folder.mkdir(parents=True, exist_ok=True)
    sufijo = SUFIJO_CHANGELOG if fuente == FUENTE_CHANGELOG else ""
    if sufijo:  # a rebuild replaces the previous rebuild of the same sprint and type
        for viejo in folder.glob(f"{tipo}_*{sufijo}.csv"):
            viejo.unlink()
    path = folder / f"{tipo}_{ts:%Y%m%d-%H%M%S}{sufijo}.csv"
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
        # normalized: old snapshots with the long name are grouped with new ones of the same sprint
        fuente = FUENTE_CHANGELOG if p.stem.endswith(SUFIJO_CHANGELOG) else FUENTE_SNAPSHOT
        rows.append({"sprint": normaliza_sprint(sprint, cfg), "tipo": tipo, "fecha": ts, "tickets": n,
                     "fuente": fuente, "archivo": str(p)})
    df = pd.DataFrame(rows, columns=["sprint", "tipo", "fecha", "tickets", "fuente", "archivo"])
    return df.sort_values(["fecha"], ascending=False) if len(df) else df


def opciones_sprint(g: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Start and close/mid options of ONE sprint (rows of list_snapshots), best option first.

    Start: real snapshots before rebuilt ones, oldest first.
    Close: real close, then rebuilt close, then real mid-sprint (latest first in each group),
    only those taken after the first start option.
    """
    def rebuilt(df):  # computed on each subset: assigning a Series to an EMPTY frame adds phantom rows
        return df["fuente"].eq(FUENTE_CHANGELOG).astype(int) if "fuente" in df else 0

    ini = g[g["tipo"] == "inicio"]
    ini = ini.assign(_r=rebuilt(ini)).sort_values(["_r", "fecha"]).drop(columns="_r")
    fin = g[g["tipo"].isin(["cierre", "intermedio"])]
    if len(ini) and str(ini["fecha"].iloc[0]):  # a close must be taken after the start
        fin = fin[(fin["fecha"].astype(str) > str(ini["fecha"].iloc[0])) | (fin["fecha"].astype(str) == "")]
    fin = fin.assign(_k=(fin["tipo"] != "cierre").astype(int) * 2 + rebuilt(fin))  # 0 real close, 1 rebuilt, 2+ mid
    fin = fin.sort_values(["_k", "fecha"], ascending=[True, False]).drop(columns="_k")
    return ini, fin


def load_snapshot(path: str | Path) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig", keep_default_na=False,
                     dtype={"key": str, "eta": str})
    # old snapshots have story_points: no longer used
    df = df.drop(columns=["story_points"], errors="ignore")
    df["num_sprints"] = pd.to_numeric(df["num_sprints"], errors="coerce").fillna(0).astype(int)
    for c in ("verificando_desde", "dias_verificando", "entro_sprint", "salio_sprint", "sprint_inicio",
              "entro_rfa", "rfa_a_done", "historial_estados", "historial_bloqueo", "comentarios_sprint",
              "sprints_incluidos"):  # columns older snapshots lack
        if c not in df:
            df[c] = ""
    for c in ("dias_bloqueado", "dias_verificando"):
        df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")
    df["bloqueado"] = df["bloqueado"].astype(str).str.lower().isin(["true", "1", "yes"])
    return df


# ------------------------------------------------------- blocker notes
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
