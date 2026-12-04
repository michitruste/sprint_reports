"""Rebuilds the start and close snapshots of a sprint from the Jira history (changelog).

Steps:
  1) per ticket: replays the changes of the Sprint field (by sprint ID) and builds the periods
     in which the ticket was in each sprint, including sprints that are no longer in the field
     (a ticket moved by hand from one sprint to another loses the first one from the field);
  2) per sprint: startDate and completeDate from the Jira sprint API;
  3) the ticket enters the START snapshot if it was in the sprint when it started (plus the
     configurable margin) and the CLOSE snapshot if it was still in it when it was completed.
     Committed / added / removed / carry over then come out of metrics.compare as usual;
  4) status, assignee, Flagged and labels at each moment: the last change before that date in
     the changelog (or the value before the first later change, or the current value).

The result is saved as normal snapshots with the _changelog suffix, so the whole report works
on them. Real snapshots (taken on time) are preferred whenever they exist.

Limits: a ticket removed from the sprint that no longer has the sprint in its field is only found
through Jira's sprint report (internal endpoint) or if it is in the filter; summary, type and
component are the current ones.
"""
from __future__ import annotations

import re
from datetime import datetime

import pandas as pd

from .config import build_jql, jql_reemplaza_sprint, normaliza_sprint, parse_filter_id, status_lookup
from .jira_client import JiraClient
from .snapshots import (CAT_VERIFYING, FUENTE_CHANGELOG, _blocked_since, _category_since, add_days,
                        categoria_de,
                        client_from_env, es_bloqueado, normalize, parse_sprints, requested_fields,
                        comentarios_sprint, linea_bloqueo, linea_estados, paso_por, save_snapshot, transiciones,
                        ultimo_comentario)


# ------------------------------------------------------------------ helpers
def ts(valor) -> pd.Timestamp | None:
    """Jira date/time ("2026-11-10T09:00:00.000-0600", "...Z") -> UTC Timestamp, or None."""
    if valor is None or valor == "":
        return None
    try:
        t = pd.to_datetime(str(valor), utc=True)
    except (ValueError, TypeError):
        return None
    return None if pd.isna(t) else t


def _ids(valor) -> set[str]:
    """IDs of a Sprint change value ("123, 456" -> {"123", "456"})."""
    return set(re.findall(r"\d+", str(valor or "")))


def _local(t: pd.Timestamp) -> datetime:
    """UTC Timestamp -> naive local datetime (the format of real snapshots)."""
    return t.to_pydatetime().astimezone().replace(tzinfo=None)


def _texto_local(t: pd.Timestamp | None) -> str:
    return _local(t).strftime("%Y-%m-%dT%H:%M:%S") if t is not None else ""


def cambios(histories: list[dict], campos: set[str]) -> list[tuple[pd.Timestamp, dict]]:
    """[(date, item)] of the given fields (field name or fieldId, lowercase), oldest first."""
    out = []
    for h in histories or []:
        t = ts(h.get("created"))
        if t is None:
            continue
        for item in h.get("items", []) or []:
            nombres = {str(item.get("field", "")).lower(), str(item.get("fieldId", "")).lower()}
            if nombres & campos:
                out.append((t, item))
    out.sort(key=lambda x: x[0])
    return out


def valor_en(lista: list[tuple[pd.Timestamp, dict]], t: pd.Timestamp, actual, attr: str = "String"):
    """Value of a field at moment t: last change before t, else the value before the first
    change after t, else the current value. attr "String" -> toString/fromString, "" -> to/from."""
    antes = [item for when, item in lista if when <= t]
    if antes:
        return antes[-1].get(f"to{attr}")
    despues = [item for when, item in lista if when > t]
    if despues:
        return despues[0].get(f"from{attr}")
    return actual


