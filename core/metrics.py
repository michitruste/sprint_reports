"""Cálculo de métricas del sprint comparando snapshot de inicio vs cierre.

Definiciones (todas configurables en config.yaml -> metricas / formulas):
  committed            tickets presentes en el snapshot de INICIO (el compromiso)
  delivered            committed que al CIERRE están en categorias_entregado (Done)
  engineering_done     committed que al CIERRE están en categorias_ingenieria
                       (Done + Ready for Acceptance + Verifying por defecto)
  added                tickets que están al cierre pero no al inicio (scope agregado)
  added_delivered      added que terminaron en categorias_entregado
  removed              tickets que estaban al inicio y ya no al cierre
  carry_over           todo lo que está al cierre y NO está entregado (pasa al siguiente sprint)
  carry_over_committed sólo la parte comprometida de carry_over
  blocked              bloqueados al cierre;  blocked_start = bloqueados al inicio
  total_end            todo lo que está al cierre
  carry_in             tickets del inicio que ya venían de sprints anteriores

Puntos: lo comprometido se mide con los puntos del INICIO (para que re-estimar
a mitad del sprint no infle el Say/Do); lo agregado / carry over con los del CIERRE.
"""
from __future__ import annotations

import ast
import operator as op

import pandas as pd

VARIABLES = ["committed", "delivered", "engineering_done", "carry_over", "carry_over_committed",
             "added", "added_delivered", "removed", "blocked", "blocked_start", "total_end", "carry_in"]

MOTIVOS = {
    "To Do": "No iniciado",
    "In Progress": "En desarrollo",
    "Verifying": "En verificación (QA)",
    "Ready for Acceptance": "Pendiente de aceptación",
    "Blocked": "Bloqueado",
}


# ------------------------------------------------------- evaluador seguro
_OPS = {ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv,
        ast.Pow: op.pow, ast.USub: op.neg, ast.UAdd: op.pos}
_FUNCS = {"min": min, "max": max, "abs": abs, "round": round}


