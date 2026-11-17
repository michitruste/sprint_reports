"""Sprint Report — app web (Streamlit).

Ejecutar:   streamlit run app.py --server.address 0.0.0.0 --server.port 8501
Luego desde cualquier compu de la red:  http://<IP-de-esta-compu>:8501
"""
from __future__ import annotations

import os
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yaml

from core import demo
from core.config import (build_jql, load_config, load_env, normaliza_sprint, parse_filter_id, save_config,
                         save_env, data_dir, BASE_DIR, PATRON_SPRINT_DEFAULT)
from core.export import export_powerbi, to_excel, to_html
from core.metrics import (SEG_COLORES, SEG_ENTREGADO, SEG_INGENIERIA, SEG_REMOVIDO, SEGMENTOS, VARIABLES,
                          build_report, eval_all, format_value, history)
from core.snapshots import (extract, client_from_env, list_snapshots, load_notes, load_snapshot,
                            normalize, save_notes, sprints_en_filtro, NOTAS_COLS)

SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]

st.set_page_config(page_title="Sprint Report", page_icon="📊", layout="wide")
cfg = load_config()
env = load_env()

st.markdown("""<style>
div[data-testid="stMetric"]{border:1px solid rgba(128,128,128,.25);border-radius:10px;padding:10px 14px}
div[data-testid="stMetricValue"]{font-size:1.7rem}
</style>""", unsafe_allow_html=True)

# ------------------------------------------------------------ contraseña
if env.get("APP_PASSWORD") and not st.session_state.get("auth_ok"):
    st.title("📊 Sprint Report")
    pw = st.text_input("Contraseña", type="password")
    if st.button("Entrar", type="primary"):
        if pw == env["APP_PASSWORD"]:
            st.session_state["auth_ok"] = True
            st.rerun()
        st.error("Contraseña incorrecta")
    st.stop()


# ------------------------------------------------------------- utilidades
def bar_chart(categories, series: dict, horizontal=False, height=340, unit=""):
    """Barras agrupadas con colores fijos por serie (la serie conserva su color siempre)."""
    fig = go.Figure()
    for i, (name, values) in enumerate(series.items()):
        kw = dict(y=categories, x=values, orientation="h") if horizontal else dict(x=categories, y=values)
        fig.add_bar(name=name, marker_color=SERIES[i % len(SERIES)], text=[f"{v:g}" for v in values],
                    textposition="outside", cliponaxis=False,
                    hovertemplate=f"%{{{'y' if horizontal else 'x'}}}<br>{name}: %{{{'x' if horizontal else 'y'}}}{unit}<extra></extra>",
                    **kw)
    fig.update_layout(barmode="group", height=height, margin=dict(l=10, r=30, t=30, b=10),
                      bargap=0.25, bargroupgap=0.08, showlegend=len(series) > 1,
                      legend=dict(orientation="h", y=1.12, x=0),
                      plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)")
    grid = dict(showgrid=True, gridcolor="rgba(128,128,128,.15)", zeroline=False)
    # type=category: nombres como "31.3" no se deben leer como números
    fig.update_xaxes(**(grid if horizontal else {"showgrid": False, "type": "category"}))
    fig.update_yaxes(**({"showgrid": False, "autorange": "reversed", "type": "category"} if horizontal else grid))
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def compromiso_chart(comp: pd.DataFrame, corchetes: bool = True):
    """Barra apilada: lo comprometido (y lo agregado) partido según cómo terminó cada ticket.

    Así se ve que Delivered y Engineering done son *partes* de Committed, no barras aparte.
    Corchetes: arriba Engineering done (Entregado + En verificación/aceptación),
    abajo Carry over (todo lo que sigue en el sprint sin Done).
    """
    grupos = [g for g in ("Comprometido", "Agregado") if comp.loc[comp["grupo"] == g, "tickets"].sum() > 0]
    if not grupos:
        st.info("Sin tickets.")
        return
    tot = {g: int(comp.loc[comp["grupo"] == g, "tickets"].sum()) for g in grupos}
    ylab = {g: f"{g} · {tot[g]}" for g in grupos}
    try:
        superficie = "#0e1117" if st.context.theme.type == "dark" else "#ffffff"
    except Exception:
        superficie = "#ffffff"

    fig = go.Figure()
    for sg in SEGMENTOS:
        vals = [int(comp.loc[(comp["grupo"] == g) & (comp["segmento"] == sg), "tickets"].sum()) for g in grupos]
        if not any(vals):
            continue
        fondo, tinta = SEG_COLORES[sg]
        share = [v / tot[g] if tot[g] else 0 for v, g in zip(vals, grupos)]
        fig.add_bar(
            name=sg, y=[ylab[g] for g in grupos], x=vals, orientation="h",
            marker=dict(color=fondo, line=dict(color=superficie, width=2)),
            text=[str(v) if v else "" for v in vals], textposition="inside", insidetextanchor="start",
            textfont=dict(color=tinta, size=13), customdata=[[f"{p:.0%}"] for p in share],
            hovertemplate=f"%{{y}}<br><b>{sg}</b>: %{{x}} tickets (%{{customdata[0]}})<extra></extra>")

    # corchetes sobre la barra de lo comprometido (fila 0 del eje)
    if corchetes and "Comprometido" in grupos:
        c = comp[comp["grupo"] == "Comprometido"].set_index("segmento")["tickets"]
        entregado, eng = int(c[SEG_ENTREGADO]), int(c[SEG_ENTREGADO] + c[SEG_INGENIERIA])
        carry_fin = int(tot["Comprometido"] - c[SEG_REMOVIDO])
        tinta_eje = "rgba(128,128,128,.9)"

        def corchete(x0, x1, y, dy, texto):
            if x1 <= x0:
                return
            fig.add_shape(type="path", xref="x", yref="y", line=dict(color=tinta_eje, width=1.5),
                          path=f"M {x0},{y + dy} L {x0},{y} L {x1},{y} L {x1},{y + dy}")
            fig.add_annotation(x=(x0 + x1) / 2, y=y, xref="x", yref="y", text=texto, showarrow=False,
                               yshift=11 if dy > 0 else -11, font=dict(size=12, color=tinta_eje))
        n = tot["Comprometido"]
        corchete(0, eng, -0.36, 0.08, f"Engineering done · {eng} ({eng / n:.0%})")
        corchete(entregado, carry_fin, 0.36, -0.08, f"Carry over del compromiso · {carry_fin - entregado} ({(carry_fin - entregado) / n:.0%})")

    fig.update_layout(barmode="stack", bargap=0.5 if len(grupos) > 1 else 0.6,
                      height=200 + 90 * len(grupos), margin=dict(l=10, r=20, t=30, b=10),
                      legend=dict(orientation="h", y=-0.22, yanchor="top", x=0, traceorder="normal"),
                      plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                      uniformtext=dict(minsize=11, mode="hide"))
    fig.update_xaxes(showgrid=True, gridcolor="rgba(128,128,128,.15)", zeroline=False, title_text="tickets")
    fig.update_yaxes(autorange="reversed", showgrid=False)
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def pct(v):
    return format_value(v, "pct")