# ------------------------------------------------- 1) sprint periods per ticket
def periodos_sprint(histories: list[dict], campo_sprint: str, actuales: set[str],
                    creado: pd.Timestamp | None, actualizado: pd.Timestamp | None) -> list[dict]:
    """Periods in which the ticket was in each sprint: [{id, desde, hasta, inferido}].

    desde None = since before anything is known; hasta None = still in the sprint.
    inferido = the date is not in the changelog (taken from created/updated).
    """
    lista = cambios(histories, {"sprint", str(campo_sprint).lower()})
    abiertos: dict[str, dict] = {}
    out: list[dict] = []

    def abrir(sid, desde, inferido):
        if sid not in abiertos:
            abiertos[sid] = {"id": sid, "desde": desde, "hasta": None, "inferido": inferido}

    # sprints the ticket already had before the first change (or now, if it never changed)
    for sid in (_ids(lista[0][1].get("from")) if lista else set(actuales)):
        abrir(sid, creado, True)
    for when, item in lista:
        de, a = _ids(item.get("from")), _ids(item.get("to"))
        for sid in de:  # gaps in the history: it was there without a recorded entry
            abrir(sid, creado, True)
        for sid in de - a:
            p = abiertos.pop(sid)
            p["hasta"] = when
            out.append(p)
        for sid in a - de:
            abrir(sid, when, False)
    # reconciliation with the current Sprint field (the field wins)
    for sid in set(actuales) - set(abiertos):
        abrir(sid, lista[-1][0] if lista else creado, True)
    for sid in [s for s in abiertos if s not in actuales]:
        p = abiertos.pop(sid)
        p.update(hasta=actualizado, inferido=True)
        out.append(p)
    out.extend(abiertos.values())
    return out


def en_sprint(periodos: list[dict], sprint_id: str, t: pd.Timestamp) -> bool:
    return any(p["id"] == sprint_id
               and (p["desde"] is None or p["desde"] <= t)
               and (p["hasta"] is None or p["hasta"] > t) for p in periodos)


def periodo_en(periodos: list[dict], ids: set[str], t: pd.Timestamp) -> dict | None:
    """The stay in any of the sprints `ids` that includes moment t (the latest one if several)."""
    dentro = [p for p in periodos if p["id"] in ids
              and (p["desde"] is None or p["desde"] <= t) and (p["hasta"] is None or p["hasta"] > t)]
    return max(dentro, key=lambda p: p["desde"] or pd.Timestamp.min.tz_localize("UTC")) if dentro else None


def _fecha_txt(t: pd.Timestamp | None) -> str:
    """UTC Timestamp -> local "YYYY-MM-DD HH:MM:SS" (empty if unknown)."""
    return _local(t).strftime("%Y-%m-%d %H:%M:%S") if t is not None else ""


def estuvo_activo(periodos: list[dict], sprint: dict) -> bool:
    """The ticket was in the sprint at some moment while the sprint was active."""
    ini, fin = sprint.get("start"), sprint.get("complete")
    if ini is None:
        return False
    return any(p["id"] == sprint["id"]
               and (fin is None or p["desde"] is None or p["desde"] < fin)
               and (p["hasta"] is None or p["hasta"] > ini) for p in periodos)


def sprints_previos_activos(periodos: list[dict], catalogo: dict, antes: pd.Timestamp,
                            excluir: set[str]) -> list[dict]:
    """Sprints (catalog entries) that started before `antes` and in which the ticket was while
    they were active, oldest first. Being planned into a sprint and moved out before it started
    does not count."""
    out = {}
    for p in periodos:
        s = catalogo.get(p["id"])
        if (s and s["id"] not in excluir and s["start"] is not None and s["start"] < antes
                and estuvo_activo(periodos, s)):
            out[s["id"]] = s
    return sorted(out.values(), key=lambda s: s["start"])


def completar_catalogo(catalogo: dict, ids: set[str], client: JiraClient, fallidos: set[str]) -> None:
    """Adds sprints from other boards (asked one by one to the sprint API, once)."""
    for sid in ids - set(catalogo) - fallidos:
        try:
            catalogo[sid] = _sprint_dict(client.sprint(sid))
        except Exception:
            fallidos.add(sid)


# ------------------------------------------------------- 2) sprint catalog
def _sprint_dict(s: dict) -> dict:
    return {"id": str(s.get("id")), "name": s.get("name", ""), "state": str(s.get("state", "")).lower(),
            "start": ts(s.get("activatedDate") or s.get("startDate"))
            if str(s.get("state", "")).lower() != "future" else None,
            "end": ts(s.get("endDate")), "complete": ts(s.get("completeDate")),
            "board": s.get("originBoardId") or s.get("boardId") or s.get("rapidViewId")}


