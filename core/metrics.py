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

Todo se mide en número de tickets.
"""
from __future__ import annotations

import ast
import operator as op

import pandas as pd

from .config import normaliza_sprint

VARIABLES = ["committed", "delivered", "engineering_done", "carry_over", "carry_over_committed",
             "added", "added_delivered", "removed", "blocked", "blocked_start", "total_end", "carry_in"]

# Segmentos de la gráfica "Compromiso vs resultado" (en este orden, de más a menos avanzado).
SEG_ENTREGADO = "Entregado"
SEG_INGENIERIA = "En verificación / aceptación"   # categorias_ingenieria que no son Done
SEG_EN_PROGRESO = "En progreso"
SEG_SIN_INICIAR = "Sin iniciar"
SEG_BLOQUEADO = "Bloqueado"
SEG_REMOVIDO = "Removido del sprint"
SEGMENTOS = [SEG_ENTREGADO, SEG_INGENIERIA, SEG_EN_PROGRESO, SEG_SIN_INICIAR, SEG_BLOQUEADO, SEG_REMOVIDO]
# avance = un solo azul de oscuro (más avanzado) a claro; bloqueado = rojo de alerta; removido = gris.
# (color de relleno, color del número dentro del bloque)
SEG_COLORES = {
    SEG_ENTREGADO: ("#184f95", "#ffffff"),
    SEG_INGENIERIA: ("#2a78d6", "#ffffff"),
    SEG_EN_PROGRESO: ("#5598e7", "#0b0b0b"),
    SEG_SIN_INICIAR: ("#86b6ef", "#0b0b0b"),
    SEG_BLOQUEADO: ("#d03b3b", "#ffffff"),
    SEG_REMOVIDO: ("#a3a29c", "#0b0b0b"),
}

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
    cols = ["key", "summary", "issue_type", "status", "categoria", "assignee", "reporter", "sprints",
            "componente", "num_sprints", "bloqueado", "bloqueado_desde", "dias_bloqueado",
            "ultimo_comentario", "fecha_ultimo_comentario", "razon_bloqueo", "equipo_responsable", "eta", "proxima_accion", "labels", "priority"]
    s = s[[c for c in cols if c in s.columns]].add_suffix("_ini").rename(columns={"key_ini": "key"})
    e = e[[c for c in cols if c in e.columns]].add_suffix("_fin").rename(columns={"key_fin": "key"})
    d = s.merge(e, on="key", how="outer", indicator=True)

    d["en_inicio"] = d["_merge"].isin(["both", "left_only"])
    d["en_cierre"] = d["_merge"].isin(["both", "right_only"])
    d = d.drop(columns="_merge")
    # campos "actuales": del cierre si existe, si no del inicio
    for c in ["summary", "issue_type", "status", "categoria", "assignee", "reporter", "componente",
              "num_sprints", "priority", "labels"]:
        if f"{c}_fin" in d:  # snapshots muy viejos pueden no traer alguna columna
            d[c] = d[f"{c}_fin"].where(d["en_cierre"], d[f"{c}_ini"])
        else:
            d[c] = ""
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

    # un solo segmento por ticket -> las partes suman exacto el total (gráfica apilada)
    def segmento(r):
        if not r["en_cierre"]:
            return SEG_REMOVIDO
        cat = r["categoria_fin"]
        if cat in entregado:
            return SEG_ENTREGADO
        if cat in ingenieria:
            return SEG_INGENIERIA
        if r["bloqueado_fin"]:
            return SEG_BLOQUEADO
        return SEG_SIN_INICIAR if cat == "To Do" else SEG_EN_PROGRESO
    d["segmento"] = d.apply(segmento, axis=1)
    return d


def variables(d: pd.DataFrame, cfg: dict) -> dict:
    """Número de tickets de cada variable. `x_n` se conserva como alias de `x`."""
    out = {}
    for v in VARIABLES:
        out[v] = out[f"{v}_n"] = int(d[f"f_{v}"].sum())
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
    # Sin cierre ni intermedio sólo se conoce el compromiso: lo que depende del resultado
    # (delivered, carry over, Say/Do...) queda vacío en lugar de mostrar "todo es carry over".
    sin_cierre = end is None or end.empty
    if sin_cierre:
        end = start
    d = compare(start, end, cfg)
    vars_ = variables(d, cfg)
    formulas = eval_all(vars_, cfg)
    if sin_cierre:
        for f in formulas:
            f.update(valor=None, texto="—", error="")
        d["resultado"] = "En curso (sin cierre)"
    fx = {f["clave"]: f["valor"] for f in formulas}
    orden = cfg.get("orden_categorias", list(MOTIVOS) + ["Done"])

    # --- página 1: composición de lo comprometido y lo agregado
    composicion = pd.DataFrame(
        [{"grupo": g, "segmento": sg, "tickets": int(((d["segmento"] == sg) & d[mask]).sum())}
         for g, mask in (("Comprometido", "f_committed"), ("Agregado", "f_added")) for sg in SEGMENTOS])

    # --- página 2: breakdown por estado
    def agg(mask_col, df_mask):
        return d[df_mask].groupby("categoria_" + mask_col).agg(tickets=("key", "count"))
    ini = agg("ini", d["en_inicio"]).add_suffix("_inicio")
    fin = agg("fin", d["en_cierre"]).add_suffix("_cierre")
    status = pd.concat([ini, fin], axis=1).reindex(
        orden + [c for c in set(ini.index) | set(fin.index) if c not in orden]).fillna(0)
    status.index.name = "categoria"
    status = status.reset_index()
    for c in ["tickets_inicio", "tickets_cierre"]:
        status[c] = status[c].astype(int)
    tot = status["tickets_cierre"].sum()
    status["pct_tickets_cierre"] = status["tickets_cierre"] / tot if tot else 0.0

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
    if sin_cierre and len(componentes):
        componentes = componentes[["componente", "committed_tickets", "blocked_tickets"]]

    # --- página 4: blockers
    b = d[d["f_blocked"]].copy()
    if notes is not None and len(notes):
        n = notes.set_index("key")
        for col in ["razon_bloqueo", "equipo_responsable", "eta", "proxima_accion"]:
            nota = b["key"].map(n[col]) if col in n.columns else None
            if nota is not None:
                b[f"{col}_fin"] = nota.where(nota.fillna("") != "", b[f"{col}_fin"])
    def texto(col):  # snapshots viejos no traen algunas columnas
        return b[col].fillna("").astype(str) if col in b else pd.Series("", index=b.index)
    blockers = pd.DataFrame({
        "Ticket": b["key"], "Resumen": b["summary"], "Assignee": b["assignee"],
        "Reporter": b["reporter"].fillna(""), "Component": b["componente"], "Estado": b["status"],
        "Fecha de bloqueo": b["bloqueado_desde_fin"].fillna("").astype(str).str[:10],
        "Días bloqueado": pd.to_numeric(b["dias_bloqueado_fin"], errors="coerce").astype("Int64"),
        "Último comentario": texto("ultimo_comentario_fin"),
        "Fecha último comentario": texto("fecha_ultimo_comentario_fin").str[:10],
        "Razón": b["razon_bloqueo_fin"].fillna(""), "Equipo Responsable": b["equipo_responsable_fin"].fillna(""),
        "ETA": b["eta_fin"].fillna(""), "Próxima acción": b["proxima_accion_fin"].fillna(""),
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
        "Sprints arrastrado": pd.to_numeric(co["num_sprints"], errors="coerce").fillna(1).astype(int),
    }).sort_values(["Sprints arrastrado", "Ticket"], ascending=[False, True]).reset_index(drop=True)
    if sin_cierre:
        carry = carry.iloc[0:0]

    sprint_actual = normaliza_sprint(start["sprint"].iloc[0], cfg) if "sprint" in start and len(start) else ""

    # --- carry over traído: tickets del compromiso que ya estuvieron en sprints anteriores
    def anteriores(txt):
        vistos = []
        for x in str(txt or "").split(";"):
            n = normaliza_sprint(x, cfg)
            if n and n != sprint_actual and n not in vistos:
                vistos.append(n)
        return " → ".join(vistos)
    ci = d[d["f_carry_in"]]
    carry_in = pd.DataFrame({
        "Ticket": ci["key"], "Resumen": ci["summary"], "Assignee": ci["assignee_ini"].fillna(""),
        "Reporter": ci["reporter_ini"].fillna("") if "reporter_ini" in ci else "",
        "Component": ci["componente_ini"], "Estado al inicio": ci["status_ini"],
        "Sprints arrastrado": pd.to_numeric(ci["num_sprints_ini"], errors="coerce").fillna(1).astype(int),
        "Sprints anteriores": (ci["sprints_ini"] if "sprints_ini" in ci else pd.Series("", index=ci.index))
        .map(anteriores),
        "Bloqueado al inicio": ci["bloqueado_ini"].map({True: "Sí", False: ""}),
    }).sort_values(["Sprints arrastrado", "Ticket"], ascending=[False, True]).reset_index(drop=True)

    summary = {
        "sin_cierre": sin_cierre,
        "sprint": sprint_actual,
        "inicio_ts": str(start["snapshot_ts"].iloc[0]) if "snapshot_ts" in start and len(start) else "",
        "cierre_ts": str(end["snapshot_ts"].iloc[0]) if "snapshot_ts" in end and len(end) else "",
        "cierre_tipo": str(end["snapshot_tipo"].iloc[0]) if "snapshot_tipo" in end and len(end) else "",
        **vars_,
        "say_do_ratio": fx.get("say_do_ratio"),
        "engineering_delivery_ratio": fx.get("engineering_delivery_ratio"),
    }
    return {"summary": summary, "formulas": formulas, "detalle": d, "composicion": composicion, "estados": status,
            "flujo": flujo, "componentes": componentes, "blockers": blockers, "carry_over": carry,
            "carry_in": carry_in}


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
                                      "carry_over_committed", "added", "removed", "blocked"]})
        row.update({f["clave"]: f["valor"] for f in rep["formulas"]})
        rows.append(row)
    return pd.DataFrame(rows).sort_values("inicio") if rows else pd.DataFrame()