def env_ok() -> bool:
    return bool(env.get("JIRA_URL") and env.get("JIRA_TOKEN"))


def guardar(c: dict, msg="Configuración guardada ✔"):
    save_config(c)
    st.success(msg)


# ------------------------------------------------------------------ sidebar
st.sidebar.title(f"📊 {cfg.get('app', {}).get('titulo', 'Sprint Report')}")
st.sidebar.caption(cfg.get("app", {}).get("equipo", ""))
seccion = st.sidebar.radio("Sección", ["📊 Reporte", "⬇️ Extracción", "⚙️ Configuración", "❓ Ayuda"],
                           label_visibility="collapsed")
st.sidebar.divider()
st.sidebar.caption(("🟢 Credenciales configuradas" if env_ok() else "🔴 Faltan credenciales")
                   + f" · Jira {cfg.get('jira', {}).get('tipo', 'cloud')}")


# ========================================================================
#  📊 REPORTE
# ========================================================================
def pagina_reporte():
    lst = list_snapshots(cfg)
    if lst.empty:
        st.title("Sprint Report")
        st.info("Todavía no hay snapshots. Ve a **⬇️ Extracción** para sacar el primero de Jira, "
                "o genera datos de ejemplo para ver cómo luce el reporte.")
        if st.button("Generar datos demo"):
            demo.generate(cfg)
            st.rerun()
        return

    # ---- selección de sprint y snapshots
    sprints = list(lst.sort_values("fecha", ascending=False)["sprint"].drop_duplicates())
    sprint = st.sidebar.selectbox("Sprint", sprints)
    g = lst[lst["sprint"] == sprint]
    ini_opts = g[g["tipo"] == "inicio"].sort_values("fecha")
    if ini_opts.empty:
        st.warning("Este sprint no tiene snapshot de **inicio**; se usará el más antiguo disponible como compromiso.")
        ini_opts = g.sort_values("fecha")
    fin_opts = g[g["tipo"].isin(["cierre", "intermedio"])].sort_values(["fecha"], ascending=False)
    fin_opts = pd.concat([fin_opts[fin_opts["tipo"] == "cierre"], fin_opts[fin_opts["tipo"] != "cierre"]])
    label = lambda r: f"{r['tipo']} · {r['fecha']} ({r['tickets']} tickets)"
    ini_lbl = {label(r): r["archivo"] for _, r in ini_opts.iterrows()}
    fin_lbl = {label(r): r["archivo"] for _, r in fin_opts.iterrows()}
    fin_lbl["— sin cierre (sólo inicio) —"] = None
    sel_ini = st.sidebar.selectbox("Snapshot de inicio", list(ini_lbl))
    sel_fin = st.sidebar.selectbox("Snapshot de cierre", list(fin_lbl))

    start = load_snapshot(ini_lbl[sel_ini])
    end = load_snapshot(fin_lbl[sel_fin]) if fin_lbl[sel_fin] else None
    notes = load_notes(cfg)
    rep = build_report(start, end, cfg, notes)
    s = rep["summary"]
    m = cfg.get("metricas", {})
    sin_cierre = s["sin_cierre"]
    intermedio = not sin_cierre and s["cierre_tipo"] == "intermedio"
    AL_CIERRE = "se calcula al cierre"

    # ---- encabezado + descargas
    c1, c2 = st.columns([3, 2])
    c1.title(f"{s['sprint']}")
    if sin_cierre:
        c1.caption(f"Inicio: {s['inicio_ts']} · Unidad: tickets")
        c1.info("Sólo hay snapshot de **inicio**: se muestra el compromiso. Delivered, carry over y Say/Do "
                "se calculan con el snapshot de **cierre** (o uno **intermedio** para ver el avance).", icon="⏳")
    else:
        c1.caption(f"Inicio: {s['inicio_ts']} · Cierre: {s['cierre_ts']} ({s['cierre_tipo']}) · Unidad: tickets")
    if intermedio:
        c1.warning("Reporte **a la fecha** (snapshot intermedio): los resultados son parciales.", icon="⏳")
    with c2:
        d1, d2, d3 = st.columns(3)
        nombre = f"sprint_report_{s['sprint']}".replace(" ", "_")
        d1.download_button("⬇️ HTML", to_html(rep, cfg), f"{nombre}.html", "text/html",
                           help="Reporte de una página para enviar por correo o imprimir a PDF")
        d2.download_button("⬇️ Excel", to_excel(rep), f"{nombre}.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        d3.download_button("⬇️ CSV", rep["detalle"].to_csv(index=False).encode("utf-8-sig"),
                           f"{nombre}_detalle.csv", "text/csv")

    tabs = st.tabs(["1 · Sprint Summary", "2 · Por estado", "3 · Por componente", "4 · Blockers",
                    "5 · Carry over", "📈 Histórico", "🔎 Detalle"])

    # ---------------------------------------------------------------- 1
    with tabs[0]:
        def resultado(col, label, value, delta=None):  # tarjeta que depende del cierre
            if sin_cierre:
                col.metric(label, "—", AL_CIERRE, delta_color="off", delta_arrow="off")
            else:
                col.metric(label, value, delta)
        sd, er = s["say_do_ratio"], s["engineering_delivery_ratio"]
        k = st.columns(5)
        k[0].metric("Total committed", f"{s['committed']} tickets")
        k[1].metric("Carry over traído", f"{s['carry_in']} tickets",
                    f"{s['carry_in'] / s['committed']:.0%} del compromiso" if s["committed"] else None,
                    delta_color="off", delta_arrow="off",
                    help="Tickets del compromiso que ya estuvieron en sprints anteriores (campo Sprint de Jira). "
                         "El detalle está en la pestaña 5 · Carry over.")
        resultado(k[2], "Delivered", f"{s['delivered']} tickets")
        resultado(k[3], "Say/Do ratio", pct(sd),
                  None if sd is None else f"{(sd - m.get('meta_say_do', .8)) * 100:+.1f} pp vs meta")
        resultado(k[4], "Engineering delivery ratio", pct(er),
                  None if er is None else f"{(er - m.get('meta_ingenieria', .9)) * 100:+.1f} pp vs meta")
        k = st.columns(5)
        resultado(k[0], "Carry over", f"{s['carry_over']} tickets")
        resultado(k[1], "Added scope", f"{s['added']} tickets")
        resultado(k[2], "Removido del sprint", f"{s['removed']} tickets")
        if sin_cierre:
            k[3].metric("Blocked al inicio", f"{s['blocked_start']} tickets")
        else:
            k[3].metric("Blocked", f"{s['blocked']} tickets", f"{s['blocked_start']} al inicio", delta_color="off")

        a, b = st.columns([3, 2])
        with a:
            if sin_cierre:
                st.subheader("Estado al inicio")
                st.caption("Cómo arranca lo comprometido. El resultado se verá con el snapshot de cierre.")
            else:
                st.subheader("Compromiso vs resultado")
                st.caption("Cada barra es el total; los bloques muestran cómo "
                           + ("va cada ticket a la fecha." if intermedio else "terminó cada ticket al cierre."))
            compromiso_chart(rep["composicion"], corchetes=not sin_cierre)
        with b:
            st.subheader("Fórmulas")
            ftab = pd.DataFrame([{"Métrica": f["nombre"], "Valor": f["texto"],
                                  "Error": f["error"]} for f in rep["formulas"]])
            if not ftab["Error"].astype(bool).any():
                ftab = ftab.drop(columns="Error")
            st.dataframe(ftab, hide_index=True, use_container_width=True)
            st.caption(("Las fórmulas se calculan al cierre. " if sin_cierre else "")
                       + "Edita o agrega fórmulas en ⚙️ Configuración → Métricas y fórmulas.")
        if not sin_cierre:
            res = rep["detalle"]["resultado"].value_counts()
            st.caption(" · ".join(f"**{k}**: {v}" for k, v in res.items()))

    # ---------------------------------------------------------------- 2
    with tabs[1]:
        est = rep["estados"]
        if sin_cierre:
            bar_chart(list(est["categoria"]), {"Inicio": list(est["tickets_inicio"])}, unit=" tickets")
            st.dataframe(est[["categoria", "tickets_inicio"]], hide_index=True, use_container_width=True)
            st.caption("La comparación inicio vs cierre y el flujo entre estados aparecen con el snapshot de cierre.")
        else:
            bar_chart(list(est["categoria"]), {"Inicio": list(est["tickets_inicio"]),
                                               "Cierre": list(est["tickets_cierre"])}, unit=" tickets")
            vista = est.assign(pct_tickets_cierre=est["pct_tickets_cierre"] * 100) \
                       .rename(columns={"pct_tickets_cierre": "% tickets al cierre"})
            st.dataframe(vista, hide_index=True, use_container_width=True,
                         column_config={"% tickets al cierre": st.column_config.NumberColumn(format="%.1f%%")})
            st.subheader("Flujo de lo comprometido")
            st.caption("Fila = categoría al inicio · columna = categoría al cierre · valor = tickets")
            st.dataframe(rep["flujo"], use_container_width=True)

    # ---------------------------------------------------------------- 3
    with tabs[2]:
        comp = rep["componentes"]
        if comp.empty:
            st.info("Sin datos de componentes.")
        elif sin_cierre:
            bar_chart(list(comp["componente"]), {"Committed": list(comp["committed_tickets"]),
                                                 "Bloqueados": list(comp["blocked_tickets"])}, unit=" tickets")
            st.dataframe(comp, hide_index=True, use_container_width=True)
            st.caption("Say/Do, delivered y carry over por componente aparecen con el snapshot de cierre.")
        else:
            cols = st.columns(len(comp))
            for i, (_, r) in enumerate(comp.iterrows()):
                with cols[i]:
                    st.markdown(f"#### {r['componente']}")
                    st.metric("Say/Do", pct(r["say_do"]))
                    st.metric("Engineering", pct(r["engineering_ratio"]))
                    st.caption(f"{r['committed_tickets']} tickets comprometidos · {r['blocked_tickets']} bloqueados")
            bar_chart(list(comp["componente"]), {
                "Committed": list(comp["committed_tickets"]), "Delivered": list(comp["delivered_tickets"]),
                "Carry over": list(comp["carry_over_tickets"]), "Added": list(comp["added_tickets"])},
                unit=" tickets")
            st.dataframe(comp, hide_index=True, use_container_width=True, column_config={
                "say_do": st.column_config.NumberColumn("Say/Do", format="%.2f"),
                "engineering_ratio": st.column_config.NumberColumn("Engineering", format="%.2f")})

    # ---------------------------------------------------------------- 4
    with tabs[3]:
        bl = rep["blockers"]
        k = st.columns(4)
        k[0].metric("Tickets bloqueados", len(bl))
        k[1].metric("Bloqueados al inicio", s["blocked_start"])
        dias = pd.to_numeric(bl["Días bloqueado"], errors="coerce") if len(bl) else pd.Series(dtype=float)
        k[2].metric("Promedio días bloqueado", f"{dias.mean():.1f}" if dias.notna().any() else "—")
        k[3].metric("Máximo días bloqueado", f"{dias.max():.0f}" if dias.notna().any() else "—")
        if bl.empty:
            st.success("Sin blockers en este snapshot 🎉")
        else:
            st.caption("Puedes completar **Razón, Equipo Responsable, ETA y Próxima acción** aquí mismo y guardar. "
                       "Se guardan en data/notas_blockers.csv (no se modifica Jira).")
            edit = st.data_editor(
                bl, hide_index=True, use_container_width=True, key="blk_editor",
                disabled=[c for c in bl.columns if c not in ("Razón", "Equipo Responsable", "ETA", "Próxima acción")],
                column_config={"Días bloqueado": st.column_config.NumberColumn(format="%d d"),
                               "Último comentario": st.column_config.TextColumn(width="large")})
            if st.button("💾 Guardar notas de blockers", type="primary"):
                save_notes(cfg, edit.rename(columns={"Ticket": "key", "Razón": "razon_bloqueo",
                                                     "Equipo Responsable": "equipo_responsable",
                                                     "ETA": "eta", "Próxima acción": "proxima_accion"}))
                st.success("Notas guardadas")
                st.rerun()
            bar_chart(list(bl["Ticket"]), {"Días bloqueado": [float(x) if pd.notna(x) else 0 for x in bl["Días bloqueado"]]},
                      horizontal=True, height=max(220, 34 * len(bl)), unit=" días")

    # ---------------------------------------------------------------- 5
    with tabs[4]:
        co = rep["carry_over"]
        if sin_cierre:
            st.info("El carry over se calcula al **cierre** del sprint: son los tickets que siguen en el sprint "
                    "sin llegar a Done. Con un snapshot **intermedio** puedes ver cómo va a la fecha.", icon="⏳")
            carry_in_tabla(rep["carry_in"], s)
        else:
            carry_over_tab(co, s, intermedio)
            with st.expander(f"Carry over traído de sprints anteriores ({s['carry_in']} tickets)"):
                carry_in_tabla(rep["carry_in"], s)

    # ------------------------------------------------------------ histórico
    with tabs[5]:
        historico_tab(lst, m)

    # --------------------------------------------------------------- detalle
    with tabs[6]:
        d = rep["detalle"]
        filtro = st.multiselect("Resultado", sorted(d["resultado"].unique()), default=sorted(d["resultado"].unique()))
        vista = d[d["resultado"].isin(filtro)][["key", "summary", "issue_type", "componente", "assignee",
                                                 "categoria_ini", "categoria_fin",
                                                 "resultado", "num_sprints"]]
        st.dataframe(vista, hide_index=True, use_container_width=True)