def boards_del_filtro(cfg: dict, client: JiraClient) -> list[str]:
    """Boards of the sprints that appear in the Sprint field of the filter's tickets."""
    fijos = [str(b) for b in (cfg.get("reconstruccion", {}) or {}).get("boards", []) or [] if str(b).strip()]
    if fijos:
        return fijos
    campo = cfg.get("campos", {}).get("sprint")
    if not campo:
        raise ValueError("Set the Sprint field ID in Settings → Fields.")
    try:
        jql = build_jql(cfg)
    except ValueError as e:
        raise ValueError(f"{e} Set reconstruccion.boards in config.yaml (board IDs) to rebuild.") from e
    issues = client.search(jql, [campo], int(cfg.get("jira", {}).get("page_size", 100)))
    boards, sin_board = set(), set()
    for it in issues:
        raw = (it.get("fields") or {}).get(campo) or []
        for s in raw:
            if isinstance(s, dict):
                b = s.get("boardId") or s.get("originBoardId")
            else:
                b = dict(re.findall(r"(\w+)=([^,\]]*)", str(s))).get("rapidViewId")
            if b:
                boards.add(str(b))
        for s in parse_sprints(raw):
            if s["id"]:
                sin_board.add(str(s["id"]))
    if not boards:  # the field does not say the board: ask the sprint API (up to 20 sprints)
        for sid in sorted(sin_board)[:20]:
            try:
                b = client.sprint(sid).get("originBoardId")
            except Exception:
                continue
            if b:
                boards.add(str(b))
    if not boards:
        raise ValueError("No Jira board found for the filter's sprints. Set reconstruccion.boards in config.yaml.")
    return sorted(boards)


def catalogo_sprints(cfg: dict, client: JiraClient, log=print) -> dict[str, dict]:
    """Every sprint of the team's boards: {id: {id, name, state, start, end, complete, board}}."""
    cat: dict[str, dict] = {}
    for b in boards_del_filtro(cfg, client):
        try:
            for s in client.board_sprints(b):
                d = _sprint_dict(s)
                d["board"] = d["board"] or b
                cat[d["id"]] = d
        except Exception as e:
            log(f"  warning: could not read the sprints of board {b}: {e}")
    return cat


def sprints_reconstruibles(cfg: dict, client: JiraClient | None = None, catalogo: dict | None = None) -> list[dict]:
    """Started sprints grouped by normalized name: [{name, state, start, complete, originales}],
    most recent first. state = active if any of its Jira sprints is still active."""
    if catalogo is None:
        catalogo = catalogo_sprints(cfg, client or client_from_env(cfg), log=lambda *_: None)
    grupos: dict[str, dict] = {}
    for s in catalogo.values():
        if s["start"] is None:
            continue
        n = normaliza_sprint(s["name"], cfg)
        g = grupos.setdefault(n, {"name": n, "state": "closed", "start": s["start"], "complete": s["complete"],
                                  "originales": []})
        g["originales"].append(s["name"])
        g["start"] = min(g["start"], s["start"])
        if s["state"] == "active" or s["complete"] is None:
            g["state"], g["complete"] = "active", None
        elif g["complete"] is not None:
            g["complete"] = max(g["complete"], s["complete"])
    return sorted(grupos.values(), key=lambda g: g["start"], reverse=True)


# ------------------------------------------------- which Jira sprints and tickets
MODOS_GRUPO = {"nombre": "Normalized name", "fechas": "Normalized name + sprints with the same dates"}


def sprints_del_grupo(cfg: dict, catalogo: dict, sprint: str, modo: str | None = None,
                      tolerancia_dias: int | None = None) -> list[dict]:
    """Jira sprints that make up `sprint` (normalized name), oldest first.

    modo "nombre": every started sprint whose name normalizes to `sprint` (QA - PI39.4, PI39.4 Automation).
    modo "fechas": those plus any other started sprint whose start AND end fall within
    `tolerancia_dias` of theirs (sprints of other boards with another naming, e.g. "Team Sprint 12").
    """
    rc = cfg.get("reconstruccion", {}) or {}
    modo = modo or rc.get("agrupar_por", "nombre")
    tol = pd.Timedelta(days=int(rc.get("tolerancia_dias", 2) if tolerancia_dias is None else tolerancia_dias))
    sprint = normaliza_sprint(sprint, cfg)
    grupo = {s["id"]: s for s in catalogo.values() if s["start"] and normaliza_sprint(s["name"], cfg) == sprint}
    if modo == "fechas" and grupo:
        fin = lambda s: s["complete"] or s["end"]
        for s in catalogo.values():
            if s["id"] in grupo or not s["start"]:
                continue
            if any(abs(s["start"] - g["start"]) <= tol and fin(s) is not None and fin(g) is not None
                   and abs(fin(s) - fin(g)) <= tol for g in list(grupo.values())):
                grupo[s["id"]] = s
    return sorted(grupo.values(), key=lambda s: s["start"])


