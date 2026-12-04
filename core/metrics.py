"""Sprint metrics: compares the start snapshot against the close snapshot.

Definitions (configurable in config.yaml -> metricas / formulas):
  committed            tickets present in the START snapshot (the commitment)
  delivered            committed tickets that are in categorias_entregado (Done) at CLOSE
  engineering_done     committed tickets that are in categorias_ingenieria at CLOSE
                       (Done + Ready for Acceptance + Verifying by default)
  added                tickets present at close but not at start (added scope)
  added_delivered      added tickets that ended in categorias_entregado
  removed              tickets present at start but no longer at close
  carry_over           everything at close that is NOT delivered (moves to the next sprint)
  carry_over_committed only the committed part of carry_over
  blocked              blocked at close;  blocked_start = blocked at start
  verifying            in the Verifying category at close;  verifying_start = at start
  total_end            everything present at close
  carry_in             start tickets that were already in previous sprints (counted by normalized
                       sprint name, so "QA - PI34.1" and "PI34.1 Automation" are one sprint)

Everything is measured in number of tickets.
"""
from __future__ import annotations

import ast
import operator as op
import re

import numpy as np
import pandas as pd

from .config import normaliza_sprint, uses_components
from .snapshots import CAT_DONE, CAT_RFA, CAT_VERIFYING, categoria_en, lee_comentarios, opciones_sprint, tramo_en

VARIABLES = ["committed", "delivered", "engineering_done", "carry_over", "carry_over_committed",
             "added", "added_delivered", "removed", "blocked", "blocked_start", "verifying", "verifying_start", "total_end", "carry_in"]

# Segments of the "Commitment vs outcome" chart: the status category of each ticket at close,
# most to least advanced (the same categories as page 2), plus Removed.
SEG_DONE = "Done"
SEG_RFA = "Ready for Acceptance"
SEG_VERIFYING = "Verifying"
SEG_EN_PROGRESO = "In Progress"
SEG_SIN_INICIAR = "To Do"
SEG_BLOQUEADO = "Blocked"
SEG_REMOVIDO = "Removed from sprint"
SEGMENTOS = [SEG_DONE, SEG_RFA, SEG_VERIFYING, SEG_EN_PROGRESO, SEG_SIN_INICIAR, SEG_BLOQUEADO, SEG_REMOVIDO]
# progress = one blue, dark (most advanced) to light; blocked = alert red; removed = gray.
# (fill color, color of the number inside the block)
SEG_COLORES = {
    SEG_DONE: ("#184f95", "#ffffff"),
    SEG_RFA: ("#2a6bc0", "#ffffff"),
    SEG_VERIFYING: ("#4a8ee0", "#ffffff"),
    SEG_EN_PROGRESO: ("#86b6ef", "#0b0b0b"),
    SEG_SIN_INICIAR: ("#c6dcf7", "#0b0b0b"),
    SEG_BLOQUEADO: ("#d03b3b", "#ffffff"),
    SEG_REMOVIDO: ("#a3a29c", "#0b0b0b"),
}

# Bands over the committed bar: Engineering done (above) / committed carry over (below)
COLOR_ENG, COLOR_CARRY = "#0f8a6a", "#d9822b"

# Groups of the stacked chart
GRP_COMMITTED, GRP_ADDED = "Committed", "Added"

# Carry over reason by category at close
MOTIVOS = {
    "To Do": "Not started",
    "In Progress": "In development",
    "Verifying": "In verification (QA)",
    "Ready for Acceptance": "Pending acceptance",
    "Blocked": "Blocked",
}

# Ticket detail table (app, Excel, Power BI): internal column -> English column
DETAIL_COLUMNS = {
    "key": "ticket", "summary": "summary", "issue_type": "issue_type", "componente": "component",
    "assignee": "assignee", "categoria_ini": "category_start", "categoria_fin": "category_end",
    "resultado": "outcome", "en_inicio": "in_start", "en_cierre": "in_end",
    "bloqueado_fin": "blocked_end", "num_sprints": "num_sprints", "sprints_carried": "sprints_carried",
    "entro_sprint": "entered_sprint", "horas_tras_inicio": "entered_hours_after_start",
    "salio_sprint": "left_sprint", "regla_24h": "rule_24h",
    "entro_rfa": "entered_ready_for_acceptance", "rfa_a_done": "ready_for_acceptance_to_done",
}


def detail_table(d: pd.DataFrame) -> pd.DataFrame:
    """Per-ticket comparison with English column names."""
    return d[[c for c in DETAIL_COLUMNS if c in d]].rename(columns=DETAIL_COLUMNS)


# ------------------------------------------------------- safe evaluator
_OPS = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv,
        ast.Pow: op.pow, ast.USub: op.neg, ast.UAdd: op.pos}
_FUNCS = {"min": min, "max": max, "abs": abs, "round": round}


def eval_formula(expr: str, variables: dict):
    """Evaluates an arithmetic expression with variables. Returns None on division by zero."""
    def _ev(n):
        if isinstance(n, ast.Expression):
            return _ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in variables:
                raise ValueError(f"Unknown variable: {n.id}")
            return variables[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](_ev(n.left), _ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](_ev(n.operand))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS:
            return _FUNCS[n.func.id](*[_ev(a) for a in n.args])
        raise ValueError("Expression not allowed (only + - * / ** and min/max/abs/round)")
    try:
        return _ev(ast.parse(str(expr), mode="eval"))
    except ZeroDivisionError:
        return None


def format_value(v, formato: str) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    if formato == "pct":
        return f"{v * 100:.1f}%"
    if formato == "int":
        return f"{int(round(v)):,}"
    return f"{v:,.1f}"