def carry_in_tabla(ci: pd.DataFrame, s: dict):
    """Tickets del compromiso que ya venían de sprints anteriores (tabla tipo blockers)."""
    k = st.columns(4)
    k[0].metric("Carry over traído", f"{len(ci)} tickets",
                help="Tickets del compromiso que ya estuvieron en otro sprint (según el campo Sprint de Jira).")
    k[1].metric("% del compromiso", pct(len(ci) / s["committed"]) if s["committed"] else "—")
    k[2].metric("Arrastrados 3+ sprints", int((ci["Sprints arrastrado"] >= 3).sum()) if len(ci) else 0)
    k[3].metric("Bloqueados al inicio", int((ci["Bloqueado al inicio"] == "Sí").sum()) if len(ci) else 0)
    if ci.empty:
        st.success("Ningún ticket del compromiso viene de sprints anteriores 🎉")
        return
    st.dataframe(ci, hide_index=True, use_container_width=True,
                 column_config={"Resumen": st.column_config.TextColumn(width="large"),
                                "Sprints anteriores": st.column_config.TextColumn(width="medium")})


def carry_over_tab(co: pd.DataFrame, s: dict, intermedio: bool):
    if intermedio:
        st.caption("A la fecha (snapshot intermedio): tickets que hoy siguen sin Done.")
    k = st.columns(4)
    k[0].metric("Tickets en carry over", len(co))
    k[1].metric("Del compromiso", s["carry_over_committed"])
    k[2].metric("% del compromiso", pct(s["carry_over_committed"] / s["committed"]) if s["committed"] else "—")
    k[3].metric("Arrastrados 2+ sprints", int((co["Sprints arrastrado"] > 1).sum()) if len(co) else 0)
    if co.empty:
        return
    a, b, c = st.columns(3)
    with a:
        st.markdown("**Por motivo (tickets)**")
        x = co.groupby("Motivo")["Ticket"].count().sort_values(ascending=False)
        bar_chart(list(x.index), {"tickets": list(x.values)}, horizontal=True, height=260)
    with b:
        st.markdown("**Por componente (tickets)**")
        x = co.groupby("Component")["Ticket"].count()
        bar_chart(list(x.index), {"tickets": list(x.values)}, horizontal=True, height=260)
    with c:
        st.markdown("**Antigüedad (# sprints)**")
        x = co.groupby("Sprints arrastrado")["Ticket"].count()
        bar_chart([f"{i} sprint(s)" for i in x.index], {"tickets": list(x.values)}, height=260)
    st.dataframe(co, hide_index=True, use_container_width=True)