def jql_filtro(cfg: dict, client: JiraClient) -> tuple[str, str]:
    """(JQL, origin) of the extraction filter: the JQL of the settings, or the JQL saved in the Jira
    filter (asked to Jira). Raises if there is no filter or Jira cannot give its JQL."""
    j = cfg.get("jira", {})
    if (j.get("jql") or "").strip():
        return j["jql"].strip(), "JQL in the settings"
    fid = parse_filter_id(j.get("filtro_id", ""))
    if not fid:
        raise ValueError("Set a filter or a JQL (Extraction → Filter).")
    info = client.filter_info(fid)
    if not info.get("jql"):
        raise ValueError(f"Jira did not return the JQL of filter {fid}.")
    return info["jql"], f"filter {fid} · {info.get('name', '')}".strip(" ·")


def jql_reconstruccion(cfg: dict, client: JiraClient, grupo: list[dict], log=print) -> tuple[str, bool]:
    """JQL to rebuild: the filter's JQL with its Sprint condition (openSprints(), {sprint}...) replaced
    by `sprint in (<ids of the group>)`. Returns (jql, uses_filter). Without the filter's JQL it
    falls back to `sprint in (<ids>)`. reconstruccion.jql_alcance is added if set."""
    try:
        base, _ = jql_filtro(cfg, client)
    except Exception as e:
        log(f"  warning: the filter's JQL could not be read ({e}); only the sprint IDs are used "
            "(set reconstruccion.jql_alcance to limit the tickets).")
        base = None
    return armar_jql_reconstruccion(cfg, base, grupo), base is not None


def armar_jql_reconstruccion(cfg: dict, base: str | None, grupo: list[dict]) -> str:
    """`base` (the filter's JQL, or None) with its Sprint condition replaced by the group's IDs,
    plus reconstruccion.jql_alcance if set."""
    clausula = f"sprint in ({', '.join(s['id'] for s in grupo)})"
    jql = jql_reemplaza_sprint(base, clausula, cfg.get("campos", {}).get("sprint", "")) if base else clausula
    alcance = str((cfg.get("reconstruccion", {}) or {}).get("jql_alcance", "") or "").strip()
    if alcance:
        jql = f"({_sin_order(jql)}) AND ({alcance})" + _order(jql)
    return jql


def _order(jql: str) -> str:
    m = re.search(r"\s+order\s+by\s+.*$", jql, re.IGNORECASE | re.DOTALL)
    return m.group(0) if m else ""


def _sin_order(jql: str) -> str:
    return jql[:len(jql) - len(_order(jql))]