# ------------------------------------------------------------- comparison
def _filtra(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    excl = {t.lower() for t in cfg.get("metricas", {}).get("tipos_excluidos", [])}
    return df[~df["issue_type"].str.lower().isin(excl)].copy()


def _pi_orden(nombre: str):
    """(PI, sprint) of a normalized name like "PI34.1", or None if it does not have that shape."""
    m = re.fullmatch(r"PI(\d+)\.(\d+)", str(nombre))
    return (int(m.group(1)), int(m.group(2))) if m else None


def sprints_incluidos(df: pd.DataFrame | None) -> list[str]:
    """Jira sprints a snapshot covers: its `sprints_incluidos` column or, in snapshots without it, the
    distinct current sprints (`sprint_actual`) of its tickets."""
    if df is None or df.empty:
        return []
    for col in ("sprints_incluidos", "sprint_actual"):
        if col in df:
            vals = [x.strip() for v in df[col].fillna("").astype(str) for x in v.split(";")]
            vals = list(dict.fromkeys(x for x in vals if x and x != "nan"))
            if vals:
                return vals if col == "sprints_incluidos" else sorted(vals)
    return []


def texto_sprints_jira(s: dict) -> str:
    """"Jira sprints: A · B" for the report header (start and close listed apart when they differ)."""
    ini, fin = s.get("sprints_jira_inicio") or [], s.get("sprints_jira_cierre") or []
    if not ini and not fin:
        return ""
    if not fin or fin == ini:
        return "Jira sprints: " + " · ".join(ini or fin)
    return f"Jira sprints — start: {' · '.join(ini) or '—'} | close: {' · '.join(fin)}"


def sprints_actuales(start: pd.DataFrame, end: pd.DataFrame | None, cfg: dict) -> set[str]:
    """Normalized names that count as THIS sprint (not as a previous one): the snapshot's sprint name +
    every Jira sprint the start/close snapshots cover (several, for teams with unnormalized names)."""
    nombres = {normaliza_sprint(start["sprint"].iloc[0], cfg)} if "sprint" in start and len(start) else set()
    for df in (start, end):  # only the explicit column: older snapshots keep counting as before
        if df is not None and "sprints_incluidos" in df:
            nombres |= {normaliza_sprint(x, cfg) for x in sprints_incluidos(df[["sprints_incluidos"]])}
    return {n for n in nombres if n}


def sprints_previos(txt, actual, cfg: dict) -> list[str]:
    """Distinct previous sprints of a ticket (normalized names), without the current sprint.

    `txt` is the snapshot "sprints" column ("QA - PI34.1; PI34.1 Automation"). Several Jira
    sprints with the same normalized name count once. Sprints later than the current one
    (when both look like PI<n>.<s>) are not previous and are skipped. `actual` is one normalized name
    or a set of them (every Jira sprint the snapshot covers).
    """
    actuales = {actual} if isinstance(actual, str) else set(actual)
    orden_actual = max((o for o in map(_pi_orden, actuales) if o), default=None)
    vistos = []
    if txt is None or (isinstance(txt, float) and pd.isna(txt)):  # NaN is truthy: it would be a sprint "nan"
        txt = ""
    for x in str(txt).split(";"):
        n = normaliza_sprint(x, cfg)
        if not n or n in actuales or n in vistos:
            continue
        orden = _pi_orden(n)
        if orden_actual and orden and orden > orden_actual:
            continue
        vistos.append(n)
    return vistos


def _num_previos(d: pd.DataFrame, sufijo: str, actual, cfg: dict) -> pd.Series:
    """Number of previous sprints per ticket for the start ("ini") or close ("fin") snapshot."""
    col = f"sprints_{sufijo}"
    if col in d:
        return d[col].map(lambda t: len(sprints_previos(t, actual, cfg))).astype(int)
    # very old snapshots without the "sprints" column: raw Jira count minus the current sprint
    if f"num_sprints_{sufijo}" not in d:
        return pd.Series(0, index=d.index)
    num = pd.to_numeric(d[f"num_sprints_{sufijo}"], errors="coerce")
    return (num.fillna(1) - 1).clip(lower=0).astype(int)


TRANS_RFA = "Any → Ready for Acceptance"
TRANS_DONE = "Ready for Acceptance → Done"
EN_RFA = "In Ready for Acceptance"  # tickets that were in it at the end of each day (not moves)
EN_DONE = "In Done"
EN_TOTAL = "In review stage"  # EN_RFA + EN_DONE (a ticket is never in both at once)


def _dias_habiles(f: pd.Series, habiles: pd.DatetimeIndex) -> pd.Series:
    """Working-day number (1 = first working day) of each date. A weekend date counts on the next working
    day (the last one if the sprint closes on a weekend). NaT stays NaN."""
    fn = f.dropna().dt.normalize()
    pos = habiles.searchsorted(fn.values) + 1
    return pd.Series(pos, index=fn.index, dtype=float).clip(upper=len(habiles)).reindex(f.index)


def _dias_laborables_entre(ini: pd.Series, fin: pd.Series) -> pd.Series:
    """Days between two timestamps (fractional) minus the Saturdays and Sundays in between."""
    cal = (fin - ini).dt.total_seconds() / 86400
    a = ini.dt.normalize().values.astype("datetime64[D]")
    b = fin.dt.normalize().values.astype("datetime64[D]")
    fines = (b - a).astype(int) - np.busday_count(a, b)
    return (cal - fines).clip(lower=0)


def _habiles(t0: pd.Timestamp, t_fin: pd.Timestamp) -> pd.DatetimeIndex:
    """Working days (Mon-Fri) of the sprint, from the start day to the snapshot day."""
    habiles = pd.bdate_range(t0.normalize(), t_fin.normalize())  # Saturdays and Sundays are left out
    if not len(habiles):  # sprint entirely on a weekend: keep the calendar days
        habiles = pd.date_range(t0.normalize(), t_fin.normalize())
    return habiles


# Day-by-day view of pages 4 (Blockers) and 5 (Verifying): timeline column and the value that counts
POR_DIA = {"blocked": ("historial_bloqueo", "Yes"), "verifying": ("historial_estados", CAT_VERIFYING)}


def por_dia_bloqueo_verifying(d: pd.DataFrame) -> dict:
    """Which tickets were blocked / in verifying at the end of each working day of the sprint (the last day:
    at the close or mid-sprint snapshot), from each ticket's timeline (historial_bloqueo / historial_estados).
    Only tickets in the sprint at close, and only from the moment they entered the sprint.

    Returns {"dias": ["Day 1", ...], "fechas": ["Tue 04 Nov", ...], "blocked": df, "verifying": df}; each df
    has Ticket, Summary and one column per day with the days the ticket had been in that state (calendar
    days, like "Days blocked"; empty = not in that state). df = None when the snapshots lack that timeline."""
    t0, t_fin = d.attrs.get("t0"), d.attrs.get("t_fin")
    if t0 is None or t_fin is None or pd.isna(t0) or pd.isna(t_fin):
        return {}
    habiles = _habiles(t0, t_fin)
    n = len(habiles)
    momentos = [t_fin if i == n - 1 else min(f + pd.Timedelta(hours=23, minutes=59, seconds=59), t_fin)
                for i, f in enumerate(habiles)]
    out = {"dias": [f"Day {i}" for i in range(1, n + 1)], "fechas": [f.strftime("%a %d %b") for f in habiles],
           "momentos": momentos, "inicio": habiles[0]}
    dentro = d[d["en_cierre"]]
    entro = pd.to_datetime(dentro["entro_sprint"].replace("", None), errors="coerce") \
        if "entro_sprint" in dentro else pd.Series(pd.NaT, index=dentro.index)
    for clave, (col, valor) in POR_DIA.items():
        lineas = dentro[col].fillna("").astype(str) if col in dentro else pd.Series("", index=dentro.index)
        if not (lineas != "").any():
            out[clave] = None
            continue
        filas = []
        for idx in dentro.index[lineas != ""]:
            dias = []
            for m in momentos:
                v, desde = tramo_en(lineas[idx], m)
                fuera = pd.notna(entro[idx]) and entro[idx] > m  # not in the sprint yet
                dias.append(None if fuera or v != valor else max(0, (m - (desde if desde is not None else t0)).days))
            if any(x is not None for x in dias):
                filas.append([dentro.at[idx, "key"], dentro.at[idx, "summary"]] + dias)
        df = pd.DataFrame(filas, columns=["Ticket", "Summary"] + out["dias"])
        for c in out["dias"]:
            df[c] = pd.to_numeric(df[c], errors="coerce").astype("Int64")
        primero = df[out["dias"]].notna().values.argmax(axis=1) if len(df) else []
        out[clave] = df.assign(_p=primero).sort_values(["_p", "Ticket"]).drop(columns="_p").reset_index(drop=True)
    # comments of the sprint of those tickets (last comment of each day)
    col = dentro["comentarios_sprint"].fillna("").astype(str) if "comentarios_sprint" in dentro \
        else pd.Series("", index=dentro.index)
    out["con_comentarios"] = bool((col != "").any())
    out["comentarios"] = {dentro.at[idx, "key"]: lee_comentarios(col[idx]) for idx in dentro.index[col != ""]}
    return out


def comentario_del_dia(pdia: dict, ticket: str, i: int) -> dict | None:
    """Last comment of a ticket at the end of sprint day i (0-based; the last day: at the snapshot), from the
    day-by-day data: {"t", "autor", "texto", "nuevo" (written that day), "n_dia" (comments written that day)}.
    None if it had no comment yet."""
    lista, momentos = (pdia.get("comentarios") or {}).get(ticket) or [], pdia.get("momentos") or []
    if not lista or i >= len(momentos):
        return None
    hasta = momentos[i]
    desde = momentos[i - 1] if i else pdia["inicio"]  # day 1: from the start of that day
    previos = [c for c in lista if c[0] <= hasta]
    if not previos:
        return None
    t, autor, texto = previos[-1]
    return {"t": t, "autor": autor, "texto": texto, "nuevo": t > desde,
            "n_dia": sum(1 for c in previos if c[0] > desde)}


def resumen_por_dia(pdia: dict, clave: str) -> dict | None:
    """Whole-sprint summary of the day-by-day view (same cards in the app and the HTML report):
    tickets that were in that state on some day, the most at once (and the day), the longest stretch (days,
    ticket, day) and the average of each ticket's longest stretch. None without data."""
    df = (pdia or {}).get(clave)
    if df is None or df.empty:
        return None
    dias, fechas = pdia["dias"], pdia["fechas"]
    vals = df[dias].astype("float")
    conteo = vals.notna().sum()
    j = int(conteo.values.argmax())  # first day with the most
    por_ticket = vals.max(axis=1)
    fila = int(por_ticket.values.argmax())
    dia_max = int(vals.iloc[fila].values.argmax()) if pd.notna(por_ticket.iloc[fila]) else None
    return {"tickets": int(len(df)), "a_la_vez": int(conteo.iloc[j]), "dia_a_la_vez": f"{dias[j]} · {fechas[j]}",
            "max_dias": int(por_ticket.iloc[fila]) if pd.notna(por_ticket.iloc[fila]) else None,
            "ticket_max": str(df["Ticket"].iloc[fila]),
            "dia_max": f"{dias[dia_max]} · {fechas[dia_max]}" if dia_max is not None else "",
            "promedio_max": round(float(por_ticket.mean()), 1)}


def transiciones_por_dia(d: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Tickets in the sprint at close, counted by the sprint day on which they moved (last time) into
    Ready for Acceptance and from Ready for Acceptance to Done. Only working days (Mon-Fri): Day 1 = the
    first working day from the sprint start in Jira (or the start snapshot) up to the close snapshot; a
    move on a weekend counts on the next working day.

    Also EN_RFA / EN_DONE / EN_TOTAL: tickets that WERE in Ready for Acceptance / Done / either at the end
    of each working day (the last day: at the close / mid-sprint snapshot), from each ticket's status timeline.

    Returns (one row per day: day, date, label, TRANS_RFA, TRANS_DONE, EN_RFA, EN_DONE, EN_TOTAL)
    and a summary dict: {TRANS_x: {"total", "antes" (before day 1), "ultimos2" (in the last 2 working days),
    "mitad" (day by which half of them happened), "promedio" (moves per working day)}, "dias_rfa_done": average working days
    from Ready for Acceptance to Done, "con_datos", "n_dias"}.
    """
    t0, t_fin = d.attrs.get("t0"), d.attrs.get("t_fin")
    vacio = (pd.DataFrame(columns=["day", "date", "label", TRANS_RFA, TRANS_DONE, EN_RFA, EN_DONE, EN_TOTAL]),
             {"con_datos": False})
    if t0 is None or t_fin is None or pd.isna(t0) or pd.isna(t_fin):
        return vacio
    dentro = d[d["en_cierre"]]
    fechas = {TRANS_RFA: pd.to_datetime(dentro["entro_rfa"].replace("", None), errors="coerce"),
              TRANS_DONE: pd.to_datetime(dentro["rfa_a_done"].replace("", None), errors="coerce")}
    lineas = dentro["historial_estados"] if "historial_estados" in dentro else pd.Series("", index=dentro.index)
    if not any(f.notna().any() for f in fechas.values()) and not (lineas != "").any():
        return vacio
    dia0, dia_fin = t0.normalize(), t_fin.normalize()
    habiles = _habiles(t0, t_fin)
    n_dias = len(habiles)
    dias = pd.DataFrame({"day": range(1, n_dias + 1)})
    dias["date"] = [f.date() for f in habiles]
    dias["label"] = [f"Day {i}<br>{f.strftime('%a %d %b')}" for i, f in zip(dias["day"], habiles)]
    # in the sprint = from the sprint start day to the snapshot day
    en_rango = lambda f: f.where((f.dt.normalize() >= dia0) & (f.dt.normalize() <= dia_fin))
    res = {"con_datos": True}
    for nombre, f in fechas.items():
        en_sprint = _dias_habiles(en_rango(f), habiles).dropna().astype(int)
        dias[nombre] = dias["day"].map(en_sprint.value_counts()).fillna(0).astype(int)
        acum = en_sprint.sort_values().reset_index(drop=True)
        res[nombre] = {"total": int(len(en_sprint)), "antes": int((f.dt.normalize() < dia0).sum()),
                       "ultimos2": int((en_sprint > n_dias - 2).sum()),
                       "promedio": round(len(en_sprint) / n_dias, 1),
                       "mitad": int(acum.iloc[(len(acum) - 1) // 2]) if len(acum) else None}
    # stock: in Ready for Acceptance at the end of each working day; the last day at the snapshot moment
    # (a close on a weekend then includes the weekend moves, like the cumulative chart)
    lineas = [l for l in lineas if l]
    fin_dia = lambda i, f: t_fin if i == n_dias - 1 else \
        min(pd.Timestamp(f) + pd.Timedelta(hours=23, minutes=59, seconds=59), t_fin)
    estado_dia = [[categoria_en(l, fin_dia(i, f)) for l in lineas] for i, f in enumerate(dias["date"])]
    dias[EN_RFA] = [cats.count(CAT_RFA) for cats in estado_dia]
    dias[EN_DONE] = [cats.count(CAT_DONE) for cats in estado_dia]
    dias[EN_TOTAL] = dias[EN_RFA] + dias[EN_DONE]
    res["con_historial"] = bool(lineas)
    ambos = fechas[TRANS_RFA].notna() & fechas[TRANS_DONE].notna() & (fechas[TRANS_DONE] >= fechas[TRANS_RFA])
    espera = _dias_laborables_entre(fechas[TRANS_RFA][ambos], fechas[TRANS_DONE][ambos])
    res["dias_rfa_done"] = round(float(espera.mean()), 1) if len(espera) else None
    res["n_dias"] = n_dias
    return dias, res


def ideales_transiciones(tr: pd.DataFrame, res: dict) -> dict[str, list[float]]:
    """Reference ("ideal") lines for the page-2 charts, one value per working day:
    - TRANS_RFA: the tickets that reached Ready for Acceptance, sent evenly every day (0 -> total).
    - TRANS_DONE: the same total accepted evenly one day behind, so both lines close at the end.
    - EN_RFA (with status history): the sprint average of tickets in Ready for Acceptance (constant line).
    - EN_DONE (with status history): Done growing evenly from day 1 up to everything that was in the
      review stage (Ready for Acceptance + Done) at the close, i.e. all of it accepted."""
    n = len(tr)
    if not n or not res.get("con_datos"):
        return {}
    i = np.arange(1, n + 1)
    total = res[TRANS_RFA]["total"]
    rfa = total * i / n
    done = total * (i - 1) / (n - 1) if n > 1 else rfa
    out = {TRANS_RFA: rfa, TRANS_DONE: done}
    if res.get("con_historial"):
        out[EN_RFA] = np.full(n, tr[EN_RFA].mean())
        ini, fin = float(tr[EN_DONE].iloc[0]), float(tr[EN_TOTAL].iloc[-1])
        out[EN_DONE] = ini + (fin - ini) * (i - 1) / (n - 1) if n > 1 else np.array([fin])
    return {k: [round(float(v), 2) for v in vals] for k, vals in out.items()}


def lecturas_transiciones(tr: pd.DataFrame, res: dict) -> dict[str, str]:
    """One plain-language sentence per page-2 chart (same text in the app and the HTML report). Markdown:
    **bold**, :orange[...] / :green[...] for the verdict. Keys: "llegada" (cumulative chart), "por_dia"
    (moves per day) and, with status history, "en_estado" (tickets in each stage)."""
    if tr is None or not len(tr) or not res.get("con_datos"):
        return {}
    a, b, n = res[TRANS_RFA], res[TRANS_DONE], res["n_dias"]
    pct = lambda x, t: f"{x / t:.0%}" if t else "—"
    dia = lambda idx: pd.Timestamp(tr.at[idx, "date"]).strftime("%a %d %b")
    out = {}
    if a["total"]:
        delta = tr[TRANS_RFA].cumsum() - tr[TRANS_DONE].cumsum()
        txt = (f"**{a['total']} tickets** reached Ready for Acceptance during the sprint: half of them by "
               f"**day {a['mitad']} of {n}**, and **{pct(a['ultimos2'], a['total'])}** in the last 2 days.")
        if n >= 4 and a["mitad"] > 0.6 * n:
            txt += " :orange[Most of the work arrived late in the sprint.]"
        elif n >= 4 and a["mitad"] <= n / 2:
            txt += " :green[Work arrived at a steady pace.]"
        txt += f" Gap at the end (Δ): **{delta.iloc[-1]:g}** sent and not accepted yet"
        txt += (f"; the widest was **{delta.max():g}**, on {dia(delta.idxmax())}."
                if delta.max() > delta.iloc[-1] else ".")
        out["llegada"] = txt
    txt = (f"On average **{a['promedio']:g} tickets per day** went to Ready for Acceptance and "
           f"**{b['promedio']:g} per day** to Done.")
    if tr[TRANS_RFA].max() > 0:
        pico = tr[TRANS_RFA].idxmax()
        txt += f" Busiest day: **{dia(pico)}**, with **{tr.at[pico, TRANS_RFA]}** to Ready for Acceptance."
    out["por_dia"] = txt
    if res.get("con_historial"):
        fin, pico = tr.iloc[-1], tr[EN_RFA].idxmax()
        txt = (f"At the end: **{fin[EN_DONE]} in Done** and **{fin[EN_RFA]} in Ready for Acceptance** "
               f"({fin[EN_TOTAL]} in the review stage). On average **{round(float(tr[EN_RFA].mean()), 2):g}** were "
               f"in Ready for Acceptance each day.")
        if tr[EN_RFA].max() > fin[EN_RFA]:
            txt += f" The most in Ready for Acceptance at once: **{tr.at[pico, EN_RFA]}**, on {dia(pico)}."
        out["en_estado"] = txt
    return out


def margenes_24h(cfg: dict) -> tuple[float, float]:
    """(hours after the sprint start in which an added ticket still counts as committed,
        hours before closing in which a ticket taken out of the sprint still counts as carry over).
    Settings → Metrics & formulas; older settings had them in minutes under `reconstruccion`."""
    m, rc = cfg.get("metricas", {}) or {}, cfg.get("reconstruccion", {}) or {}
    h_add = m.get("horas_added_committed")
    h_rem = m.get("horas_removed_carry_over")
    if h_add is None:
        h_add = (rc.get("margen_inicio_min") or 0) / 60
    if h_rem is None:
        h_rem = (rc.get("margen_cierre_min") or 0) / 60
    return float(h_add or 0), float(h_rem or 0)


def compare(start: pd.DataFrame, end: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Joins start and close per ticket and sets every flag."""
    m = cfg.get("metricas", {})
    entregado = set(m.get("categorias_entregado", ["Done"]))
    ingenieria = set(m.get("categorias_ingenieria", ["Done"]))

    s = _filtra(start, cfg)
    e = _filtra(end, cfg)
    cols = ["key", "summary", "issue_type", "status", "categoria", "assignee", "reporter", "sprints",
            "componente", "num_sprints", "bloqueado", "bloqueado_desde", "dias_bloqueado",
            "verificando_desde", "dias_verificando", "ultimo_comentario", "fecha_ultimo_comentario", "razon_bloqueo", "equipo_responsable", "eta", "proxima_accion", "labels", "priority",
            "entro_sprint", "salio_sprint", "sprint_inicio", "entro_rfa", "rfa_a_done", "historial_estados",
            "historial_bloqueo", "comentarios_sprint"]
    s = s[[c for c in cols if c in s.columns]].add_suffix("_ini").rename(columns={"key_ini": "key"})
    e = e[[c for c in cols if c in e.columns]].add_suffix("_fin").rename(columns={"key_fin": "key"})
    d = s.merge(e, on="key", how="outer", indicator=True)

    d["en_inicio"] = d["_merge"].isin(["both", "left_only"])
    d["en_cierre"] = d["_merge"].isin(["both", "right_only"])
    d = d.drop(columns="_merge")
    texto = lambda c: d[c].fillna("").astype(str) if c in d else pd.Series("", index=d.index)
    fecha = lambda serie: pd.to_datetime(serie.replace("", None), errors="coerce")
    primero = lambda df, c: next((v for v in df[c].astype(str) if v and v != "nan"), "") if c in df else ""

    # ---- 24 h rule (Settings → Metrics & formulas)
    h_add, h_rem = margenes_24h(cfg)
    tipo_fin = str(end["snapshot_tipo"].iloc[0]) if "snapshot_tipo" in end and len(end) else ""
    # removed: a close snapshot keeps the tickets taken out of the sprint, with the date they left
    # (salio_sprint). Left within the last h_rem hours -> still in the close (carry over); else removed.
    salio_fin = texto("salio_sprint_fin")
    fuera = d["en_cierre"] & (salio_fin != "") & (tipo_fin != "inicio")
    t_fin = fecha(pd.Series([primero(end, "snapshot_ts")])).iloc[0]
    antes = (t_fin - fecha(salio_fin)).dt.total_seconds() / 3600
    dentro = fuera & (tipo_fin == "cierre") & (h_rem > 0) & (antes <= h_rem)
    d["en_cierre"] = d["en_cierre"] & ~(fuera & ~dentro)
    # added: entered within the first h_add hours after the sprint started in Jira -> committed
    t0 = fecha(pd.Series([primero(end, "sprint_inicio") or primero(start, "sprint_inicio")
                          or primero(start, "snapshot_ts")])).iloc[0]
    horas = (fecha(texto("entro_sprint_fin")) - t0).dt.total_seconds() / 3600
    d["horas_tras_inicio"] = horas.round(1).where(d["en_cierre"] & ~d["en_inicio"])  # added tickets only
    temprano = d["en_cierre"] & ~d["en_inicio"] & (h_add > 0) & (d["horas_tras_inicio"] <= h_add)
    d["en_inicio"] = d["en_inicio"] | temprano
    for c, v in (("categoria_ini", "To Do"), ("status_ini", "")):  # not in the start snapshot: assume not started
        if c in d:
            d[c] = d[c].where(~temprano, v)
    # the rest of their start columns come from the close row: without them their previous sprints
    # (carry-in), component, assignee... would be NaN
    for c in ("sprints", "num_sprints", "assignee", "reporter", "componente", "summary", "issue_type",
              "priority", "labels"):
        if f"{c}_ini" in d and f"{c}_fin" in d:
            d[f"{c}_ini"] = d[f"{c}_ini"].where(~temprano, d[f"{c}_fin"])
    d["regla_24h"] = ""
    d.loc[temprano, "regla_24h"] = "added → committed (entered " + d["horas_tras_inicio"].astype(str) + " h after start)"
    d.loc[dentro, "regla_24h"] = "removed → carry over (left " + antes.round(1).astype(str) + " h before close)"
    # "current" fields: from close if present, otherwise from start
    for c in ["summary", "issue_type", "status", "categoria", "assignee", "reporter", "componente",
              "num_sprints", "priority", "labels"]:
        if f"{c}_fin" in d:  # very old snapshots may lack a column
            d[c] = d[f"{c}_fin"].where(d["en_cierre"], d[f"{c}_ini"])
        else:
            d[c] = ""
    d["bloqueado_ini"] = d["bloqueado_ini"].fillna(False).astype(bool)
    d["bloqueado_fin"] = d["bloqueado_fin"].fillna(False).astype(bool)

    # when the ticket entered / left the sprint (Jira history; empty in snapshots without it).
    # Entered: from the close snapshot if it is there (added tickets), else from the start one.
    # Left: from the close snapshot (tickets taken out of the sprint), else from the start one (rebuilt).
    entro_fin = texto("entro_sprint_fin")
    d["entro_sprint"] = entro_fin.where(entro_fin != "", texto("entro_sprint_ini"))
    salio = salio_fin.where(salio_fin != "", texto("salio_sprint_ini"))
    d["salio_sprint"] = salio.where(~d["en_cierre"] | dentro, "")
    # transitions (Jira history): from the close snapshot if the ticket is there, else from the start one
    for c in ("entro_rfa", "rfa_a_done", "historial_estados", "historial_bloqueo", "comentarios_sprint"):
        d[c] = texto(f"{c}_fin").where(d["en_cierre"], texto(f"{c}_ini"))
    d.attrs["t0"], d.attrs["t_fin"] = t0, t_fin  # sprint start / close moment, for the transitions chart

    cat_fin = d["categoria_fin"].fillna("")
    d["f_committed"] = d["en_inicio"]
    d["f_added"] = d["en_cierre"] & ~d["en_inicio"]
    d["f_removed"] = d["en_inicio"] & ~d["en_cierre"]
    d["f_delivered"] = d["f_committed"] & d["en_cierre"] & cat_fin.isin(entregado)
    d["f_engineering_done"] = d["f_committed"] & d["en_cierre"] & cat_fin.isin(ingenieria)
    d["f_added_delivered"] = d["f_added"] & cat_fin.isin(entregado)
    d["f_carry_over"] = d["en_cierre"] & ~cat_fin.isin(entregado)
    d["f_carry_over_committed"] = d["f_carry_over"] & d["f_committed"]
    d["f_blocked"] = d["en_cierre"] & d["bloqueado_fin"]
    d["f_blocked_start"] = d["en_inicio"] & d["bloqueado_ini"]
    d["f_verifying"] = d["en_cierre"] & (cat_fin == CAT_VERIFYING)
    d["f_verifying_start"] = d["en_inicio"] & (d["categoria_ini"].fillna("") == CAT_VERIFYING)
    d["f_total_end"] = d["en_cierre"]
    # previous sprints counted by normalized name: "QA - PI34.1" and "PI34.1 Automation" are one sprint
    # every Jira sprint the snapshots cover is this sprint, not a previous one
    actual = sprints_actuales(start, end, cfg)
    d["previos_ini"] = _num_previos(d, "ini", actual, cfg)
    d["previos_fin"] = _num_previos(d, "fin", actual, cfg)
    d["sprints_carried"] = 1 + d["previos_fin"].where(d["en_cierre"], d["previos_ini"])
    d["f_carry_in"] = d["en_inicio"] & (d["previos_ini"] > 0)

    def resultado(r):
        if r["f_removed"]:
            return "Removed from sprint"
        if r["f_delivered"]:
            return "Delivered"
        if r["f_added_delivered"]:
            return "Added and delivered"
        if r["f_added"]:
            return "Added - pending"
        return "Carry over"
    d["resultado"] = d.apply(resultado, axis=1)

    # one segment per ticket -> the parts add up exactly to the total (stacked chart).
    # Segment = category at close; a flagged ticket that is not delivered / in engineering is Blocked;
    # categories added in the settings (e.g. Code Review) count as In Progress.
    def segmento(r):
        if not r["en_cierre"]:
            return SEG_REMOVIDO
        cat = r["categoria_fin"]
        if cat in (SEG_DONE, SEG_RFA, SEG_VERIFYING) or cat in entregado or cat in ingenieria:
            return cat if cat in SEGMENTOS else SEG_EN_PROGRESO
        if r["bloqueado_fin"] or cat == SEG_BLOQUEADO:
            return SEG_BLOQUEADO
        return SEG_SIN_INICIAR if cat == SEG_SIN_INICIAR else SEG_EN_PROGRESO
    d["segmento"] = d.apply(segmento, axis=1)
    return d


def variables(d: pd.DataFrame, cfg: dict) -> dict:
    """Number of tickets for each variable. `x_n` is kept as an alias of `x`."""
    out = {}
    for v in VARIABLES:
        out[v] = out[f"{v}_n"] = int(d[f"f_{v}"].sum())
    return out


def eval_all(vars_: dict, cfg: dict) -> list[dict]:
    res = []
    for f in cfg.get("formulas", []) or []:
        try:
            val, err = eval_formula(f["expresion"], vars_), ""
        except Exception as e:  # malformed formula -> show the error instead of crashing
            val, err = None, str(e)
        res.append({"clave": f.get("clave"), "nombre": f.get("nombre", f.get("clave")),
                    "valor": val, "texto": format_value(val, f.get("formato", "num")),
                    "formato": f.get("formato", "num"), "error": err})
    return res


# ----------------------------------------------------------------- report
def build_report(start: pd.DataFrame, end: pd.DataFrame | None, cfg: dict,
                 notes: pd.DataFrame | None = None) -> dict:
    # Without a close or mid-sprint snapshot only the commitment is known: anything that depends
    # on the outcome (delivered, carry over, Say/Do...) stays empty instead of "everything is carry over".
    sin_cierre = end is None or end.empty
    if sin_cierre:
        end = start
    d = compare(start, end, cfg)
    vars_ = variables(d, cfg)
    formulas = eval_all(vars_, cfg)
    if sin_cierre:
        for f in formulas:
            f.update(valor=None, texto="—", error="")
        d["resultado"] = "In progress (no close yet)"
    fx = {f["clave"]: f["valor"] for f in formulas}
    orden = cfg.get("orden_categorias", list(MOTIVOS) + ["Done"])

    # --- page 1: composition of committed and added scope
    composicion = pd.DataFrame(
        [{"grupo": g, "segmento": sg, "tickets": int(((d["segmento"] == sg) & d[mask]).sum())}
         for g, mask in ((GRP_COMMITTED, "f_committed"), (GRP_ADDED, "f_added")) for sg in SEGMENTOS])

    # --- page 2: transitions by day (any -> Ready for Acceptance, Ready for Acceptance -> Done)
    transiciones, trans_res = transiciones_por_dia(d) if not sin_cierre else (pd.DataFrame(), {})
    # --- pages 4 and 5: blocked / in verifying at the end of each working day
    por_dia = por_dia_bloqueo_verifying(d) if not sin_cierre else {}
    d.attrs.clear()  # internal dates only for the line above (Streamlit cannot show tables with them)

    # --- page 2: breakdown by status
    def agg(mask_col, df_mask):
        return d[df_mask].groupby("categoria_" + mask_col).agg(tickets=("key", "count"))
    ini = agg("ini", d["en_inicio"]).add_suffix("_start")
    fin = agg("fin", d["en_cierre"]).add_suffix("_end")
    status = pd.concat([ini, fin], axis=1).reindex(
        orden + [c for c in set(ini.index) | set(fin.index) if c not in orden]).fillna(0)
    status.index.name = "category"
    status = status.reset_index()
    for c in ["tickets_start", "tickets_end"]:
        status[c] = status[c].astype(int)
    tot = status["tickets_end"].sum()
    status["pct_tickets_end"] = status["tickets_end"] / tot if tot else 0.0

    # --- page 3: breakdown by component
    comp_rows = []
    comps = list(cfg.get("componentes", {}).get("valores", []))
    otros = sorted(set(d["componente"].dropna()) - set(comps))
    for c in comps + otros:
        sub = d[d["componente"] == c]
        if sub.empty and c not in comps:
            continue
        v = variables(sub, cfg)
        fx_c = {f["clave"]: f["valor"] for f in eval_all(v, cfg)}
        comp_rows.append({
            "component": c,
            "committed_tickets": v["committed"],
            "delivered_tickets": v["delivered"],
            "engineering_done_tickets": v["engineering_done"],
            "say_do": fx_c.get("say_do_ratio"),
            "engineering_ratio": fx_c.get("engineering_delivery_ratio"),
            "carry_over_tickets": v["carry_over"],
            "added_tickets": v["added"],
            "blocked_tickets": v["blocked_n"],
        })
    componentes = pd.DataFrame(comp_rows)
    if not uses_components(cfg):  # team without components: no page 3 and no Component columns
        componentes = pd.DataFrame()
    if sin_cierre and len(componentes):
        componentes = componentes[["component", "committed_tickets", "blocked_tickets"]]

    # --- page 4: blockers
    b = d[d["f_blocked"]].copy()
    if notes is not None and len(notes):
        n = notes.set_index("key")
        for col in ["razon_bloqueo", "equipo_responsable", "eta", "proxima_accion"]:
            nota = b["key"].map(n[col]) if col in n.columns else None
            if nota is not None:
                b[f"{col}_fin"] = nota.where(nota.fillna("") != "", b[f"{col}_fin"])
    def texto(col):  # older snapshots lack some columns
        return b[col].fillna("").astype(str) if col in b else pd.Series("", index=b.index)
    blockers = pd.DataFrame({
        "Ticket": b["key"], "Summary": b["summary"], "Assignee": b["assignee"],
        "Reporter": b["reporter"].fillna(""), "Component": b["componente"], "Status": b["status"],
        "Blocked since": b["bloqueado_desde_fin"].fillna("").astype(str).str[:10],
        "Days blocked": pd.to_numeric(b["dias_bloqueado_fin"], errors="coerce").astype("Int64"),
        "Last comment": texto("ultimo_comentario_fin"),
        "Last comment date": texto("fecha_ultimo_comentario_fin").str[:10],
        "Reason": b["razon_bloqueo_fin"].fillna(""), "Owning team": b["equipo_responsable_fin"].fillna(""),
        "ETA": b["eta_fin"].fillna(""), "Next action": b["proxima_accion_fin"].fillna(""),
    }).sort_values("Days blocked", ascending=False, na_position="last").reset_index(drop=True)

    # --- page 5: verifying (tickets in verification / QA at close)
    v = d[d["f_verifying"]]
    def texto_v(col):  # snapshots older than this page lack some columns
        return v[col].fillna("").astype(str) if col in v else pd.Series("", index=v.index)
    verifying = pd.DataFrame({
        "Ticket": v["key"], "Summary": v["summary"], "Assignee": v["assignee"],
        "Reporter": v["reporter"].fillna(""), "Component": v["componente"], "Status": v["status"],
        "Origin": v["f_committed"].map({True: "Committed", False: "Added during sprint"}),
        "Blocked": v["bloqueado_fin"].map({True: "Yes", False: ""}),
        "Verifying since": texto_v("verificando_desde_fin").str[:10],
        "Days in verifying": pd.to_numeric(v["dias_verificando_fin"], errors="coerce").astype("Int64")
        if "dias_verificando_fin" in v else pd.Series(pd.NA, index=v.index, dtype="Int64"),
        "Last comment": texto_v("ultimo_comentario_fin"),
        "Last comment date": texto_v("fecha_ultimo_comentario_fin").str[:10],
    }).sort_values("Days in verifying", ascending=False, na_position="last").reset_index(drop=True)

    # --- page 6: carry over
    co = d[d["f_carry_over"]].copy()
    co["motivo"] = co.apply(lambda r: "Blocked" if r["bloqueado_fin"]
                            else MOTIVOS.get(r["categoria_fin"], r["categoria_fin"]), axis=1)
    co["origen"] = co["f_committed"].map({True: "Committed", False: "Added during sprint"})
    carry = pd.DataFrame({
        "Ticket": co["key"], "Summary": co["summary"], "Type": co["issue_type"],
        "Component": co["componente"], "Status": co["status"], "Category": co["categoria_fin"],
        "Reason": co["motivo"], "Origin": co["origen"], "Owner": co["assignee"],
        "Sprints carried": co["sprints_carried"].astype(int),
    }).sort_values(["Sprints carried", "Ticket"], ascending=[False, True]).reset_index(drop=True)
    if sin_cierre:
        carry = carry.iloc[0:0]

    sprint_actual = normaliza_sprint(start["sprint"].iloc[0], cfg) if "sprint" in start and len(start) else ""

    # --- carried-in: committed tickets that were already in previous sprints
    actuales = sprints_actuales(start, None if sin_cierre else end, cfg)
    def anteriores(txt):
        return " → ".join(sprints_previos(txt, actuales, cfg))
    ci = d[d["f_carry_in"]]
    carry_in = pd.DataFrame({
        "Ticket": ci["key"], "Summary": ci["summary"], "Assignee": ci["assignee_ini"].fillna(""),
        "Reporter": ci["reporter_ini"].fillna("") if "reporter_ini" in ci else "",
        "Component": ci["componente_ini"], "Status at start": ci["status_ini"],
        "Sprints carried": (1 + ci["previos_ini"]).astype(int),
        "Previous sprints": (ci["sprints_ini"] if "sprints_ini" in ci else pd.Series("", index=ci.index))
        .map(anteriores),
        "Blocked at start": ci["bloqueado_ini"].map({True: "Yes", False: ""}),
    }).sort_values(["Sprints carried", "Ticket"], ascending=[False, True]).reset_index(drop=True)

    summary = {
        "sin_cierre": sin_cierre,
        "sprint": sprint_actual,
        # 24 h rule: hours used and how many tickets it moved
        "horas_added": margenes_24h(cfg)[0], "horas_removed": margenes_24h(cfg)[1],
        "regla_added": int(d["regla_24h"].str.startswith("added").sum()) if not sin_cierre else 0,
        "regla_removed": int(d["regla_24h"].str.startswith("removed").sum()) if not sin_cierre else 0,
        "inicio_ts": str(start["snapshot_ts"].iloc[0]) if "snapshot_ts" in start and len(start) else "",
        "cierre_ts": str(end["snapshot_ts"].iloc[0]) if "snapshot_ts" in end and len(end) else "",
        "cierre_tipo": str(end["snapshot_tipo"].iloc[0]) if "snapshot_tipo" in end and len(end) else "",
        # Jira sprints each snapshot covers (shown in the report header)
        "sprints_jira_inicio": sprints_incluidos(start),
        "sprints_jira_cierre": [] if sin_cierre else sprints_incluidos(end),
        **vars_,
        "say_do_ratio": fx.get("say_do_ratio"),
        "engineering_delivery_ratio": fx.get("engineering_delivery_ratio"),
    }
    if not uses_components(cfg):
        blockers, verifying, carry, carry_in = (x.drop(columns="Component") for x in (blockers, verifying, carry, carry_in))
        d = d.drop(columns="componente", errors="ignore")
    return {"summary": summary, "formulas": formulas, "detalle": d, "composicion": composicion, "estados": status,
            "componentes": componentes, "blockers": blockers, "verifying": verifying,
            "carry_over": carry,
            "carry_in": carry_in, "transiciones": transiciones, "transiciones_resumen": trans_res,
            "por_dia": por_dia}


# ------------------------------------------------------------------ history
def history(cfg: dict, list_df: pd.DataFrame, loader) -> pd.DataFrame:
    """One row per sprint using the oldest start and the latest close snapshot."""
    rows = []
    if list_df is None or list_df.empty:
        return pd.DataFrame()
    for sprint, g in list_df.groupby("sprint"):
        ini, fin = opciones_sprint(g)
        fin = fin[fin["tipo"] == "cierre"]
        if ini.empty or fin.empty:
            continue
        rep = build_report(loader(ini["archivo"].iloc[0]), loader(fin["archivo"].iloc[0]), cfg)
        s = rep["summary"]
        row = {"sprint": sprint, "start": s["inicio_ts"], "end": s["cierre_ts"],
               "start_source": ini["fuente"].iloc[0] if "fuente" in ini else "snapshot",
               "end_source": fin["fuente"].iloc[0] if "fuente" in fin else "snapshot"}
        row.update({v: s[v] for v in ["committed", "delivered", "engineering_done", "carry_over",
                                      "carry_over_committed", "added", "removed", "blocked"]})
        row.update({f["clave"]: f["valor"] for f in rep["formulas"]})
        rows.append(row)
    return pd.DataFrame(rows).sort_values("start") if rows else pd.DataFrame()