def carry_over_por_sprint_chart(h: pd.DataFrame):
    """Carry over de cada sprint: lo que venía del compromiso + lo que venía de scope agregado."""
    comp = list(h["carry_over_committed"])
    agregado = [t - c for t, c in zip(h["carry_over"], comp)]
    tasa = [c / n if n else None for c, n in zip(comp, h["committed"])]
    try:
        superficie = "#0e1117" if st.context.theme.type == "dark" else "#ffffff"
    except Exception:
        superficie = "#ffffff"
    fig = go.Figure()
    for name, vals, color in (("Del compromiso", comp, "#2a78d6"), ("De scope agregado", agregado, "#86b6ef")):
        fig.add_bar(name=name, x=list(h["sprint"]), y=vals, marker=dict(color=color, line=dict(color=superficie, width=2)),
                    hovertemplate=f"%{{x}}<br>{name}: %{{y}} tickets<extra></extra>")
    for x, total, r in zip(h["sprint"], h["carry_over"], tasa):
        fig.add_annotation(x=x, y=total, text=f"<b>{total}</b>" + (f" · {r:.0%} del compromiso" if r is not None else ""),
                           showarrow=False, yshift=12, font=dict(size=12))
    fig.update_layout(barmode="stack", height=340, bargap=0.45, margin=dict(l=10, r=10, t=40, b=10),
                      legend=dict(orientation="h", y=1.15, x=0, traceorder="normal"), plot_bgcolor="rgba(0,0,0,0)",
                      paper_bgcolor="rgba(0,0,0,0)")
    fig.update_xaxes(type="category", showgrid=False)
    fig.update_yaxes(showgrid=True, gridcolor="rgba(128,128,128,.15)", zeroline=False, title_text="tickets")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def historico_tab(lst: pd.DataFrame, m: dict):
    h = history(cfg, lst, load_snapshot)
    if h.empty:
        st.info("Se necesita al menos un sprint con snapshot de inicio y de cierre.")
        return
    todos = list(h["sprint"])  # en orden cronológico
    sel = st.multiselect("Sprints a comparar", todos, default=todos[-8:], key="hist_sprints",
                         help="Elige qué sprints mostrar en las gráficas y la tabla de esta pestaña.")
    h = h[h["sprint"].isin(sel)]
    if h.empty:
        st.info("Elige al menos un sprint.")
        return

    st.subheader("Carry over por sprint")
    carry_over_por_sprint_chart(h)

    st.subheader("Say/Do y Engineering delivery")
    fig = go.Figure()
    for i, (col, name) in enumerate([("say_do_ratio", "Say/Do"),
                                     ("engineering_delivery_ratio", "Engineering delivery")]):
        if col in h:
            fig.add_scatter(x=h["sprint"], y=h[col], name=name, mode="lines+markers+text",
                            line=dict(color=SERIES[i], width=2), marker=dict(size=8),
                            text=[pct(v) for v in h[col]], textposition="top center")
    fig.add_hline(y=m.get("meta_say_do", .8), line_dash="dot", line_color="gray",
                  annotation_text="meta Say/Do")
    fig.update_layout(height=360, yaxis_tickformat=".0%", margin=dict(l=10, r=10, t=30, b=10),
                      legend=dict(orientation="h", y=1.12), plot_bgcolor="rgba(0,0,0,0)",
                      paper_bgcolor="rgba(0,0,0,0)")
    fig.update_xaxes(type="category")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    st.subheader("Committed vs Delivered")
    bar_chart(list(h["sprint"]), {"Committed": list(h["committed"]), "Delivered": list(h["delivered"]),
                                  "Carry over": list(h["carry_over"])}, unit=" tickets")
    st.dataframe(h, hide_index=True, use_container_width=True)