# ----------------------------------------------------------- 3) + 4) rebuild
def _fila_en(base: dict, hist: list[dict], periodos: list[dict], t: pd.Timestamp, sprint_actual: dict,
             catalogo: dict, cfg: dict, estados: dict, lookup: dict, t_estancia: pd.Timestamp | None = None) -> dict:
    """Ticket row as it was at moment t (same columns as a real snapshot)."""
    f = cfg.get("campos", {})
    bloqueo = cfg.get("bloqueo", {})
    blocked_labels = {str(x).lower() for x in bloqueo.get("labels", [])}
    fila = dict(base)

    status = valor_en(cambios(hist, {"status"}), t, base["status"]) or base["status"]
    cat_jira = estados.get(str(status).lower(), base["status_category_jira"] if status == base["status"] else "")
    categoria = categoria_de(status, cat_jira, lookup)
    assignee = valor_en(cambios(hist, {"assignee"}), t, base["assignee"]) or "Unassigned"
    flag_campos = {"flagged"} | ({str(f["flagged"]).lower()} if f.get("flagged") else set())
    flagged = valor_en(cambios(hist, flag_campos), t, base["flagged"]) or ""
    labels_txt = valor_en(cambios(hist, {"labels"}), t, None)
    labels = str(labels_txt).split() if labels_txt is not None else \
        [x.strip() for x in str(base["labels"]).split(";") if x.strip()]

    # sprints the ticket was in while they were active, up to this one (in date order)
    sprints = sprints_previos_activos(periodos, catalogo, sprint_actual["start"], {sprint_actual["id"]}) \
        + [sprint_actual]

    fila.update({
        "status": status, "categoria": categoria, "status_category_jira": cat_jira,
        "assignee": assignee, "flagged": flagged, "labels": "; ".join(labels),
        "bloqueado": es_bloqueado(categoria, flagged, labels, bloqueo, blocked_labels),
        "sprints": "; ".join(s["name"] for s in sprints), "sprint_actual": sprint_actual["name"],
        "num_sprints": len(sprints), "bloqueado_desde": "", "dias_bloqueado": None,
        "verificando_desde": "", "dias_verificando": None,
        "ultimo_comentario": "", "fecha_ultimo_comentario": "",
        "updated": "", "resolutiondate": base["resolutiondate"] if (ts(base["resolutiondate"]) or t) <= t else "",
    })
    # when it entered this sprint (the stay that includes t) and, if it was taken out before the
    # sprint was completed, when it left
    p = periodo_en(periodos, {sprint_actual["id"]}, t) or periodo_en(periodos, {sprint_actual["id"]}, t_estancia or t)
    fin = sprint_actual.get("complete")
    fila["entro_sprint"] = _fecha_txt(p["desde"]) if p else ""
    fila["salio_sprint"] = _fecha_txt(p["hasta"]) if p and p["hasta"] is not None and (fin is None or p["hasta"] <= fin) \
        else ""
    if fila["bloqueado"]:
        antes = [h for h in hist if (ts(h.get("created")) or t) <= t]
        desde = _blocked_since(antes, cfg)
        fila["bloqueado_desde"] = desde or _texto_local(t)
    if categoria == CAT_VERIFYING:
        antes = [h for h in hist if (ts(h.get("created")) or t) <= t]
        fila["verificando_desde"] = _category_since(antes, cfg, CAT_VERIFYING) or _texto_local(t)
    fila["entro_rfa"], fila["rfa_a_done"] = transiciones(hist, cfg, estados, hasta=t)
    fila["historial_estados"] = linea_estados(hist, cfg, base["status"], estados, hasta=t)
    fila["historial_bloqueo"] = linea_bloqueo(hist, cfg, base["status"], base["flagged"], base["labels"], estados,
                                              hasta=t)
    return fila