def eval_formula(expr: str, variables: dict):
    """Evalúa una expresión aritmética con variables. Devuelve None si divide entre 0."""
    def _ev(n):
        if isinstance(n, ast.Expression):
            return _ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in variables:
                raise ValueError(f"Variable desconocida: {n.id}")
            return variables[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](_ev(n.left), _ev(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](_ev(n.operand))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS:
            return _FUNCS[n.func.id](*[_ev(a) for a in n.args])
        raise ValueError("Expresión no permitida (sólo + - * / ** y min/max/abs/round)")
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


# ------------------------------------------------------------- comparación
def _filtra(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    excl = {t.lower() for t in cfg.get("metricas", {}).get("tipos_excluidos", [])}
    return df[~df["issue_type"].str.lower().isin(excl)].copy()


def compare(start: pd.DataFrame, end: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Une inicio y cierre por ticket y marca cada bandera."""
    m = cfg.get("metricas", {})
    entregado = set(m.get("categorias_entregado", ["Done"]))
    ingenieria = set(m.get("categorias_ingenieria", ["Done"]))

    s = _filtra(start, cfg)
    e = _filtra(end, cfg)
    cols = ["key", "summary", "issue_type", "status", "categoria", "assignee", "story_points",
            "componente", "num_sprints", "bloqueado", "bloqueado_desde", "dias_bloqueado",
            "razon_bloqueo", "equipo_responsable", "eta", "proxima_accion", "labels", "priority"]
    s = s[[c for c in cols if c in s.columns]].add_suffix("_ini").rename(columns={"key_ini": "key"})
    e = e[[c for c in cols if c in e.columns]].add_suffix("_fin").rename(columns={"key_fin": "key"})
    d = s.merge(e, on="key", how="outer", indicator=True)

    d["en_inicio"] = d["_merge"].isin(["both", "left_only"])
    d["en_cierre"] = d["_merge"].isin(["both", "right_only"])
    d = d.drop(columns="_merge")
    # campos "actuales": del cierre si existe, si no del inicio
    for c in ["summary", "issue_type", "status", "categoria", "assignee", "componente",
              "num_sprints", "priority", "labels"]:
        d[c] = d[f"{c}_fin"].where(d["en_cierre"], d[f"{c}_ini"])
    d["pts_ini"] = pd.to_numeric(d["story_points_ini"], errors="coerce").fillna(0.0)
    d["pts_fin"] = pd.to_numeric(d["story_points_fin"], errors="coerce").fillna(0.0)
    d["bloqueado_ini"] = d["bloqueado_ini"].fillna(False).astype(bool)
    d["bloqueado_fin"] = d["bloqueado_fin"].fillna(False).astype(bool)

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
    d["f_total_end"] = d["en_cierre"]
    d["f_carry_in"] = d["en_inicio"] & (pd.to_numeric(d["num_sprints_ini"], errors="coerce").fillna(0) > 1)

    def resultado(r):
        if r["f_removed"]:
            return "Removido del sprint"
        if r["f_delivered"]:
            return "Entregado"
        if r["f_added_delivered"]:
            return "Agregado y entregado"
        if r["f_added"]:
            return "Agregado - pendiente"
        return "Carry over"
    d["resultado"] = d.apply(resultado, axis=1)
    return d


def _pts_col(var: str) -> str:
    """Qué columna de puntos usa cada variable."""
    return "pts_ini" if var in ("committed", "delivered", "engineering_done", "removed",
                                 "blocked_start", "carry_in") else "pts_fin"


def variables(d: pd.DataFrame, cfg: dict) -> dict:
    unidad = cfg.get("metricas", {}).get("unidad", "puntos")
    out = {}
    for v in VARIABLES:
        mask = d[f"f_{v}"]
        out[f"{v}_n"] = int(mask.sum())
        out[f"{v}_pts"] = float(d.loc[mask, _pts_col(v)].sum())
        out[v] = out[f"{v}_pts"] if unidad == "puntos" else out[f"{v}_n"]
    return out


def eval_all(vars_: dict, cfg: dict) -> list[dict]:
    res = []
    for f in cfg.get("formulas", []) or []:
        try:
            val, err = eval_formula(f["expresion"], vars_), ""
        except Exception as e:  # fórmula mal escrita -> se muestra el error, no truena la app
            val, err = None, str(e)
        res.append({"clave": f.get("clave"), "nombre": f.get("nombre", f.get("clave")),
                    "valor": val, "texto": format_value(val, f.get("formato", "num")),
                    "formato": f.get("formato", "num"), "error": err})
    return res


# ----------------------------------------------------------------- reporte
def build_report(start: pd.DataFrame, end: pd.DataFrame | None, cfg: dict,
                 notes: pd.DataFrame | None = None) -> dict:
    if end is None or end.empty:
        end = start
    d = compare(start, end, cfg)
    vars_ = variables(d, cfg)
    formulas = eval_all(vars_, cfg)
    fx = {f["clave"]: f["valor"] for f in formulas}
    orden = cfg.get("orden_categorias", list(MOTIVOS) + ["Done"])

    # --- página 2: breakdown por estado
    def agg(mask_col, pts_col, df_mask):
        g = d[df_mask].groupby("categoria_" + mask_col).agg(
            tickets=("key", "count"), puntos=(pts_col, "sum"))
        return g
    ini = agg("ini", "pts_ini", d["en_inicio"]).add_suffix("_inicio")
    fin = agg("fin", "pts_fin", d["en_cierre"]).add_suffix("_cierre")
    status = pd.concat([ini, fin], axis=1).reindex(
        orden + [c for c in set(ini.index) | set(fin.index) if c not in orden]).fillna(0)
    status.index.name = "categoria"
    status = status.reset_index()
    tot = status["puntos_cierre"].sum()
    status["pct_puntos_cierre"] = status["puntos_cierre"] / tot if tot else 0.0
    for c in ["tickets_inicio", "tickets_cierre"]:
        status[c] = status[c].astype(int)

    flujo = pd.crosstab(d.loc[d["f_committed"], "categoria_ini"],
                        d.loc[d["f_committed"], "categoria_fin"].fillna("(removido)"))
    _ord = lambda idx: [c for c in orden if c in idx] + [c for c in idx if c not in orden]
    flujo = flujo.reindex(index=_ord(list(flujo.index)), columns=_ord(list(flujo.columns)))

    # --- página 3: breakdown por componente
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
            "componente": c,
            "committed_tickets": v["committed_n"], "committed_pts": v["committed_pts"],
            "delivered_tickets": v["delivered_n"], "delivered_pts": v["delivered_pts"],
            "engineering_done_pts": v["engineering_done_pts"],
            "say_do": fx_c.get("say_do_ratio"),
            "engineering_ratio": fx_c.get("engineering_delivery_ratio"),
            "carry_over_tickets": v["carry_over_n"], "carry_over_pts": v["carry_over_pts"],
            "added_tickets": v["added_n"], "added_pts": v["added_pts"],
            "blocked_tickets": v["blocked_n"],
        })
    componentes = pd.DataFrame(comp_rows)

    # --- página 4: blockers
    b = d[d["f_blocked"]].copy()
    if notes is not None and len(notes):
        n = notes.set_index("key")
        for col in ["razon_bloqueo", "equipo_responsable", "eta", "proxima_accion"]:
            nota = b["key"].map(n[col]) if col in n.columns else None
            if nota is not None:
                b[f"{col}_fin"] = nota.where(nota.fillna("") != "", b[f"{col}_fin"])
    blockers = pd.DataFrame({
        "Ticket": b["key"], "Resumen": b["summary"], "Owner": b["assignee"],
        "Component": b["componente"], "Estado": b["status"],
        "Fecha de bloqueo": b["bloqueado_desde_fin"].fillna("").astype(str).str[:10],
        "Días bloqueado": pd.to_numeric(b["dias_bloqueado_fin"], errors="coerce").astype("Int64"),
        "Razón": b["razon_bloqueo_fin"].fillna(""), "Equipo Responsable": b["equipo_responsable_fin"].fillna(""),
        "ETA": b["eta_fin"].fillna(""), "Próxima acción": b["proxima_accion_fin"].fillna(""),
        "Puntos": b["pts_fin"],
    }).sort_values("Días bloqueado", ascending=False, na_position="last").reset_index(drop=True)

    # --- página 5: carry over
    co = d[d["f_carry_over"]].copy()
    co["motivo"] = co.apply(lambda r: "Bloqueado" if r["bloqueado_fin"]
                            else MOTIVOS.get(r["categoria_fin"], r["categoria_fin"]), axis=1)
    co["origen"] = co["f_committed"].map({True: "Comprometido", False: "Agregado en el sprint"})
    carry = pd.DataFrame({
        "Ticket": co["key"], "Resumen": co["summary"], "Tipo": co["issue_type"],
        "Component": co["componente"], "Estado": co["status"], "Categoría": co["categoria_fin"],
        "Motivo": co["motivo"], "Origen": co["origen"], "Owner": co["assignee"],
        "Puntos": co["pts_fin"],
        "Sprints arrastrado": pd.to_numeric(co["num_sprints"], errors="coerce").fillna(1).astype(int),
    }).sort_values(["Sprints arrastrado", "Puntos"], ascending=False).reset_index(drop=True)

    summary = {
        "sprint": str(start["sprint"].iloc[0]) if "sprint" in start and len(start) else "",
        "inicio_ts": str(start["snapshot_ts"].iloc[0]) if "snapshot_ts" in start and len(start) else "",
        "cierre_ts": str(end["snapshot_ts"].iloc[0]) if "snapshot_ts" in end and len(end) else "",
        "cierre_tipo": str(end["snapshot_tipo"].iloc[0]) if "snapshot_tipo" in end and len(end) else "",
        "unidad": cfg.get("metricas", {}).get("unidad", "puntos"),
        **vars_,
        "say_do_ratio": fx.get("say_do_ratio"),
        "engineering_delivery_ratio": fx.get("engineering_delivery_ratio"),
    }
    return {"summary": summary, "formulas": formulas, "detalle": d, "estados": status,
            "flujo": flujo, "componentes": componentes, "blockers": blockers, "carry_over": carry}


# ------------------------------------------------------------------ histórico
def history(cfg: dict, list_df: pd.DataFrame, loader) -> pd.DataFrame:
    """Una fila por sprint usando el inicio más antiguo y el cierre más reciente."""
    rows = []
    if list_df is None or list_df.empty:
        return pd.DataFrame()
    for sprint, g in list_df.groupby("sprint"):
        ini = g[g["tipo"] == "inicio"].sort_values("fecha")
        fin = g[g["tipo"] == "cierre"].sort_values("fecha")
        if ini.empty or fin.empty:
            continue
        rep = build_report(loader(ini["archivo"].iloc[0]), loader(fin["archivo"].iloc[-1]), cfg)
        s = rep["summary"]
        row = {"sprint": sprint, "inicio": s["inicio_ts"], "cierre": s["cierre_ts"]}
        row.update({v: s[v] for v in ["committed", "delivered", "engineering_done", "carry_over",
                                      "added", "removed", "blocked"]})
        row.update({f["clave"]: f["valor"] for f in rep["formulas"]})
        rows.append(row)
    return pd.DataFrame(rows).sort_values("inicio") if rows else pd.DataFrame()