# ========================================================================
#  ⬇️ EXTRACCIÓN
# ========================================================================
@st.cache_data(ttl=600, show_spinner="Buscando sprints en Jira…")
def _sprints_jira(cfg_yaml: str) -> list[dict]:
    return sprints_en_filtro(yaml.safe_load(cfg_yaml))


def selector_sprint() -> str | None:
    """Lista de sprints sacada de Jira (campo Sprint de los tickets del filtro). None = detectar el activo."""
    AUTO, OTRO = "🔎 Detectar el sprint activo automáticamente", "✏️ Escribir otro nombre…"
    estado_txt = {"active": "activo", "future": "futuro", "closed": "cerrado"}
    usa_comodin = "{sprint}" in (cfg.get("jira", {}).get("jql") or "")

    jira, aviso = [], ""
    if not env_ok():
        aviso = "Sin credenciales: no se pueden traer los sprints de Jira."
    elif usa_comodin:
        aviso = "Tu JQL usa {sprint}, así que hay que elegir el sprint (no se puede consultar sin él)."
    else:
        try:
            jira = _sprints_jira(yaml.safe_dump(cfg, allow_unicode=True))
        except Exception as e:
            aviso = f"No se pudieron traer los sprints de Jira: {e}"

    opciones = {} if usa_comodin else {AUTO: None}
    activos = []
    for s in jira:
        etiqueta = f"{s['name']} · {estado_txt.get(s['state'], s['state'] or '?')}"
        opciones[etiqueta] = s["name"]
        if s["state"] == "active":
            activos.append(etiqueta)
    ya = {v for v in opciones.values() if v}
    for nombre in list_snapshots(cfg)["sprint"].drop_duplicates():  # sprints de snapshots ya guardados
        if nombre not in ya and not str(nombre).startswith("DEMO"):
            opciones[f"{nombre} · ya tiene snapshots"] = nombre
    opciones[OTRO] = OTRO

    default =list(opciones).index(activos[0]) if activos else 0
    elegido = st.selectbox("Sprint", list(opciones), index=default,
                           help="Sale del campo Sprint de los tickets de tu filtro en Jira. "
                                "Usa el mismo sprint en el inicio y en el cierre.")
    originales = next((s.get("originales", []) for s in jira if s["name"] == opciones[elegido]), [])
    if any(o != opciones[elegido] for o in originales):
        st.caption("En Jira: " + " · ".join(originales))
    if aviso:
        st.caption(f"⚠️ {aviso}")
    if jira and st.button("🔄 Actualizar lista de sprints", key="refrescar_sprints"):
        _sprints_jira.clear()
        st.rerun()
    if opciones[elegido] == OTRO:
        return st.text_input("Nombre del sprint", placeholder="PI34.1").strip() or None
    return opciones[elegido]