def sprints_desde_historial(cfg: dict, client: JiraClient, issues: list[dict], df: pd.DataFrame,
                            sprint: str, momento: datetime, log=print,
                            ids_actuales: set[str] | None = None) -> tuple[dict[str, list], dict]:
    """Normal extraction: completes the "sprints" column of each ticket with the sprints it was in
    while they were active (from the changelog), so a ticket moved by hand from one sprint to
    another still counts as carry-in. The current sprint (all Jira sprints with the normalized
    name `sprint`) is not a previous one. Changes `df` in place.

    Also fills entro_sprint (when each ticket entered the current sprint) and sprint_inicio (when the
    current sprint started in Jira).

    Returns ({key: changelog} to reuse it, context {catalogo, actual, corte} for salidas_del_sprint).
    On error, the Sprint field is kept and the context is empty.
    """
    campo = cfg.get("campos", {}).get("sprint")
    if not campo or df.empty:
        return {}, {}
    try:
        catalogo = catalogo_sprints(cfg, client, log)
    except Exception as e:
        log(f"  warning: sprint history not used ({e}); carry-in uses the Sprint field only.")
        return {}, {}
    corte = pd.Timestamp(momento.astimezone()).tz_convert("UTC")
    # the current sprint: every Jira sprint with its normalized name + the ones chosen for the snapshot
    actual = {sid for sid, s in catalogo.items() if normaliza_sprint(s["name"], cfg) == sprint} | set(ids_actuales or ())
    inicios = [catalogo[i]["start"] for i in actual
               if i in catalogo and catalogo[i]["start"] is not None and catalogo[i]["start"] <= corte]
    df["sprint_inicio"] = _fecha_txt(min(inicios)) if inicios else ""
    por_key = {it["key"]: it for it in issues}
    historiales, fallidos, agregados = {}, set(), 0
    try:  # statusCategory of statuses that are not in the mapping (transitions chart)
        estados = {str(e.get("name", "")).lower(): str((e.get("statusCategory") or {}).get("key", ""))
                   for e in client.statuses()}
    except Exception:
        estados = {}
    log(f"Reading the sprint history of {len(df)} tickets (carry-in)...")
    for n, idx in enumerate(df.index, 1):
        key = df.at[idx, "key"]
        if n % 25 == 0 or n == len(df):
            log(f"  history {n}/{len(df)}...")
        try:
            hist = client.changelog(key)
        except Exception as e:
            log(f"  warning: could not read the changelog of {key}: {e}")
            continue
        historiales[key] = hist
        df.at[idx, "entro_rfa"], df.at[idx, "rfa_a_done"] = transiciones(hist, cfg, estados)
        df.at[idx, "historial_estados"] = linea_estados(hist, cfg, df.at[idx, "status"], estados)
        df.at[idx, "historial_bloqueo"] = linea_bloqueo(hist, cfg, df.at[idx, "status"], df.at[idx, "flagged"],
                                                        df.at[idx, "labels"], estados)
        fl = (por_key.get(key) or {}).get("fields", {})
        actuales = {str(s["id"]) for s in parse_sprints(fl.get(campo)) if s["id"]}
        periodos = periodos_sprint(hist, campo, actuales, ts(fl.get("created")), ts(fl.get("updated")))
        completar_catalogo(catalogo, {p["id"] for p in periodos}, client, fallidos)
        nombres = [s["name"] for s in sprints_previos_activos(periodos, catalogo, corte, actual)]
        del_campo = [x.strip() for x in str(df.at[idx, "sprints"] or "").split(";") if x.strip()]
        nuevos = [x for x in nombres if x not in del_campo]
        agregados += bool(nuevos)
        nombres += [x for x in del_campo if x not in nombres]
        df.at[idx, "sprints"] = "; ".join(nombres)
        df.at[idx, "num_sprints"] = len(nombres)
        p = periodo_en(periodos, actual, corte)  # when it entered the current sprint
        df.at[idx, "entro_sprint"] = _fecha_txt(p["desde"]) if p else ""
    if agregados:
        log(f"  {agregados} ticket(s) had previous sprints that are no longer in their Sprint field.")
    return historiales, {"catalogo": catalogo, "actual": actual, "corte": corte}


def salidas_del_sprint(cfg: dict, client: JiraClient, ctx: dict, claves: list[str], log=print) -> pd.DataFrame:
    """Close snapshot: tickets of the start snapshot (`claves`) that the filter no longer returns.
    Those that were taken out of the current sprint are returned as rows with their current status and
    `salio_sprint` (when they left), so the report can apply the 24 h rule (left right before closing
    -> carry over; earlier -> removed). Tickets that did not leave the sprint (e.g. no longer match the
    filter) are not returned: they stay removed."""
    campo = cfg.get("campos", {}).get("sprint")
    if not claves or not ctx.get("catalogo") or not campo:
        return pd.DataFrame()
    actual, corte = ctx["actual"], ctx["corte"]
    try:  # same team scope as the filter: its Sprint condition replaced by the keys
        base, _ = jql_filtro(cfg, client)
    except Exception:
        base = None
    page = int(cfg.get("jira", {}).get("page_size", 100))
    issues = []
    for i in range(0, len(claves), 100):
        por_key = f"key in ({', '.join(claves[i:i + 100])})"
        jql = jql_reemplaza_sprint(base, por_key, campo) if base else por_key
        issues += client.search(jql, requested_fields(cfg), page)
    if not issues:
        return pd.DataFrame()
    filas = normalize(issues, cfg, datetime.now())
    por_key = {it["key"]: it for it in issues}
    fuera = []
    for idx in filas.index:
        key = filas.at[idx, "key"]
        try:
            hist = client.changelog(key)
        except Exception as e:
            log(f"  warning: could not read the changelog of {key}: {e}")
            continue
        fl = por_key[key].get("fields", {})
        actuales = {str(s["id"]) for s in parse_sprints(fl.get(campo)) if s["id"]}
        periodos = periodos_sprint(hist, campo, actuales, ts(fl.get("created")), ts(fl.get("updated")))
        if periodo_en(periodos, actual, corte):  # still in the sprint: it only left the filter
            continue
        p = max((p for p in periodos if p["id"] in actual and p["hasta"] is not None and p["hasta"] <= corte),
                key=lambda p: p["hasta"], default=None)
        if p is None:
            continue
        filas.at[idx, "entro_sprint"] = _fecha_txt(p["desde"])
        filas.at[idx, "salio_sprint"] = _fecha_txt(p["hasta"])
        fuera.append(idx)
    if fuera:
        log(f"  {len(fuera)} ticket(s) of the start were taken out of the sprint (kept with the date they left).")
    return filas.loc[fuera]