def pagina_extraccion():
    st.title("⬇️ Extracción desde Jira")
    try:
        jql_preview = build_jql(cfg, "<nombre del sprint>")
    except ValueError as e:
        jql_preview = f"⚠️ {e}"
    st.code(jql_preview, language="sql")
    if not env_ok():
        st.error("Faltan credenciales. Ve a ⚙️ Configuración → Conexión.")

    c1, c2 = st.columns(2)
    tipo = c1.radio("Tipo de snapshot", ["inicio", "cierre", "intermedio"], horizontal=True,
                    help="inicio = compromiso (martes 9:00) · cierre = resultado (martes 17:30) · "
                         "intermedio = foto a mitad de sprint")
    with c2:
        sprint = selector_sprint()
    ir = st.button("▶️ Ejecutar extracción", type="primary", disabled=not env_ok())
    if ir:
        logs = []
        with st.status("Extrayendo de Jira...", expanded=True) as stt:
            try:
                df, path = extract(cfg, tipo, sprint, log=lambda t: (logs.append(t), st.write(t)))
                export_powerbi(cfg)
                stt.update(label=f"Listo: {len(df)} tickets · {os.path.basename(path)}", state="complete")
            except Exception as e:
                stt.update(label="Error en la extracción", state="error")
                st.exception(e)

    st.subheader("Snapshots guardados")
    lst = list_snapshots(cfg)
    if lst.empty:
        st.caption("Ninguno todavía.")
    else:
        st.dataframe(lst.drop(columns="archivo"), hide_index=True, use_container_width=True)
        with st.expander("🗑️ Borrar un snapshot"):
            opts = {f"{r['sprint']} · {r['tipo']} · {r['fecha']}": r["archivo"] for _, r in lst.iterrows()}
            sel = st.selectbox("Snapshot", list(opts))
            ok = st.checkbox("Confirmo que quiero borrarlo (no se puede deshacer)")
            if st.button("Borrar", disabled=not ok):
                os.remove(opts[sel])
                st.rerun()

    st.subheader("Power BI")
    out = data_dir(cfg) / "powerbi"
    st.caption(f"Los CSV se regeneran después de cada extracción en: `{out}`. "
               "En Power BI: Obtener datos → Carpeta (o Texto/CSV) y apunta a esa ruta; luego 'Actualizar'.")
    if st.button("🔄 Regenerar CSVs de Power BI"):
        files = export_powerbi(cfg)
        st.success(f"{len(files)} archivos generados")
    if out.exists():
        cols = st.columns(5)
        for i, p in enumerate(sorted(out.glob("*.csv"))):
            cols[i % 5].download_button(p.name, p.read_bytes(), p.name, "text/csv", key=f"pbi_{p.name}")

    st.subheader("Datos de ejemplo")
    c1, c2 = st.columns(2)
    if c1.button("Generar 4 sprints demo"):
        demo.generate(cfg)
        export_powerbi(cfg)
        st.rerun()
    if c2.button("Borrar sprints demo"):
        for p in (lambda l: l[l["sprint"].astype(str).str.startswith("DEMO")])(list_snapshots(cfg))["archivo"]:
            os.remove(p)
        export_powerbi(cfg)
        st.rerun()

    st.subheader("Programación automática")
    st.markdown(f"Horario configurado: **{cfg.get('horario', {}).get('inicio')}** (inicio) y "
                f"**{cfg.get('horario', {}).get('cierre')}** (cierre). Para que corra solo:")
    st.code(f'powershell -ExecutionPolicy Bypass -File "{BASE_DIR / "scripts" / "programar_windows.ps1"}"',
            language="powershell")
    st.caption("Linux/Mac: ver scripts/crontab.txt. Detalles en el README.")


# ========================================================================
#  ⚙️ CONFIGURACIÓN
# ========================================================================
def pagina_config():
    st.title("⚙️ Configuración")
    c = cfg
    t = st.tabs(["Conexión", "Filtro / JQL", "Campos", "Estados", "Componentes",
                 "Métricas y fórmulas", "General", "YAML avanzado"])

    # ---------------------------------------------------------- conexión
    with t[0]:
        st.caption("Las credenciales se guardan en el archivo **.env** de esta carpeta (no en config.yaml).")
        tipo = st.radio("Tipo de Jira", ["cloud", "server"], horizontal=True,
                        index=0 if c["jira"].get("tipo", "cloud") == "cloud" else 1,
                        help="cloud = *.atlassian.net · server = Jira Server / Data Center en tu red")
        url = st.text_input("URL de Jira", env.get("JIRA_URL", ""), placeholder="https://tuempresa.atlassian.net")
        email = st.text_input("Correo (Cloud) o usuario", env.get("JIRA_EMAIL", ""),
                              help="En Server con Personal Access Token déjalo vacío")
        token = st.text_input("API token / PAT", type="password",
                              placeholder="(ya hay uno guardado — deja vacío para conservarlo)" if env.get("JIRA_TOKEN") else "")
        ssl = st.checkbox("Verificar certificado SSL", c["jira"].get("verificar_ssl", True))
        app_pw = st.text_input("Contraseña de la app web (opcional)", type="password",
                               placeholder="(hay una guardada)" if env.get("APP_PASSWORD") else "sin contraseña")
        a, b = st.columns(2)
        if a.button("💾 Guardar conexión", type="primary"):
            save_env({"JIRA_URL": url.strip().rstrip("/"), "JIRA_EMAIL": email.strip(),
                      "JIRA_TOKEN": token.strip() or None, "APP_PASSWORD": app_pw or None})
            c["jira"]["tipo"], c["jira"]["verificar_ssl"] = tipo, ssl
            guardar(c, "Conexión guardada ✔ (recarga la página si cambiaste la contraseña)")
        if b.button("🔌 Probar conexión"):
            try:
                me = client_from_env(c).myself()
                st.success(f"Conectado como **{me.get('displayName', me.get('name'))}**")
            except Exception as e:
                st.error(str(e))

    # ------------------------------------------------------------ filtro
    with t[1]:
        st.markdown("Pega el **número del filtro** o el **link completo** (ej. `https://...issues/?filter=12345`). "
                    "Si llenas el JQL, ése tiene prioridad.")
        fid = st.text_input("Filtro (ID o link)", c["jira"].get("filtro_id", ""))
        if fid:
            st.caption(f"ID detectado: **{parse_filter_id(fid) or '❌ no se encontró un número'}**")
        jql = st.text_area("JQL (opcional)", c["jira"].get("jql", ""), height=90,
                           placeholder='project = QA AND sprint in openSprints()   ó   sprint = "{sprint}"')
        ps = st.number_input("Tickets por página", 10, 500, int(c["jira"].get("page_size", 100)), step=10)
        a, b = st.columns(2)
        if a.button("💾 Guardar filtro", type="primary"):
            c["jira"]["filtro_id"] = parse_filter_id(fid)
            c["jira"]["jql"], c["jira"]["page_size"] = jql.strip(), int(ps)
            guardar(c)
        if b.button("👀 Previsualizar resultados"):
            try:
                tmp = dict(c, jira=dict(c["jira"], filtro_id=parse_filter_id(fid), jql=jql.strip()))
                q = build_jql(tmp, "SPRINT")
                cli = client_from_env(tmp)
                if not jql.strip() and parse_filter_id(fid):
                    try:
                        info = cli.filter_info(parse_filter_id(fid))
                        st.info(f"Filtro **{info.get('name')}** → `{info.get('jql')}`")
                    except Exception:
                        pass
                from core.snapshots import requested_fields
                issues = cli.search(q, requested_fields(tmp), 100)
                df = normalize(issues, tmp, datetime.now())
                st.success(f"{len(df)} tickets")
                st.dataframe(df[["key", "summary", "issue_type", "status", "categoria",
                                 "componente", "sprint_actual", "bloqueado"]].head(200),
                             hide_index=True, use_container_width=True)
            except Exception as e:
                st.error(str(e))

    # ------------------------------------------------------------ campos
    with t[2]:
        st.caption("IDs de campos personalizados (customfield_XXXXX). Usa el buscador si no los conoces.")
        f = c.setdefault("campos", {})
        f.pop("story_points", None)  # ya no se usa: todo se mide en tickets
        labels = {"sprint": "Sprint", "flagged": "Flagged / Impediment",
                  "razon_bloqueo": "Razón de bloqueo (opcional)", "equipo_responsable": "Equipo responsable (opcional)",
                  "eta": "ETA (opcional)", "proxima_accion": "Próxima acción (opcional)"}
        cols = st.columns(2)
        nuevos = {k: cols[i % 2].text_input(v, f.get(k, "") or "", key=f"campo_{k}")
                  for i, (k, v) in enumerate(labels.items())}
        if st.button("💾 Guardar campos", type="primary"):
            f.update({k: v.strip() for k, v in nuevos.items()})
            guardar(c)
        st.divider()
        busca = st.text_input("🔍 Buscar campo en Jira por nombre", placeholder="sprint, flag, team...")
        if st.button("Buscar campos"):
            try:
                fl = pd.DataFrame(client_from_env(c).fields())
                fl = fl[["id", "name", "custom"]] if "custom" in fl else fl[["id", "name"]]
                if busca:
                    fl = fl[fl["name"].str.contains(busca, case=False, na=False)]
                st.dataframe(fl.sort_values("name"), hide_index=True, use_container_width=True)
            except Exception as e:
                st.error(str(e))

    # ----------------------------------------------------------- estados
    with t[3]:
        buckets = list(c.get("orden_categorias", []))
        st.caption("Asigna cada estado de Jira a una categoría del reporte. Puedes agregar filas (botón + abajo).")
        rows = [{"Estado en Jira": s, "Categoría": b} for b, ss in (c.get("mapeo_estados") or {}).items() for s in ss or []]
        if "estados_extra" in st.session_state:
            ya = {r["Estado en Jira"].lower() for r in rows}
            rows += [r for r in st.session_state["estados_extra"] if r["Estado en Jira"].lower() not in ya]
        ed = st.data_editor(pd.DataFrame(rows), num_rows="dynamic", use_container_width=True, hide_index=True,
                            key="estados_ed", column_config={"Categoría": st.column_config.SelectboxColumn(
                                options=buckets, required=True)})
        a, b = st.columns(2)
        if b.button("📥 Traer estados que aparecen en el filtro"):
            try:
                issues = client_from_env(c).search(build_jql(c, "SPRINT"), ["status"], 100)
                vistos = {}
                for it in issues:
                    stt = it["fields"]["status"]
                    cat = (stt.get("statusCategory") or {}).get("key", "")
                    vistos[stt["name"]] = {"new": "To Do", "done": "Done"}.get(cat, "In Progress")
                st.session_state["estados_extra"] = [{"Estado en Jira": k, "Categoría": v} for k, v in vistos.items()]
                st.rerun()
            except Exception as e:
                st.error(str(e))
        st.markdown("**Detección de bloqueados**")
        bq = c.setdefault("bloqueo", {})
        x1, x2 = st.columns(2)
        por_estado = x1.checkbox("Categoría 'Blocked' = bloqueado", bq.get("por_estado", True))
        por_flag = x2.checkbox("Ticket con Flag = bloqueado", bq.get("por_flag", True))
        lbls = st.text_input("Labels que indican bloqueo (separados por coma)", ", ".join(bq.get("labels", [])))
        orden = st.text_input("Orden de categorías (separadas por coma)", ", ".join(buckets),
                              help="Puedes agregar categorías nuevas aquí, p.ej. 'Code Review'")
        if a.button("💾 Guardar estados", type="primary"):
            mapa = {}
            for _, r in ed.dropna(subset=["Estado en Jira", "Categoría"]).iterrows():
                if str(r["Estado en Jira"]).strip():
                    mapa.setdefault(r["Categoría"], []).append(str(r["Estado en Jira"]).strip())
            c["mapeo_estados"] = mapa
            c["orden_categorias"] = [x.strip() for x in orden.split(",") if x.strip()]
            bq.update(por_estado=por_estado, por_flag=por_flag,
                      labels=[x.strip() for x in lbls.split(",") if x.strip()])
            st.session_state.pop("estados_extra", None)
            guardar(c)

    # ------------------------------------------------------- componentes
    with t[4]:
        cp = c.setdefault("componentes", {})
        fuentes = ["components", "labels", "campo"]
        fuente = st.radio("¿De dónde sale el componente?", fuentes, horizontal=True,
                          index=fuentes.index(cp.get("fuente", "components")),
                          format_func={"components": "Campo Components de Jira", "labels": "Labels",
                                       "campo": "Campo personalizado"}.get)
        campo = st.text_input("customfield (si es campo personalizado)", cp.get("campo", ""),
                              disabled=fuente != "campo")
        valores = st.text_input("Componentes a reportar (separados por coma)", ", ".join(cp.get("valores", [])))
        otro = st.text_input("Nombre para tickets sin componente", cp.get("sin_componente", "Otro"))
        if st.button("💾 Guardar componentes", type="primary"):
            cp.update(fuente=fuente, campo=campo.strip(), sin_componente=otro.strip() or "Otro",
                      valores=[v.strip() for v in valores.split(",") if v.strip()])
            guardar(c)

    # ------------------------------------------------- métricas y fórmulas
    with t[5]:
        mt = c.setdefault("metricas", {})
        mt.pop("unidad", None)  # ya no se usa: todo se mide en tickets
        buckets = list(c.get("orden_categorias", []))
        a, b = st.columns(2)
        excl = b.text_input("Tipos de ticket excluidos", ", ".join(mt.get("tipos_excluidos", [])))
        ent = a.multiselect("Cuenta como **Delivered** (Say/Do)", buckets,
                            [x for x in mt.get("categorias_entregado", ["Done"]) if x in buckets])
        ing = b.multiselect("Cuenta como **Engineering delivered**", buckets,
                            [x for x in mt.get("categorias_ingenieria", ["Done"]) if x in buckets])
        meta_sd = a.slider("Meta Say/Do", 0.0, 1.0, float(mt.get("meta_say_do", .8)), .05)
        meta_en = b.slider("Meta Engineering", 0.0, 1.0, float(mt.get("meta_ingenieria", .9)), .05)

        st.markdown("#### Fórmulas")
        with st.expander("Variables disponibles"):
            st.markdown("\n".join(f"- `{v}`" for v in VARIABLES))
            st.caption("Todas son número de tickets.")
            st.markdown("Operadores `+ - * / **` y funciones `min max abs round`. "
                        "Las claves `say_do_ratio` y `engineering_delivery_ratio` alimentan las tarjetas principales.")
        fdf = pd.DataFrame(c.get("formulas", []), columns=["clave", "nombre", "expresion", "formato"])
        fed = st.data_editor(fdf, num_rows="dynamic", use_container_width=True, hide_index=True, key="form_ed",
                             column_config={"formato": st.column_config.SelectboxColumn(options=["pct", "num", "int"]),
                                            "expresion": st.column_config.TextColumn(width="large")})
        x, y = st.columns(2)
        nuevo = dict(c)
        nuevo["formulas"] = [r for r in fed.fillna("").to_dict("records") if r["clave"] and r["expresion"]]
        nuevo["metricas"] = dict(mt, categorias_entregado=ent, categorias_ingenieria=ing,
                                 tipos_excluidos=[t_.strip() for t_ in excl.split(",") if t_.strip()],
                                 meta_say_do=meta_sd, meta_ingenieria=meta_en)
        if x.button("🧪 Probar con el último sprint"):
            lst = list_snapshots(c)
            if lst.empty:
                st.warning("No hay snapshots para probar.")
            else:
                spr = lst.iloc[0]["sprint"]
                g = lst[lst["sprint"] == spr]
                ini = g[g["tipo"] == "inicio"]
                fin = g[g["tipo"] != "inicio"]
                rep = build_report(load_snapshot((ini if len(ini) else g)["archivo"].iloc[-1]),
                                   load_snapshot(fin["archivo"].iloc[0]) if len(fin) else None, nuevo)
                st.caption(f"Sprint: {spr}")
                st.dataframe(pd.DataFrame(rep["formulas"])[["nombre", "texto", "error"]],
                             hide_index=True, use_container_width=True)
        if y.button("💾 Guardar métricas y fórmulas", type="primary"):
            guardar(nuevo)

    # ----------------------------------------------------------- general
    with t[6]:
        ap = c.setdefault("app", {})
        titulo = st.text_input("Título del reporte", ap.get("titulo", "Sprint Report"))
        equipo = st.text_input("Equipo", ap.get("equipo", ""))
        h = c.setdefault("horario", {})
        hi = st.text_input("Horario de inicio (informativo)", h.get("inicio", "Martes 09:00"))
        hc = st.text_input("Horario de cierre (informativo)", h.get("cierre", "Martes 17:30"))
        sp = c.setdefault("sprints", {})
        patron = st.text_input("Patrón del nombre de sprint (regex)", sp.get("patron", PATRON_SPRINT_DEFAULT),
                               help="Saca el nombre limpio del campo Sprint de Jira, ej. 'QA - PI34.1 Automation' "
                                    "→ 'PI34.1'. Vacío = usar el nombre completo de Jira.")
        prueba = st.text_input("Probar con un nombre de Jira", placeholder="QA - PI34.1 Automation")
        if prueba:
            st.caption(f"→ **{normaliza_sprint(prueba, {'sprints': {'patron': patron}})}**")
        if st.button("💾 Guardar general", type="primary"):
            ap.update(titulo=titulo, equipo=equipo)
            h.update(inicio=hi, cierre=hc)
            sp.update(patron=patron.strip())
            guardar(c)

    # -------------------------------------------------------------- yaml
    with t[7]:
        st.caption("Edición directa de config.yaml. Se guarda una copia en config.backup.yaml antes de sobrescribir.")
        raw = st.text_area("config.yaml", yaml.safe_dump(c, allow_unicode=True, sort_keys=False), height=500)
        a, b = st.columns(2)
        if a.button("💾 Guardar YAML", type="primary"):
            try:
                guardar(yaml.safe_load(raw))
            except yaml.YAMLError as e:
                st.error(f"YAML inválido: {e}")
        bk = BASE_DIR / "config.backup.yaml"
        if bk.exists() and b.button("↩️ Restaurar respaldo anterior"):
            guardar(yaml.safe_load(bk.read_text(encoding="utf-8")), "Respaldo restaurado ✔")