def reconstruir(cfg: dict, sprint: str, client: JiraClient | None = None, log=print,
                modo: str | None = None, catalogo: dict | None = None) -> dict:
    """Rebuilds and saves the start (and close, if the sprint is completed) snapshots of `sprint`
    (normalized name, e.g. "PI39.4"). modo: how Jira sprints are grouped (see sprints_del_grupo).
    Returns {"inicio": path, "cierre": path|None, ...}."""
    client = client or client_from_env(cfg)
    rc = cfg.get("reconstruccion", {}) or {}
    campo = cfg.get("campos", {}).get("sprint")
    if not campo:
        raise ValueError("Set the Sprint field ID in Settings → Fields.")
    sprint = normaliza_sprint(sprint, cfg)
    # legacy: the 24 h rule is now applied by the report (Settings → Metrics & formulas)
    margen = pd.Timedelta(minutes=int(rc.get("margen_inicio_min", 0) or 0))

    # 2) sprint dates
    if catalogo is None:
        log("Reading the sprints of the team's boards...")
        catalogo = catalogo_sprints(cfg, client, log)
    catalogo = dict(catalogo)  # completar_catalogo adds sprints: never touch the caller's (cached) dict
    grupo = sprints_del_grupo(cfg, catalogo, sprint, modo)
    if not grupo:
        raise ValueError(f"No started sprint called {sprint} was found on the boards of the filter.")
    for s in grupo:
        log(f"  {s['name']} (id {s['id']}): start {_texto_local(s['start'])} · "
            f"completed {_texto_local(s['complete']) or 'not yet (active)'}")
    completo = all(s["complete"] is not None for s in grupo)

    # candidate tickets: the filter with its Sprint condition replaced by these sprints
    # + the tickets Jira reports as removed (they no longer have the sprint: same filter, by key)
    jql, _ = jql_reconstruccion(cfg, client, grupo, log)
    clausula = f"sprint in ({', '.join(s['id'] for s in grupo)})"
    log(f"JQL: {jql}")
    page = int(cfg.get("jira", {}).get("page_size", 100))
    campos = list(dict.fromkeys(requested_fields(cfg)))
    issues = client.search(jql, campos, page, progress=lambda n: log(f"  {n} tickets downloaded..."))
    removidos = set()
    for s in grupo:
        try:
            removidos |= set(client.sprint_removed_keys(s["board"], s["id"]))
        except Exception as e:
            log(f"  note: Jira's sprint report is not available for {s['name']} ({e}); "
                "tickets removed from the sprint are only found if they still have it in their history.")
    faltan = sorted(removidos - {i["key"] for i in issues})
    for i in range(0, len(faltan), 100):
        por_key = f"key in ({', '.join(faltan[i:i + 100])})"
        issues += client.search(_sin_order(jql).replace(clausula, por_key), campos, page)
    log(f"{len(issues)} candidate tickets ({len(faltan)} of them removed from the sprint).")

    # status -> statusCategory, for statuses that are not mapped in the settings
    try:
        estados = {str(e.get("name", "")).lower(): str((e.get("statusCategory") or {}).get("key", ""))
                   for e in client.statuses()}
    except Exception:
        estados = {}
    lookup = status_lookup(cfg)
    base_df = normalize(issues, cfg, datetime.now())
    bases = {r["key"]: r for r in base_df.to_dict("records")}

    # 1) + 3) + 4) per ticket
    filas_ini, filas_fin = [], []
    fallidos: set[str] = set()
    for n, it in enumerate(issues, 1):
        key = it["key"]
        if n % 25 == 0 or n == len(issues):
            log(f"  history {n}/{len(issues)}...")
        try:
            hist = client.changelog(key)
        except Exception as e:
            log(f"  warning: could not read the changelog of {key}: {e} (skipped)")
            continue
        fl = it.get("fields", {})
        actuales = {str(s["id"]) for s in parse_sprints(fl.get(campo)) if s["id"]}
        periodos = periodos_sprint(hist, campo, actuales, ts(fl.get("created")), ts(fl.get("updated")))
        completar_catalogo(catalogo, {p["id"] for p in periodos}, client, fallidos)
        base = bases[key]

        en_ini = next((s for s in grupo if en_sprint(periodos, s["id"], s["start"] + margen)), None)
        if en_ini:
            filas_ini.append(_fila_en(base, hist, periodos, en_ini["start"] + margen, en_ini,
                                      catalogo, cfg, estados, lookup))
        en_fin = next((s for s in grupo if s["complete"] is not None
                       and en_sprint(periodos, s["id"], s["complete"])), None) if completo else None
        salida = None
        if completo and not en_fin:
            # taken out of the sprint while it was active: kept in the close with `salio_sprint` (when it
            # left) and its status at completion; the report decides with the 24 h rule whether it is
            # removed or carry over
            salida = max(((p, s) for s in grupo for p in periodos
                          if p["id"] == s["id"] and p["hasta"] is not None and s["complete"] is not None
                          and s["start"] < p["hasta"] <= s["complete"]),
                         key=lambda x: x[0]["hasta"], default=None)
            en_fin = salida[1] if salida else None
        if en_fin:
            fila = _fila_en(base, hist, periodos, en_fin["complete"], en_fin, catalogo, cfg, estados, lookup,
                            t_estancia=salida[0]["hasta"] - pd.Timedelta(seconds=1) if salida else None)
            # comments: the last one up to the close, and those of the sprint (day-by-day view of pages 4 and 5)
            # for the tickets blocked or in verifying at close or at some point during the sprint
            ini_local = pd.Timestamp(_local(min(g["start"] for g in grupo)))
            if fila["bloqueado"] or fila["categoria"] == CAT_VERIFYING \
                    or paso_por(fila["historial_bloqueo"], "Yes", ini_local) \
                    or paso_por(fila["historial_estados"], CAT_VERIFYING, ini_local):
                try:
                    comentarios = client.comments(key)
                    hasta = pd.Timestamp(_local(en_fin["complete"]))
                    fila["ultimo_comentario"], fila["fecha_ultimo_comentario"] = ultimo_comentario(comentarios, hasta)
                    fila["comentarios_sprint"] = comentarios_sprint(comentarios, ini_local, hasta)
                except Exception as e:
                    log(f"  warning: could not read the comments of {key}: {e}")
            filas_fin.append(fila)

    cols = list(base_df.columns)
    out = {"sprint": sprint, "inicio": None, "cierre": None,
           "tickets_inicio": len(filas_ini), "tickets_cierre": len(filas_fin) if completo else None}
    t_ini = _local(min(s["start"] for s in grupo) + margen)
    inicio_txt = _fecha_txt(min(s["start"] for s in grupo))  # when the sprint started in Jira
    incluidos = "; ".join(s["name"] for s in grupo)  # Jira sprints the rebuilt snapshots cover
    filas_ini = [dict(f, sprint_inicio=inicio_txt, sprints_incluidos=incluidos) for f in filas_ini]
    filas_fin = [dict(f, sprint_inicio=inicio_txt, sprints_incluidos=incluidos) for f in filas_fin]
    df_ini = add_days(pd.DataFrame(filas_ini, columns=cols), t_ini)
    out["inicio"] = save_snapshot(df_ini, cfg, sprint, "inicio", t_ini, fuente=FUENTE_CHANGELOG)
    log(f"Start rebuilt: {len(df_ini)} tickets → {out['inicio']}")
    if completo:
        t_fin = _local(max(s["complete"] for s in grupo))
        df_fin = add_days(pd.DataFrame(filas_fin, columns=cols), t_fin)
        out["cierre"] = save_snapshot(df_fin, cfg, sprint, "cierre", t_fin, fuente=FUENTE_CHANGELOG)
        log(f"Close rebuilt: {len(df_fin)} tickets → {out['cierre']}")
    else:
        log("The sprint is still active: only the start is rebuilt (take a close or mid-sprint snapshot "
            "to see the outcome).")
    return out