# ========================================================================
#  ❓ AYUDA
# ========================================================================
def pagina_ayuda():
    st.title("❓ Cómo se calcula")
    st.markdown("""
| Métrica | Definición (por defecto) |
|---|---|
| **Total committed** | Tickets en el snapshot de **inicio** |
| **Delivered** | Comprometidos que al **cierre** están en *Done* |
| **Say/Do ratio** | Delivered ÷ Committed |
| **Engineering delivery ratio** | Comprometidos en *Done + Ready for Acceptance + Verifying* ÷ Committed |
| **Carry over** | Todo lo que está en el sprint al cierre y no está *Done* |
| **Added scope** | Tickets presentes al cierre que no estaban al inicio |
| **Removido** | Estaban al inicio y ya no están al cierre |
| **Blocked** | Al cierre: categoría *Blocked*, flag, o label de bloqueo |

Todo se mide en **número de tickets**. Se ajusta en ⚙️ Configuración (qué estados cuentan, fórmulas).

**Flujo semanal**
1. Martes 9:00 → snapshot **inicio** (compromiso).
2. (Opcional) snapshots **intermedios** para seguimiento.
3. Martes siguiente 17:30 → snapshot **cierre**, *antes* de cerrar el sprint en Jira
   si tu filtro usa `openSprints()`.
4. El reporte compara ambos. Los CSV de Power BI se actualizan solos.
""")


# ------------------------------------------------------------------ router
{"📊 Reporte": pagina_reporte, "⬇️ Extracción": pagina_extraccion,
 "⚙️ Configuración": pagina_config, "❓ Ayuda": pagina_ayuda}[seccion]()
