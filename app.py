"""Sprint Report — web app (Streamlit).

Run:   streamlit run app.py --server.address 0.0.0.0 --server.port 8501
Then from any computer on the network:  http://<this-computer-IP>:8501
"""
from __future__ import annotations

import os
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yaml

from core import demo
from core.config import (build_jql, create_team, data_root, default_team, delete_team, has_filter, list_teams,
                         load_config, load_env, load_raw_config, normaliza_sprint, parse_filter_id, save_config,
                         save_env, save_raw_config, set_default_team, uses_components, data_dir, BASE_DIR,
                         PATRON_SPRINT_DEFAULT, JIRA_CAT, status_lookup)
from core.export import export_powerbi, to_excel, to_html
from core.metrics import (COLOR_CARRY, COLOR_ENG, GRP_ADDED, GRP_COMMITTED, EN_DONE, EN_RFA, EN_TOTAL, TRANS_DONE, TRANS_RFA, ideales_transiciones, lecturas_transiciones, margenes_24h, SEG_COLORES, SEG_REMOVIDO,
                          SEGMENTOS, VARIABLES, build_report, detail_table, eval_all, format_value, history,
                          comentario_del_dia, resumen_por_dia, texto_sprints_jira)
from core.reconstruct import (MODOS_GRUPO, armar_jql_reconstruccion, catalogo_sprints, jql_filtro, reconstruir,
                              sprints_del_grupo, sprints_reconstruibles)
from core.snapshots import (extract, client_from_env, list_snapshots, load_notes, load_snapshot,
                            normalize, opciones_sprint, requested_fields, save_notes, sprints_abiertos_filtro,
                            seleccion_auto, MODOS_SPRINTS_AUTO,
                            FUENTE_CHANGELOG,
                            NOTAS_COLS, TIPO_LABEL)

SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
VERDE = SERIES[2]  # page 2: total in the review stage (Ready for Acceptance + Done)

st.set_page_config(page_title="Sprint Report", page_icon=str(BASE_DIR / "assets" / "icon.png"), layout="wide")
env = load_env()

st.markdown("""<style>
div[data-testid="stMetric"]{border:1px solid rgba(128,128,128,.25);border-radius:10px;padding:10px 14px}
div[data-testid="stMetricValue"]{font-size:1.7rem}
</style>""", unsafe_allow_html=True)

# ------------------------------------------------------------ password
if env.get("APP_PASSWORD") and not st.session_state.get("auth_ok"):
    st.title(":material/bar_chart: Sprint Report")
    pw = st.text_input("Password", type="password")
    if st.button("Sign in", type="primary"):
        if pw == env["APP_PASSWORD"]:
            st.session_state["auth_ok"] = True
            st.rerun()
        st.error("Wrong password")
    st.stop()


# ------------------------------------------------------------------ team
# Widgets whose state belongs to one team: cleared when the team changes.
ESTADO_POR_EQUIPO = ["hist_sprints", "rebuild_sel", "rebuild_modo", "rebuild_tol", "blk_editor", "estados_ed",
                     "form_ed", "estados_extra", "estados_carga",
                     "estados_aviso"]
raw_cfg = load_raw_config()
EQUIPOS = {t["id"]: t["nombre"] for t in list_teams(raw_cfg)}
if st.session_state.get("_equipo_pendiente") in EQUIPOS:  # just created / chosen from Settings
    st.session_state["equipo_sel"] = st.session_state.pop("_equipo_pendiente")
if st.session_state.get("equipo_sel") not in EQUIPOS:
    qp = st.query_params.get("team")
    st.session_state["equipo_sel"] = qp if qp in EQUIPOS else default_team(raw_cfg)


# ------------------------------------------------------------- utilities
def tipo_txt(tipo: str) -> str:
    """Snapshot type for display (internal values stay inicio / cierre / intermedio)."""
    return TIPO_LABEL.get(str(tipo), str(tipo))


def bar_chart(categories, series: dict, horizontal=False, height=340, unit=""):
    """Grouped bars with a fixed color per series (a series always keeps its color)."""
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
    # type=category: names such as "31.3" must not be read as numbers
    fig.update_xaxes(**(grid if horizontal else {"showgrid": False, "type": "category"}))
    fig.update_yaxes(**({"showgrid": False, "autorange": "reversed", "type": "category"} if horizontal else grid))
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def _surface() -> str:
    try:
        return "#0e1117" if st.context.theme.type == "dark" else "#ffffff"
    except Exception:
        return "#ffffff"


def compromiso_chart(comp: pd.DataFrame, corchetes: bool = True, s: dict | None = None):
    """Stacked bar: committed (and added) scope split by the status category of each ticket at close.

    Shows that Delivered and Engineering done are *parts* of Committed, not separate bars.
    Brackets (with the summary `s`): above, Engineering done; below, committed carry over.
    Segments too thin to show their number are listed under the chart.
    """
    grupos = [g for g in (GRP_COMMITTED, GRP_ADDED) if comp.loc[comp["grupo"] == g, "tickets"].sum() > 0]
    if not grupos:
        st.info("No tickets.")
        return
    tot = {g: int(comp.loc[comp["grupo"] == g, "tickets"].sum()) for g in grupos}
    ylab = {g: f"{g} · {tot[g]}" for g in grupos}
    superficie = _surface()

    escala = max(tot.values())
    delgado = lambda v: 0 < v < escala * 0.035  # too thin to see or to print its number
    fig = go.Figure()
    for sg in SEGMENTOS:
        vals = [int(comp.loc[(comp["grupo"] == g) & (comp["segmento"] == sg), "tickets"].sum()) for g in grupos]
        if not any(vals):
            continue
        fondo, tinta = SEG_COLORES[sg]
        share = [v / tot[g] if tot[g] else 0 for v, g in zip(vals, grupos)]
        fig.add_bar(
            name=sg, y=[ylab[g] for g in grupos], x=vals, orientation="h",
            marker=dict(color=fondo, line=dict(color=superficie, width=1)),
            text=[str(v) if v and not delgado(v) else "" for v in vals], textposition="inside",
            insidetextanchor="start", textfont=dict(color=tinta, size=13), customdata=[[f"{p:.0%}"] for p in share],
            hovertemplate=f"%{{y}}<br><b>{sg}</b>: %{{x}} tickets (%{{customdata[0]}})<extra></extra>")
    # thin segments: listed under the chart (never cut by the next column) so a single ticket is never invisible
    chicos = []
    for g in grupos:
        c = comp[comp["grupo"] == g].set_index("segmento")["tickets"]
        lista = [f"{sg} **{int(c[sg])}**" for sg in SEGMENTOS if delgado(int(c[sg]))]
        if lista:
            chicos.append(f"{g}: " + " · ".join(lista))

    # bands over the committed bar (row 0 of the axis): Engineering done above (green),
    # committed carry over below (orange)
    bargap = 0.5 if len(grupos) > 1 else 0.6
    medio = (1 - bargap) / 2  # half the bar thickness, in axis units
    if corchetes and GRP_COMMITTED in grupos and s:
        entregado, eng = int(s["delivered"]), int(s["engineering_done"])
        carry = int(s["carry_over_committed"])
        n = tot[GRP_COMMITTED]
        meta = (cfg.get("metricas", {}) or {}).get("meta_ingenieria")

        def banda(x0, x1, arriba, color, texto):
            if x1 <= x0:
                return
            y0, y1 = (-(medio + 0.09), -(medio + 0.04)) if arriba else (medio + 0.04, medio + 0.09)
            fig.add_shape(type="rect", xref="x", yref="y", x0=x0, x1=x1, y0=y0, y1=y1, fillcolor=color,
                          line=dict(width=0), layer="above")
            fig.add_annotation(x=(x0 + x1) / 2, y=-(medio + 0.11) if arriba else medio + 0.11, xref="x", yref="y",
                               text=texto, showarrow=False, yanchor="bottom" if arriba else "top",
                               font=dict(size=15, color=color))
        banda(0, eng, True, COLOR_ENG, f"<b>Engineering done {eng}</b> · {eng / n:.0%}"
              + (f" (target {meta:.0%})" if meta else ""))
        banda(entregado, entregado + carry, False, COLOR_CARRY, f"<b>Committed carry over {carry}</b> · {carry / n:.0%}")

    fig.update_layout(barmode="stack", bargap=bargap,
                      height=240 + 90 * len(grupos), margin=dict(l=10, r=20, t=40, b=90),
                      # legend fixed under the chart (never over the bars) and not clickable: every
                      # status is always shown
                      legend=dict(orientation="h", yref="container", y=0.02, yanchor="bottom", x=0,
                                  traceorder="normal", itemclick=False, itemdoubleclick=False),
                      plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)",
                      uniformtext=dict(minsize=11, mode="hide"))
    fig.update_xaxes(showgrid=True, gridcolor="rgba(128,128,128,.15)", zeroline=False, title_text="tickets")
    fig.update_yaxes(autorange="reversed", showgrid=False)
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})
    if chicos:
        st.caption("Blocks too small to show their number — " + "  |  ".join(chicos))


def pct(v):
    return format_value(v, "pct")


def con_links(df: pd.DataFrame, col: str = "Ticket", config: dict | None = None) -> tuple[pd.DataFrame, dict]:
    """The ticket column as a link to its Jira page (JIRA_URL/browse/KEY; the cell shows only the key), plus
    its column_config merged into `config`. Without JIRA_URL (e.g. demo) the table stays as it is."""
    config = dict(config or {})
    base = str(env.get("JIRA_URL") or "").strip().rstrip("/")
    if not base or col not in df or df.empty:
        return df, config
    df = df.copy()
    df[col] = base + "/browse/" + df[col].astype(str)
    config[col] = st.column_config.LinkColumn(col, display_text=r".*/browse/(.*)$", help="Opens the ticket in Jira")
    return df, config


def dataframe_jira(df: pd.DataFrame, col: str = "Ticket", config: dict | None = None, **kw):
    """st.dataframe with the ticket column linked to Jira (see con_links)."""
    df, cc = con_links(df, col, config)
    return st.dataframe(df, column_config=cc, **kw)


def sin_link(serie: pd.Series) -> pd.Series:
    """Back from a con_links column to the plain ticket key."""
    return serie.astype(str).str.rsplit("/browse/", n=1).str[-1]


def env_ok() -> bool:
    return bool(env.get("JIRA_URL") and env.get("JIRA_TOKEN"))


def guardar(c: dict, msg="Settings saved"):
    save_config(c)
    st.success(msg, icon=":material/check:")


# ------------------------------------------------------------------ sidebar
st.sidebar.title(f":material/bar_chart: {raw_cfg.get('app', {}).get('titulo', 'Sprint Report')}")
equipo = st.sidebar.selectbox("Team", list(EQUIPOS), format_func=EQUIPOS.get, key="equipo_sel",
                              help="Each team has its own filter, components and snapshots. "
                                   "Add teams in Settings → Teams. Share a team's report with ?team=<id> in the URL.")
if st.query_params.get("team") != equipo:
    st.query_params["team"] = equipo
if st.session_state.get("_equipo_prev") not in (None, equipo):
    for k in ESTADO_POR_EQUIPO:
        st.session_state.pop(k, None)
st.session_state["_equipo_prev"] = equipo
cfg = load_config(equipo)
seccion = st.sidebar.radio("Section", [":material/bar_chart: Report", ":material/cloud_download: Extraction", ":material/settings: Settings"],
                           label_visibility="collapsed")
st.sidebar.divider()
st.sidebar.caption((":green[:material/check_circle:] Credentials configured" if env_ok()
                    else ":red[:material/error:] Missing credentials")
                   + f" · Jira {cfg.get('jira', {}).get('tipo', 'cloud')}")


# ========================================================================
#  REPORT
# ========================================================================
def pagina_reporte():
    lst = list_snapshots(cfg)
    if lst.empty:
        st.title("Sprint Report")
        st.info("No snapshots yet. Go to **:material/cloud_download: Extraction** to pull the first one from Jira, "
                "or generate sample data to see what the report looks like.")
        if st.button("Generate demo data"):
            demo.generate(cfg)
            st.rerun()
        return

    # ---- sprint and snapshot selection
    sprints = list(lst.sort_values("fecha", ascending=False)["sprint"].drop_duplicates())
    sprint = st.sidebar.selectbox("Sprint", sprints)
    g = lst[lst["sprint"] == sprint]
    ini_opts, fin_opts = opciones_sprint(g)  # real snapshots first, then rebuilt from the Jira history
    if ini_opts.empty:
        st.warning("This sprint has no **start** snapshot; the oldest available one is used as the commitment.")
        ini_opts = g.sort_values("fecha")
    # sprint with both kinds: quick switch between the snapshots taken on time and the rebuilt ones
    # (Mix = every option, real ones first, as before). A list left empty by the filter is kept whole.
    if "fuente" in g and g["fuente"].nunique() > 1:
        fuente_sel = st.sidebar.radio("Source", ["Snapshots", "Rebuilt", "Mix"], horizontal=True, key="fuente_reporte",
                                      help="**Snapshots**: taken on time · **Rebuilt**: from the Jira history · "
                                           "**Mix**: every option, to combine e.g. a real start with a rebuilt close.")
        if fuente_sel != "Mix":
            f = FUENTE_CHANGELOG if fuente_sel == "Rebuilt" else "snapshot"
            ini_opts = ini_opts[ini_opts["fuente"] == f] if (ini_opts["fuente"] == f).any() else ini_opts
            fin_opts = fin_opts[fin_opts["fuente"] == f] if (fin_opts["fuente"] == f).any() else fin_opts
    label = lambda r: (f"{tipo_txt(r['tipo'])} · {r['fecha']} ({r['tickets']} tickets)"
                       + (" · from Jira history" if r.get("fuente") == FUENTE_CHANGELOG else ""))
    ini_lbl = {label(r): r["archivo"] for _, r in ini_opts.iterrows()}
    sel_ini = st.sidebar.selectbox("Start snapshot", list(ini_lbl))
    # close options: only snapshots taken AFTER the chosen start (never the start itself, e.g. a
    # sprint without start uses a mid-sprint one as start)
    fecha_ini = str(ini_opts.loc[ini_opts["archivo"] == ini_lbl[sel_ini], "fecha"].iloc[0])
    fin_lbl = {label(r): r["archivo"] for _, r in fin_opts.iterrows()
               if r["archivo"] != ini_lbl[sel_ini] and (not fecha_ini or not r["fecha"] or str(r["fecha"]) > fecha_ini)}
    fin_lbl["— no close (start only) —"] = None
    sel_fin = st.sidebar.selectbox("Close snapshot", list(fin_lbl))

    if any(p and str(p).endswith("_changelog.csv") for p in (ini_lbl[sel_ini], fin_lbl[sel_fin])):
        st.sidebar.caption("ⓘ *from Jira history* = rebuilt from the changelog at the sprint's start/completion "
                           "date in Jira (Extraction → Rebuild from Jira history).")

    start = load_snapshot(ini_lbl[sel_ini])
    end = load_snapshot(fin_lbl[sel_fin]) if fin_lbl[sel_fin] else None
    notes = load_notes(cfg)
    rep = build_report(start, end, cfg, notes)
    s = rep["summary"]
    m = cfg.get("metricas", {})
    sin_cierre = s["sin_cierre"]
    intermedio = not sin_cierre and s["cierre_tipo"] == "intermedio"
    momento = "at start" if sin_cierre else "to date" if intermedio else "at close"  # pages 4-5: when the top cards are measured
    AL_CIERRE = "calculated at close"

    # ---- header + downloads
    c1, c2 = st.columns([3, 2])
    c1.title(f"{s['sprint']}")
    c1.caption(f":material/groups: {EQUIPOS.get(equipo, equipo)}")
    if sin_cierre:
        c1.caption(f"Start: {s['inicio_ts']} · Unit: tickets")
        c1.info("Only a **start** snapshot exists: the commitment is shown. Delivered, carry over and Say/Do "
                "are calculated with the **close** snapshot (or a **mid-sprint** one to see progress).", icon=":material/hourglass_top:")
    else:
        c1.caption(f"Start: {s['inicio_ts']} · Close: {s['cierre_ts']} ({tipo_txt(s['cierre_tipo'])}) · Unit: tickets")
    if texto_sprints_jira(s):
        c1.caption(f":material/event_repeat: {texto_sprints_jira(s)}",
                   help="Jira sprints (as named in Jira) whose tickets are in the start / close snapshots.")
    if intermedio:
        c1.warning("Report **to date** (mid-sprint snapshot): results are partial.", icon=":material/hourglass_top:")
    with c2:
        d1, d2, d3 = st.columns(3)
        nombre = f"sprint_report_{equipo}_{s['sprint']}".replace(" ", "_")
        d1.download_button("HTML", to_html(rep, cfg), f"{nombre}.html", "text/html", icon=":material/download:",
                           help="One-page report to email or print to PDF")
        d2.download_button("Excel", to_excel(rep), f"{nombre}.xlsx",
                           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", icon=":material/download:")
        d3.download_button("CSV", detail_table(rep["detalle"]).to_csv(index=False).encode("utf-8-sig"),
                           f"{nombre}_detail.csv", "text/csv", icon=":material/download:")

    # page 3 (components) only for teams that report components; pages are numbered as they show
    paginas = ["Sprint Summary", "By status"] + (["By component"] if uses_components(cfg) else []) \
        + ["Blockers", "Verifying", "Carry over"]
    tabs = dict(zip(paginas + ["history", "detail"],
                    st.tabs([f"{i} · {p}" for i, p in enumerate(paginas, 1)]
                            + [":material/trending_up: History", ":material/table_rows: Detail"])))

    # ---------------------------------------------------------------- 1
    with tabs["Sprint Summary"]:
        def resultado(col, label, value, delta=None, help=None):  # tile that depends on the close snapshot
            if sin_cierre:
                col.metric(label, "—", AL_CIERRE, delta_color="off", delta_arrow="off", help=help)
            else:
                col.metric(label, value, delta, help=help)
        ent = " + ".join(m.get("categorias_entregado", ["Done"]))
        ing = " + ".join(m.get("categorias_ingenieria", ["Done"]))
        excl = ", ".join(m.get("tipos_excluidos", [])) or "none"
        sd, er = s["say_do_ratio"], s["engineering_delivery_ratio"]
        k = st.columns(5)
        k[0].metric("Total committed", f"{s['committed']} tickets",
                    help="Tickets in the **start** snapshot (the commitment). Issue types left out of every "
                         f"metric: {excl}.")
        k[1].metric("Carried-in carry over", f"{s['carry_in']} tickets",
                    f"{s['carry_in'] / s['committed']:.0%} of commitment" if s["committed"] else None,
                    delta_color="off", delta_arrow="off",
                    help="Committed tickets that were already in a previous sprint while it was active "
                         "(Jira Sprint field + its history, so tickets moved by hand also count). "
                         "Details in the Carry over tab.")
        resultado(k[2], "Delivered", f"{s['delivered']} tickets",
                  help=f"**Committed** tickets in {ent} at **close**. Tickets added during the sprint and "
                       f"finished are not included (they are *added delivered*: {s['added_delivered']}), "
                       "so Say/Do only measures the commitment.")
        resultado(k[3], "Say/Do ratio", pct(sd),
                  None if sd is None else f"{(sd - m.get('meta_say_do', .8)) * 100:+.1f} pp vs target",
                  help="Delivered ÷ Total committed. Target in Settings → Metrics & formulas.")
        resultado(k[4], "Engineering delivery ratio", pct(er),
                  None if er is None else f"{(er - m.get('meta_ingenieria', .9)) * 100:+.1f} pp vs target",
                  help=f"Committed tickets in {ing} at close ÷ Total committed.")
        k = st.columns(5)
        resultado(k[0], "Carry over", f"{s['carry_over']} tickets",
                  help=f"Everything in the sprint at **close** that is not in {ent} (committed and added): "
                       f"it moves to the next sprint. From the commitment: {s['carry_over_committed']}.")
        regla_a = (f" **24 h rule:** tickets that entered within {s['horas_added']:g} h of the sprint start count "
                   f"as committed ({s['regla_added']} this sprint)." if s["horas_added"] else "")
        regla_r = (f" **24 h rule:** tickets taken out within {s['horas_removed']:g} h before the close count as "
                   f"carry over ({s['regla_removed']} this sprint)." if s["horas_removed"] else "")
        resultado(k[1], "Added scope", f"{s['added']} tickets",
                  help="Tickets in the sprint at **close** that were not in it at **start**: added during the "
                       "sprint (or after the start snapshot / sprint start)." + regla_a)
        resultado(k[2], "Removed from sprint", f"{s['removed']} tickets",
                  help="Committed at **start** but no longer in the sprint at **close**: taken out of the sprint "
                       "(e.g. moved by hand to the next sprint before closing) or no longer matching the filter. "
                       "They do not count as carry over, but they show as carried-in in the next sprint." + regla_r)
        if sin_cierre:
            k[3].metric("Blocked at start", f"{s['blocked_start']} tickets",
                        help="Blocked status category, Flagged, or a blocking label.")
        else:
            k[3].metric("Blocked", f"{s['blocked']} tickets", f"{s['blocked_start']} at start", delta_color="off",
                        help="At close: Blocked status category, Flagged, or a blocking label "
                             "(Settings → Statuses).")

        a, b = st.columns([3, 2])
        with a:
            if sin_cierre:
                st.subheader("Status at start")
                st.caption("How the commitment starts. The outcome will show with the close snapshot.")
            else:
                st.subheader("Commitment vs outcome")
                st.caption("Each bar is the total; the blocks show the status category of each ticket "
                           + ("to date." if intermedio else "at close.")
                           + " Blocked = flagged or in the Blocked category (and not yet in verification). "
                             "Very small blocks are listed under the chart.",
                           help="**Committed** = tickets in the start snapshot. **Added** = in the sprint at close "
                                "but not at start. **Removed from sprint** = committed but no longer in the sprint "
                                "at close.")
            compromiso_chart(rep["composicion"], corchetes=not sin_cierre, s=s)
        with b:
            st.subheader("Formulas")
            ftab = pd.DataFrame([{"Metric": f["nombre"], "Value": f["texto"],
                                  "Error": f["error"]} for f in rep["formulas"]])
            if not ftab["Error"].astype(bool).any():
                ftab = ftab.drop(columns="Error")
            st.dataframe(ftab, hide_index=True, use_container_width=True)
            st.caption(("Formulas are calculated at close. " if sin_cierre else "")
                       + "Edit or add formulas in :material/settings: Settings → Metrics & formulas.")
        if not sin_cierre:
            res = rep["detalle"]["resultado"].value_counts()
            st.caption(" · ".join(f"**{k}**: {v}" for k, v in res.items()))

    # ---------------------------------------------------------------- 2
    with tabs["By status"]:
        est = rep["estados"]
        if sin_cierre:
            bar_chart(list(est["category"]), {"Start": list(est["tickets_start"])}, unit=" tickets")
            st.dataframe(est[["category", "tickets_start"]], hide_index=True, use_container_width=True)
            st.caption("The start vs close comparison appears with the close snapshot.")
        else:
            bar_chart(list(est["category"]), {"Start": list(est["tickets_start"]),
                                              "Close": list(est["tickets_end"])}, unit=" tickets")
            vista = est.assign(pct_tickets_end=est["pct_tickets_end"] * 100) \
                       .rename(columns={"pct_tickets_end": "% tickets at close"})
            st.dataframe(vista, hide_index=True, use_container_width=True,
                         column_config={"% tickets at close": st.column_config.NumberColumn(format="%.1f%%")})
            transiciones_tab(rep)

    # ---------------------------------------------------------------- 3
    if "By component" in tabs:
        with tabs["By component"]:
            componentes_tab(rep["componentes"], sin_cierre)

    # ---------------------------------------------------------------- 4
    with tabs["Blockers"]:
        bl = rep["blockers"]
        k = st.columns(4)
        k[0].metric(f"Blocked {momento}", len(bl),
                    help=f"{momento.capitalize()}: Blocked status category, Flagged, or a blocking label (Settings → "
                         "Statuses). Tickets blocked earlier in the sprint are in Day by day, below.")
        k[1].metric("Blocked at start", s["blocked_start"])
        dias = pd.to_numeric(bl["Days blocked"], errors="coerce") if len(bl) else pd.Series(dtype=float)
        k[2].metric(f"Average days blocked {momento}", f"{dias.mean():.1f}" if dias.notna().any() else "—",
                    help=f"Only the tickets blocked {momento}: days since each one last became blocked (status, flag "
                         "or label), from the Jira history. — = none blocked " + momento + ".")
        k[3].metric(f"Max days blocked {momento}", f"{dias.max():.0f}" if dias.notna().any() else "—",
                    help=f"Only the tickets blocked {momento}. The longest during the whole sprint is in Day by day.")
        if bl.empty:
            st.success("No blockers in this snapshot", icon=":material/check_circle:")
        else:
            st.caption("You can fill in **Reason, Owning team, ETA and Next action** right here and save. "
                       "They are stored in data/notas_blockers.csv (Jira is not modified).")
            bl_v, cc = con_links(bl, config={"Days blocked": st.column_config.NumberColumn(format="%d d"),
                                             "Last comment": st.column_config.TextColumn(width="large")})
            edit = st.data_editor(
                bl_v, hide_index=True, use_container_width=True, key="blk_editor",
                disabled=[c for c in bl.columns if c not in ("Reason", "Owning team", "ETA", "Next action")],
                column_config=cc)
            if st.button("Save blocker notes", icon=":material/save:", type="primary"):
                save_notes(cfg, edit.assign(Ticket=sin_link(edit["Ticket"])).rename(columns={"Ticket": "key", "Reason": "razon_bloqueo",
                                                     "Owning team": "equipo_responsable",
                                                     "ETA": "eta", "Next action": "proxima_accion"}))
                st.success("Notes saved", icon=":material/check:")
                st.rerun()
            bar_chart(list(bl["Ticket"]), {"Days blocked": [float(x) if pd.notna(x) else 0 for x in bl["Days blocked"]]},
                      horizontal=True, height=max(220, 34 * len(bl)), unit=" days")
        por_dia_seccion(rep, "blocked", sin_cierre)

    # ---------------------------------------------------------------- 5
    with tabs["Verifying"]:
        vf = rep["verifying"]
        k = st.columns(4)
        k[0].metric(f"In verifying {momento}", len(vf),
                    help=f"{momento.capitalize()}: status in the Verifying category. Days are counted from when the "
                         "ticket last entered it (Jira history). Tickets in verifying earlier in the sprint are in "
                         "Day by day, below.")
        k[1].metric("In verifying at start", s["verifying_start"])
        dias = pd.to_numeric(vf["Days in verifying"], errors="coerce") if len(vf) else pd.Series(dtype=float)
        k[2].metric(f"Average days in verifying {momento}", f"{dias.mean():.1f}" if dias.notna().any() else "—",
                    help=f"Only the tickets in verifying {momento}. — = none in verifying {momento}.")
        k[3].metric(f"Max days in verifying {momento}", f"{dias.max():.0f}" if dias.notna().any() else "—",
                    help=f"Only the tickets in verifying {momento}. The longest during the whole sprint is in Day by "
                         "day.")
        if vf.empty:
            st.success("No tickets in verification in this snapshot", icon=":material/check_circle:")
        else:
            st.caption("Tickets whose status is in the **Verifying** category (:material/settings: Settings → Statuses). "
                       "*Days in verifying* counts from the last time the ticket entered that category.")
            dataframe_jira(vf, config={"Days in verifying": st.column_config.NumberColumn(format="%d d"),
                                       "Last comment": st.column_config.TextColumn(width="large")},
                           hide_index=True, use_container_width=True)
            bar_chart(list(vf["Ticket"]),
                      {"Days in verifying": [float(x) if pd.notna(x) else 0 for x in vf["Days in verifying"]]},
                      horizontal=True, height=max(220, 34 * len(vf)), unit=" days")
        por_dia_seccion(rep, "verifying", sin_cierre)

    # ---------------------------------------------------------------- 6
    with tabs["Carry over"]:
        co = rep["carry_over"]
        if sin_cierre:
            st.info("Carry over is calculated at sprint **close**: the tickets still in the sprint that did not "
                    "reach Done. With a **mid-sprint** snapshot you can see how it is going to date.", icon=":material/hourglass_top:")
            carry_in_tabla(rep["carry_in"], s)
        else:
            carry_over_tab(co, s, intermedio)
            with st.expander(f"Carry over brought in from previous sprints ({s['carry_in']} tickets)"):
                carry_in_tabla(rep["carry_in"], s)

    # ------------------------------------------------------------ history
    with tabs["history"]:
        historico_tab(lst, m)

    # --------------------------------------------------------------- detail
    with tabs["detail"]:
        d = detail_table(rep["detalle"])
        # entry / exit of the sprint: helps tell real added scope from tickets loaded right after the
        # start, and removed tickets from unfinished work moved by hand right before closing
        horas = pd.to_numeric(d["entered_hours_after_start"], errors="coerce")
        if horas.notna().any():
            st.caption(f"Tickets added after the start that entered the sprint within 1 h of the sprint start: "
                       f"**{int((horas <= 1).sum())}** · "
                       f"within 24 h: **{int((horas <= 24).sum())}** · later: **{int((horas > 24).sum())}** "
                       f"(of {int(horas.notna().sum())} with a known date).",
                       help="If many entered right after the start, they were probably part of the planning: set "
                            "the 24 h rule in Settings → Metrics & formulas so they count as committed (column "
                            "rule_24h shows which ones it moved).")
        salida = pd.to_datetime(d["left_sprint"].replace("", None), errors="coerce")
        t_fin = pd.to_datetime(s["cierre_ts"], errors="coerce")
        if salida.notna().any() and pd.notna(t_fin):
            antes = (t_fin - salida).dt.total_seconds() / 3600
            st.caption(f"Tickets taken out of the sprint in the last 24 h before closing: "
                       f"**{int((antes <= 24).sum())}** (of {int(salida.notna().sum())} with a known date).",
                       help="Unfinished tickets moved by hand to the next sprint just before closing. Without the "
                            "24 h rule they count as Removed (not carry over) and as carried-in in the next sprint; "
                            "set it in Settings → Metrics & formulas to count them as carry over.")
        filtro = st.multiselect("Outcome", sorted(d["outcome"].unique()), default=sorted(d["outcome"].unique()))
        dataframe_jira(d[d["outcome"].isin(filtro)], "ticket", {
                         "entered_sprint": st.column_config.TextColumn(
                             "entered_sprint", help="When the ticket entered the sprint (Jira history). Empty in "
                                                    "snapshots taken without the history."),
                         "entered_hours_after_start": st.column_config.NumberColumn(
                             "entered_hours_after_start", format="%.1f h",
                             help="Added tickets: hours between the sprint start in Jira (or the start snapshot) "
                                  "and their entry into the sprint."),
                         "rule_24h": st.column_config.TextColumn(
                             "rule_24h", help="Tickets the 24 h rule moved (Settings → Metrics & formulas)."),
                         "left_sprint": st.column_config.TextColumn(
                             "left_sprint", help="When the ticket was taken out of the sprint before it was "
                                                 "completed (rebuilt sprints only)."),
                     }, hide_index=True, use_container_width=True)


def _mostrar_dias(fig: go.Figure, tr: pd.DataFrame, ytitulo: str, height: int = 380, ultimos2: bool = False,
                  margen_der: int = 40):
    """Common look of the page-2 charts by working day: a dotted divider where a weekend was skipped and,
    optionally, the last 2 days shaded."""
    n, gris = len(tr), "rgba(128,128,128,.6)"
    if ultimos2 and n > 2:
        fig.add_vrect(x0=n - 2.5, x1=n - 0.5, fillcolor="rgba(128,128,128,.10)", line_width=0, layer="below")
        fig.add_annotation(x=n - 1.5, y=1, yref="paper", yanchor="top", text="last 2 days", showarrow=False,
                           font=dict(size=11, color=gris))
    fechas = pd.to_datetime(tr["date"])
    for i in range(1, n):
        if (fechas.iloc[i] - fechas.iloc[i - 1]).days > 1:
            fig.add_vline(x=i - 0.5, line=dict(color=gris, dash="dot", width=1))
            fig.add_annotation(x=i - 0.5, y=1, yref="paper", yanchor="bottom", text="weekend", showarrow=False,
                               font=dict(size=10, color=gris))
    fig.update_layout(height=height, margin=dict(l=10, r=margen_der, t=60, b=10),
                      legend=dict(orientation="h", y=1.12, x=0, yanchor="bottom", traceorder="normal"),
                      plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)", hovermode="x unified")
    fig.update_xaxes(type="category", showgrid=False)
    fig.update_yaxes(showgrid=True, gridcolor="rgba(128,128,128,.15)", zeroline=False, rangemode="tozero",
                     title_text=ytitulo)
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False})


def _lineas_dias(tr: pd.DataFrame, series: list[dict]) -> go.Figure:
    """Line chart by working day. Each series: {nombre, y, color, ancho=2.5, ideal=False, relleno=None,
    orden}. Drawn in list order (a wide total first stays underneath; a series with `relleno` (a fill color)
    shades the area down to the series drawn just before it); `orden` sets the legend order. Ideal series
    are dashed, without markers or labels; the others label only their last value, once per value."""
    x, n = list(tr["label"]), len(tr)
    fig, etiquetados = go.Figure(), set()
    for k, s in enumerate(series):
        y = [float(v) for v in s["y"]]
        ancho, ideal = s.get("ancho", 2.5), s.get("ideal", False)
        relleno = dict(fill="tonexty", fillcolor=s["relleno"]) if s.get("relleno") else {}
        if ideal:
            fig.add_scatter(x=x, y=y, name=s["nombre"], mode="lines", legendrank=s.get("orden", k) + 1000,
                            line=dict(color=s["color"], width=1.8, dash="dash"), opacity=.7,
                            hovertemplate=f"{s['nombre']}: %{{y:.1f}}<extra></extra>", **relleno)
            continue
        etiqueta = n and y[-1] not in etiquetados
        etiquetados.add(y[-1])
        fig.add_scatter(x=x, y=y, name=s["nombre"], mode="lines+markers+text",
                        text=[""] * (n - 1) + [f"{y[-1]:g}" if etiqueta else ""], textposition="middle right",
                        textfont=dict(color=s["color"], size=14), line=dict(color=s["color"], width=ancho),
                        marker=dict(size=9 if ancho > 3 else 5), cliponaxis=False, opacity=.7 if ancho > 3 else 1,
                        legendrank=s.get("orden", k), hovertemplate=f"{s['nombre']}: %{{y:.0f}}<extra></extra>",
                        **relleno)
    return fig


def _barras_dias(tr: pd.DataFrame, series: list[tuple], ytitulo: str, height: int = 340):
    """Grouped bars by working day, series = [(name, values, color, average per day)], with each average as
    a dashed line of the same color, labelled at its right end."""
    x, n = list(tr["label"]), len(tr)
    fig = go.Figure()
    for nombre, y, color, _ in series:
        y = [int(v) for v in y]
        fig.add_bar(x=x, y=y, name=nombre, marker_color=color, text=[v if v else "" for v in y],
                    textposition="outside", cliponaxis=False, hovertemplate=f"{nombre}: %{{y}}<extra></extra>")
    proms = [p for *_, p in series]
    for nombre, _, color, prom in series:
        fig.add_shape(type="line", x0=-0.5, x1=n - 0.5, y0=prom, y1=prom, line=dict(color=color, width=2, dash="dash"))
        arriba = prom >= max(proms)  # two close averages: the higher label goes up, the other down
        fig.add_annotation(x=n - 0.5, y=prom, xanchor="left", yanchor="bottom" if arriba else "top",
                           text=f"avg {prom:g}/day", showarrow=False, font=dict(size=12, color=color))
    fig.update_layout(barmode="group", bargap=0.3)
    _mostrar_dias(fig, tr, ytitulo, height, margen_der=90)


def transiciones_tab(rep: dict):
    """Page 2: on which working day tickets reached Ready for Acceptance, and went from it to Done (cumulative
    and per day, with the average per day), and how many were in each stage every day; with ideal lines."""
    st.subheader("When tickets reach Ready for Acceptance and Done",
                 help="Cumulative tickets by working day (Mon–Fri; Day 1 = the first working day of the sprint, up "
                      "to the close or mid-sprint snapshot; a move on a weekend counts on the next working day). "
                      "A line that stays flat and jumps at the end means late moves: Ready for Acceptance late = "
                      "the team sends work late; Done late = acceptance happens late. Each ticket counts once per "
                      "transition (its last time). The shaded area is the gap between the two lines (Δ): tickets "
                      "sent to acceptance and not accepted yet. Dashed lines = ideal: the same tickets sent evenly "
                      "every day and accepted one day later, so both lines stay close and meet at the end.")
    tr, res = rep.get("transiciones"), rep.get("transiciones_resumen") or {}
    if tr is None or not res.get("con_datos"):
        st.info("No transition dates in these snapshots. They come from the Jira history: snapshots taken from now "
                "on (with `carry_in_con_historial: true`) or rebuilt sprints.", icon=":material/info:")
        return
    a, b, n = res[TRANS_RFA], res[TRANS_DONE], res["n_dias"]
    ideal = ideales_transiciones(tr, res)
    pct = lambda x, n: f"{x / n:.0%}" if n else "—"
    k = st.columns(5)
    k[0].metric("Any → Ready for Acc.", a["total"],
                help="Reached Ready for Acceptance: tickets in the sprint at close whose last move into it (from any other "
                     "status) happened during the sprint." + (f" {a['antes']} more got there before the sprint "
                                                              "started." if a["antes"] else ""))
    k[1].metric("… in the last 2 days", pct(a["ultimos2"], a["total"]), f"{a['ultimos2']} tickets",
                delta_color="off", delta_arrow="off",
                help="Last 2 working days. A high share means the team sends work to acceptance at the end of the sprint.")
    k[2].metric("Accepted → Done", b["total"],
                help="Accepted: tickets whose last move from Ready for Acceptance to Done happened during the sprint."
                     + (f" {b['antes']} more before the sprint started." if b["antes"] else ""))
    k[3].metric("… in the last 2 days", pct(b["ultimos2"], b["total"]), f"{b['ultimos2']} tickets",
                delta_color="off", delta_arrow="off",
                help="Last 2 working days. A high share means acceptance (the customer) moves tickets to Done at the end.")
    k[4].metric("Days to accept", "—" if res["dias_rfa_done"] is None else res["dias_rfa_done"],
                help="Average working days (weekends not counted) from entering Ready for Acceptance to Done, for "
                     "tickets with both moves.")
    rfa, done = tr[TRANS_RFA].cumsum(), tr[TRANS_DONE].cumsum()
    delta = rfa - done
    lecturas = lecturas_transiciones(tr, res)  # one plain-language sentence per chart (same as the HTML)
    if "llegada" in lecturas:
        st.markdown(f":material/lightbulb: {lecturas['llegada']}")
    fig = _lineas_dias(tr, [
        # Done first so the shading of Any → Ready for Acceptance fills down to it (the gap)
        dict(nombre=TRANS_DONE, y=done, color=SERIES[1], orden=1),
        dict(nombre=TRANS_RFA, y=rfa, color=SERIES[0], orden=0, relleno="rgba(42,120,214,.13)"),
        dict(nombre=f"Ideal {TRANS_RFA}", y=ideal[TRANS_RFA], color=SERIES[0], ideal=True, orden=0),
        dict(nombre=f"Ideal {TRANS_DONE}", y=ideal[TRANS_DONE], color=SERIES[1], ideal=True, orden=1)])
    fig.add_scatter(x=list(tr["label"]), y=list(delta), name="Δ gap", mode="lines", line=dict(width=0),
                    showlegend=False, hovertemplate="Δ gap (sent, not accepted yet): %{y}<extra></extra>")
    if delta.iloc[-1]:  # bracket with the gap at the last day
        fig.add_annotation(x=n - 1, y=rfa.iloc[-1], ax=n - 1, ay=done.iloc[-1], xref="x", yref="y", axref="x",
                           ayref="y", text="", showarrow=True, arrowhead=0, arrowside="end+start",
                           arrowcolor="rgba(128,128,128,.8)", arrowwidth=1.5, standoff=6, startstandoff=6)
        fig.add_annotation(x=n - 1, y=(rfa.iloc[-1] + done.iloc[-1]) / 2, xanchor="left", xshift=28,
                           text=f"<b>Δ {delta.iloc[-1]:g}</b>", showarrow=False,
                           font=dict(size=13, color="rgba(128,128,128,1)"))
    _mostrar_dias(fig, tr, "tickets (cumulative)", ultimos2=True, margen_der=80)

    # flow: how many moved each day, against the sprint average
    st.subheader("Tickets moved to Ready for Acceptance and Done per day",
                 help="Tickets that moved into Ready for Acceptance and from it to Done on each working day (same "
                      "moves as the chart above, not cumulative). The dashed lines are the average per working day "
                      "of the sprint (total ÷ working days): days far above it are the peaks of the sprint.")
    st.markdown(f":material/lightbulb: {lecturas['por_dia']}")
    _barras_dias(tr, [(TRANS_RFA, tr[TRANS_RFA], SERIES[0], a["promedio"]),
                      (TRANS_DONE, tr[TRANS_DONE], SERIES[1], b["promedio"])], "tickets per day")

    # stock: tickets that WERE in Ready for Acceptance / Done each day
    st.subheader("Tickets in Ready for Acceptance and Done each day",
                 help="How many tickets were in Ready for Acceptance and in Done at the end of each working day (the "
                      "last day: at the moment of the snapshot). Unlike the charts above, a ticket counts every day it "
                      "stays there. Ready for Acceptance growing while Done stays flat means acceptance is not "
                      "keeping up; Done includes tickets that got there without going through Ready for Acceptance. "
                      "The green line is both together: all the work in the review stage. Dashed lines: the average "
                      "of tickets in Ready for Acceptance during the sprint, and the ideal for Done, growing evenly "
                      "up to everything that was in the review stage at the close (all of it accepted).")
    if not res.get("con_historial"):
        st.info("No status history in these snapshots: it comes from snapshots taken from now on or sprints "
                "rebuilt again.", icon=":material/info:")
        return
    st.markdown(f":material/lightbulb: {lecturas['en_estado']}")
    fig = _lineas_dias(tr, [
        dict(nombre="Total in review stage", y=tr[EN_TOTAL], color=VERDE, ancho=7),
        dict(nombre=EN_RFA, y=tr[EN_RFA], color=SERIES[0]),
        dict(nombre=EN_DONE, y=tr[EN_DONE], color=SERIES[1]),
        dict(nombre=f"Average {EN_RFA} ({ideal[EN_RFA][0]:g})", y=ideal[EN_RFA], color=SERIES[0], ideal=True,
             orden=1),
        dict(nombre=f"Ideal {EN_DONE}", y=ideal[EN_DONE], color=SERIES[1], ideal=True, orden=2)])
    _mostrar_dias(fig, tr, "tickets", height=380)


POR_DIA_TXT = {"blocked": ("blocked", "Days blocked", SERIES[7]),
               "verifying": ("in verifying", "Days in verifying", SERIES[0])}


def por_dia_seccion(rep: dict, clave: str, sin_cierre: bool):
    """Pages 4 and 5: which tickets were blocked / in verifying at the end of each working day, with a day
    slider, the count per day and the ticket × day grid (same data as the HTML report)."""
    estado, col_dias, color = POR_DIA_TXT[clave]
    st.subheader("Day by day",
                 help=f"Tickets {estado} at the end of each working day of the sprint (Mon–Fri; the last day: at "
                      "the moment of the snapshot), from each ticket's Jira history. Only tickets in the sprint at "
                      f"close, from the moment they entered it. *{col_dias}* counts calendar days, like the table "
                      "above.")
    pdia = rep.get("por_dia") or {}
    df = pdia.get(clave)
    if sin_cierre:
        st.info("The day-by-day view shows with the close or mid-sprint snapshot.", icon=":material/hourglass_top:")
        return
    if df is None:
        st.info("No history in these snapshots: it comes from snapshots taken from now on (with "
                "`carry_in_con_historial: true`) or sprints rebuilt again.", icon=":material/info:")
        return
    if df.empty:
        st.success(f"No ticket was {estado} on any day of the sprint", icon=":material/check_circle:")
        return
    dias, fechas = pdia["dias"], pdia["fechas"]
    etiquetas = [f"{d} · {f}" for d, f in zip(dias, fechas)]
    # whole sprint (does not change with the slider)
    r = resumen_por_dia(pdia, clave)
    st.markdown("**Whole sprint**")
    k = st.columns(4)
    k[0].metric(f"{estado.capitalize()} at some point", f"{r['tickets']} tickets",
                help=f"Tickets {estado} at the end of at least one working day of the sprint, even if they were "
                     "no longer at close.")
    k[1].metric("Most at once", r["a_la_vez"], r["dia_a_la_vez"], delta_color="off", delta_arrow="off",
                help=f"The most tickets {estado} at the end of the same day.")
    k[2].metric(f"Longest {col_dias.lower()}", "—" if r["max_dias"] is None else f"{r['max_dias']} d",
                f"{r['ticket_max']} · {r['dia_max']}", delta_color="off", delta_arrow="off",
                help=f"The most {col_dias.lower()} any ticket reached during the sprint (calendar days, counted from "
                     "when it last entered that state, even before the sprint), and on which day.")
    k[3].metric(f"Average longest {col_dias.lower()}", f"{r['promedio_max']:g} d",
                help="Average, over those tickets, of the most days each one reached.")
    st.markdown("**By day**")
    sel = st.select_slider("Day", etiquetas, value=etiquetas[-1], key=f"por_dia_{clave}",
                           help="Move it to see the tickets of each day.")
    i = etiquetas.index(sel)
    activos = df[dias].notna()
    conteo = activos.sum()
    fig = go.Figure(go.Bar(x=etiquetas, y=list(conteo), text=list(conteo), textposition="outside", cliponaxis=False,
                           marker=dict(color=color, opacity=[1 if k == i else .35 for k in range(len(dias))]),
                           hovertemplate=f"%{{x}}: %{{y}} tickets {estado}<extra></extra>"))
    fig.update_layout(height=200, margin=dict(l=10, r=10, t=20, b=10), plot_bgcolor="rgba(0,0,0,0)",
                      paper_bgcolor="rgba(0,0,0,0)", bargap=0.35)
    fig.update_xaxes(type="category", showgrid=False, tickvals=etiquetas, ticktext=[f"{d}<br>{f}" for d, f in zip(dias, fechas)])
    fig.update_yaxes(showgrid=True, gridcolor="rgba(128,128,128,.15)", zeroline=False, title_text="tickets",
                     rangemode="tozero")
    st.plotly_chart(fig, use_container_width=True, config={"displayModeBar": False}, key=f"por_dia_fig_{clave}")

    hoy = activos[dias[i]]
    antes = activos[dias[i - 1]] if i else (df[dias[0]] > 0).fillna(False)  # day 1: already in that state before it
    k = st.columns(4)
    k[0].metric(f"{estado.capitalize()} that day", int(hoy.sum()))
    k[1].metric("Entered that day", int((hoy & ~antes).sum()),
                help=f"{estado.capitalize()} at the end of this day but not of the previous one.")
    k[2].metric("Left that day", int((antes & ~hoy).sum()) if i else 0,
                help=f"{estado.capitalize()} at the end of the previous day but not of this one.")
    k[3].metric(f"Max {col_dias.lower()} that day", f"{int(df.loc[hoy, dias[i]].max())}" if hoy.any() else "—")
    if not hoy.any():
        st.success(f"No tickets {estado} that day", icon=":material/check_circle:")
    else:
        # since which sprint day it has been in that state without a break
        desde = []
        for idx in df.index[hoy]:
            j = i
            while j > 0 and activos.at[idx, dias[j - 1]]:
                j -= 1
            desde.append(f"{dias[j]} · {fechas[j]}" + (" or before" if j == 0 and df.at[idx, dias[0]] > 0 else ""))
        tabla = df.loc[hoy, ["Ticket", "Summary"]].assign(**{col_dias: df.loc[hoy, dias[i]].astype(int).values,
                                                             "Since": desde})
        cc = {col_dias: st.column_config.NumberColumn(format="%d d")}
        if pdia.get("con_comentarios"):
            # last comment of each ticket as of that day (author: text), and whether it was written that day
            com = [comentario_del_dia(pdia, t, i) for t in tabla["Ticket"]]
            tabla["Last comment"] = [f"{c['autor']}: {c['texto']}" if c and c["autor"] else c["texto"] if c else ""
                                     for c in com]
            tabla["Comment date"] = [c["t"].strftime("%a %d %b %H:%M") if c else "" for c in com]
            tabla["New that day"] = [("Yes" if c["n_dia"] == 1 else f"Yes ({c['n_dia']})") if c and c["nuevo"] else ""
                                     for c in com]
            cc["Last comment"] = st.column_config.TextColumn(width="large",
                                                             help="Latest comment of the ticket up to the end of that day.")
            cc["New that day"] = st.column_config.TextColumn(help="A comment was written that day (how many).")
            nuevos = sum(1 for c in com if c and c["nuevo"])
            st.caption(f"**{nuevos}** of these {len(com)} tickets got a comment that day."
                       + (f" {sum(1 for c in com if not c)} have no comment yet." if any(c is None for c in com) else ""))
        dataframe_jira(tabla.sort_values(col_dias, ascending=False), config=cc,
                       hide_index=True, use_container_width=True)
    if not pdia.get("con_comentarios"):
        st.caption("The last comment of each day comes from snapshots taken from now on or sprints rebuilt again.")
    with st.expander(f"All days: tickets {estado} by day (ticket × day)"):
        st.caption(f"Each cell: {col_dias.lower()} at the end of that day; empty = not {estado}."
                   + (" **Bold, underlined** = a comment was written that day." if pdia.get("con_comentarios") else ""))
        grid, cc = con_links(df.rename(columns=dict(zip(dias, etiquetas))))
        nuevo = pd.DataFrame("", index=df.index, columns=grid.columns)
        for idx in df.index:
            for k, e in enumerate(etiquetas):
                c = comentario_del_dia(pdia, df.at[idx, "Ticket"], k) if pd.notna(df.at[idx, dias[k]]) else None
                if c and c["nuevo"]:
                    nuevo.at[idx, e] = "font-weight: 700; text-decoration: underline"
        st.dataframe(grid.style.map(lambda v: "" if pd.isna(v) else f"background-color: {color}38", subset=etiquetas)
                     .apply(lambda _: nuevo, axis=None),
                     hide_index=True, use_container_width=True, column_config=cc)


def componentes_tab(comp: pd.DataFrame, sin_cierre: bool):
    if comp.empty:
        st.info("No component data.")
    elif sin_cierre:
        bar_chart(list(comp["component"]), {"Committed": list(comp["committed_tickets"]),
                                            "Blocked": list(comp["blocked_tickets"])}, unit=" tickets")
        st.dataframe(comp, hide_index=True, use_container_width=True)
        st.caption("Say/Do, delivered and carry over by component appear with the close snapshot.")
    else:
        cols = st.columns(len(comp))
        for i, (_, r) in enumerate(comp.iterrows()):
            with cols[i]:
                st.markdown(f"#### {r['component']}")
                st.metric("Say/Do", pct(r["say_do"]))
                st.metric("Engineering", pct(r["engineering_ratio"]))
                st.caption(f"{r['committed_tickets']} committed tickets · {r['blocked_tickets']} blocked")
        bar_chart(list(comp["component"]), {
            "Committed": list(comp["committed_tickets"]), "Delivered": list(comp["delivered_tickets"]),
            "Carry over": list(comp["carry_over_tickets"]), "Added": list(comp["added_tickets"])},
            unit=" tickets")
        st.dataframe(comp, hide_index=True, use_container_width=True, column_config={
            "say_do": st.column_config.NumberColumn("Say/Do", format="%.2f"),
            "engineering_ratio": st.column_config.NumberColumn("Engineering", format="%.2f")})


def carry_in_tabla(ci: pd.DataFrame, s: dict):
    """Committed tickets that were already in previous sprints (blocker-style table)."""
    k = st.columns(4)
    k[0].metric("Carried-in carry over", f"{len(ci)} tickets",
                help="Committed tickets that were already in a previous sprint while it was active "
                     "(Jira Sprint field + its history). Includes tickets removed by hand from the previous "
                     "sprint and tickets that were delivered there but stayed open (e.g. Ready for Acceptance).")
    k[1].metric("% of commitment", pct(len(ci) / s["committed"]) if s["committed"] else "—")
    k[2].metric("Carried 3+ sprints", int((ci["Sprints carried"] >= 3).sum()) if len(ci) else 0,
                help="Sprints carried = this sprint + the distinct previous sprints (normalized names).")
    k[3].metric("Blocked at start", int((ci["Blocked at start"] == "Yes").sum()) if len(ci) else 0)
    if ci.empty:
        st.success("No committed ticket comes from a previous sprint", icon=":material/check_circle:")
        return
    dataframe_jira(ci, config={"Summary": st.column_config.TextColumn(width="large"),
                               "Previous sprints": st.column_config.TextColumn(width="medium")},
                   hide_index=True, use_container_width=True)


def carry_over_tab(co: pd.DataFrame, s: dict, intermedio: bool):
    if intermedio:
        st.caption("To date (mid-sprint snapshot): tickets that are still not Done today.")
    k = st.columns(4)
    k[0].metric("Tickets in carry over", len(co),
                help="In the sprint at close and not delivered (committed + added). Tickets removed from the "
                     "sprint before closing are not here: see Removed from sprint.")
    k[1].metric("From the commitment", s["carry_over_committed"],
                help="Carry over that was in the start snapshot (used by Carry over %).")
    k[2].metric("% of commitment", pct(s["carry_over_committed"] / s["committed"]) if s["committed"] else "—")
    k[3].metric("Carried 2+ sprints", int((co["Sprints carried"] > 1).sum()) if len(co) else 0)
    if co.empty:
        return
    con_comp = "Component" in co
    a, b, c = st.columns(3) if con_comp else (lambda x: (x[0], None, x[1]))(st.columns(2))
    with a:
        st.markdown("**By reason (tickets)**")
        x = co.groupby("Reason")["Ticket"].count().sort_values(ascending=False)
        bar_chart(list(x.index), {"tickets": list(x.values)}, horizontal=True, height=260)
    if con_comp:
        with b:
            st.markdown("**By component (tickets)**")
            x = co.groupby("Component")["Ticket"].count()
            bar_chart(list(x.index), {"tickets": list(x.values)}, horizontal=True, height=260)
    with c:
        st.markdown("**Age (# sprints)**")
        x = co.groupby("Sprints carried")["Ticket"].count()
        bar_chart([f"{i} sprint(s)" for i in x.index], {"tickets": list(x.values)}, height=260)
    dataframe_jira(co, hide_index=True, use_container_width=True)


def carry_over_por_sprint_chart(h: pd.DataFrame):
    """Carry over of each sprint: the part from the commitment + the part from added scope."""
    comp = list(h["carry_over_committed"])
    agregado = [t - c for t, c in zip(h["carry_over"], comp)]
    tasa = [c / n if n else None for c, n in zip(comp, h["committed"])]
    superficie = _surface()
    fig = go.Figure()
    for name, vals, color in (("From commitment", comp, "#2a78d6"), ("From added scope", agregado, "#86b6ef")):
        fig.add_bar(name=name, x=list(h["sprint"]), y=vals, marker=dict(color=color, line=dict(color=superficie, width=2)),
                    hovertemplate=f"%{{x}}<br>{name}: %{{y}} tickets<extra></extra>")
    for x, total, r in zip(h["sprint"], h["carry_over"], tasa):
        fig.add_annotation(x=x, y=total, text=f"<b>{total}</b>" + (f" · {r:.0%} of commitment" if r is not None else ""),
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
        st.info("At least one sprint with a start and a close snapshot is needed.")
        return
    todos = list(h["sprint"])  # chronological order
    sel = st.multiselect("Sprints to compare", todos, default=todos[-8:], key="hist_sprints",
                         help="Choose which sprints to show in the charts and table of this tab.")
    h = h[h["sprint"].isin(sel)]
    if h.empty:
        st.info("Choose at least one sprint.")
        return

    st.subheader("Carry over by sprint")
    carry_over_por_sprint_chart(h)

    st.subheader("Say/Do and Engineering delivery")
    fig = go.Figure()
    for i, (col, name) in enumerate([("say_do_ratio", "Say/Do"),
                                     ("engineering_delivery_ratio", "Engineering delivery")]):
        if col in h:
            fig.add_scatter(x=h["sprint"], y=h[col], name=name, mode="lines+markers+text",
                            line=dict(color=SERIES[i], width=2), marker=dict(size=8),
                            text=[pct(v) for v in h[col]], textposition="top center")
    fig.add_hline(y=m.get("meta_say_do", .8), line_dash="dot", line_color="gray",
                  annotation_text="Say/Do target")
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
#  EXTRACTION
# ========================================================================
@st.cache_data(ttl=600, show_spinner="Looking up sprints in Jira…")
def _sprints_abiertos(cfg_yaml: str) -> tuple[list[dict], int]:
    return sprints_abiertos_filtro(yaml.safe_load(cfg_yaml))


@st.cache_data(ttl=600, show_spinner="Looking up the sprints of the team's boards…")
def _sprints_reconstruibles(cfg_yaml: str) -> list[dict]:
    return sprints_reconstruibles(yaml.safe_load(cfg_yaml), catalogo=_catalogo(cfg_yaml))


def selector_sprint() -> tuple[str | None, list[dict] | None]:
    """(snapshot name, Jira sprints to include). The Jira sprints are the open ones (active / future)
    of the filter's tickets, one by one (not grouped by name), so teams with unnormalized names or
    sprints left open can choose exactly what goes into the snapshot. None = the whole filter."""
    OTRO = "Type another name…"
    estado_txt = {"active": "active", "future": "future"}
    usa_comodin = "{sprint}" in (cfg.get("jira", {}).get("jql") or "")
    guardados = [n for n in list_snapshots(cfg)["sprint"].drop_duplicates() if not str(n).startswith("DEMO")]

    abiertos, sin_sprint, aviso = [], 0, ""
    if not env_ok():
        aviso = "No credentials: sprints cannot be loaded from Jira."
    elif usa_comodin:
        aviso = "Your JQL uses {sprint}, so a sprint name must be chosen (Jira cannot be queried without it)."
    else:
        try:
            abiertos, sin_sprint = _sprints_abiertos(yaml.safe_dump(cfg, allow_unicode=True))
        except Exception as e:
            aviso = f"Could not load sprints from Jira: {e}"

    elegidos = None
    if abiertos:
        modo = cfg.get("jira", {}).get("sprints_auto", "todos")
        por_id = {s["id"]: s for s in abiertos}
        default = [s["id"] for s in seleccion_auto(abiertos, modo)]
        ids = st.multiselect(
            "Jira sprints to include", list(por_id), default=default,
            format_func=lambda i: f"{por_id[i]['name']} · {estado_txt.get(por_id[i]['state'], por_id[i]['state'])}"
                                  f" · {por_id[i]['tickets']} tickets",
            help="Open sprints (active / future) of your filter's tickets, as they are named in Jira. Only the "
                 "filter's tickets in the chosen sprints go into the snapshot; leave out old sprints the team "
                 "never closed. Default: the team's choice for scheduled runs (below).")
        if not ids:
            st.warning("Choose at least one sprint.", icon=":material/warning:")
        elif set(ids) != set(por_id) or modo != "todos":
            elegidos = [por_id[i] for i in ids]
            if sin_sprint:
                st.caption(f":material/info: {sin_sprint} ticket(s) of the filter have no open sprint and are left out.")
        col_nombre, col_modo = st.columns(2)
        nuevo_modo = col_modo.selectbox("Scheduled runs (and default above) take", list(MODOS_SPRINTS_AUTO),
                                  index=list(MODOS_SPRINTS_AUTO).index(modo) if modo in MODOS_SPRINTS_AUTO else 0,
                                  format_func=MODOS_SPRINTS_AUTO.get,
                                  help="What `extract.py` takes when nobody chooses (Windows scheduled tasks). "
                                       "**Only the newest active sprint** suits teams that leave old sprints open. "
                                       "Saved for this team.")
        if nuevo_modo != modo:
            cfg.setdefault("jira", {})["sprints_auto"] = nuevo_modo
            save_config(cfg)
            st.rerun()
        if not ids:
            return None, []
    else:
        col_nombre = st.container()

    # snapshot name: the chosen active Jira sprint with the most tickets (normalized), or an existing / typed one
    base = elegidos or abiertos
    sugeridos = list(dict.fromkeys(s["normalizado"] for s in sorted(
        base, key=lambda s: (s["state"] != "active", -s.get("tickets", 0),
                             -(int(s["id"]) if str(s["id"]).isdigit() else 0)))))
    opciones = {n: n for n in sugeridos}
    if not abiertos and not usa_comodin:
        opciones = {"Detect the active sprint automatically": None}
    for n in guardados:
        opciones.setdefault(f"{n} · already has snapshots", n)
    opciones[OTRO] = OTRO
    elegido = col_nombre.selectbox("Snapshot name", list(opciones),
                           help="Name the snapshot is saved under (the sprint in the report). Use the same name for "
                                "the start, mid-sprint and close snapshots of a sprint.")
    if aviso:
        st.caption(f":material/warning: {aviso}")
    if abiertos and st.button("Refresh sprint list", icon=":material/refresh:", key="refrescar_sprints"):
        _sprints_abiertos.clear()
        st.rerun()
    nombre = opciones[elegido]
    if nombre == OTRO:
        nombre = col_nombre.text_input("Sprint name", placeholder="PI34.1").strip() or None
    return nombre, elegidos


@st.cache_data(ttl=600, show_spinner="Reading the filter's JQL from Jira…")
def _jql_filtro(cfg_yaml: str) -> tuple[str, str]:
    c = yaml.safe_load(cfg_yaml)
    return jql_filtro(c, client_from_env(c))


@st.cache_data(ttl=600, show_spinner="Reading the sprints of the team's boards…")
def _catalogo(cfg_yaml: str) -> dict:
    c = yaml.safe_load(cfg_yaml)
    return catalogo_sprints(c, client_from_env(c), log=lambda *_: None)


def _limpiar_caches():
    for f in (_jql_filtro, _catalogo, _sprints_abiertos, _sprints_reconstruibles):
        f.clear()


def jql_extraccion() -> tuple[str | None, str]:
    """(JQL used by the extraction, where it comes from); JQL None if it cannot be shown."""
    if (cfg.get("jira", {}).get("jql") or "").strip():
        return cfg["jira"]["jql"].strip(), "JQL in the settings"
    if not parse_filter_id(cfg.get("jira", {}).get("filtro_id", "")):
        return None, "No filter yet: set one below."
    if not env_ok():
        return None, f"filter = {parse_filter_id(cfg['jira']['filtro_id'])} (no credentials to read its JQL)"
    try:
        return _jql_filtro(yaml.safe_dump(cfg, allow_unicode=True))
    except Exception as e:
        return None, f"filter = {parse_filter_id(cfg['jira']['filtro_id'])} (could not read its JQL: {e})"


def seccion_filtro():
    """Filter selection + preview (moved here from Settings)."""
    jql, origen = jql_extraccion()
    st.markdown(f"**Extraction JQL** · {origen}")
    if jql:
        st.code(jql, language="sql")
    with st.expander("Change filter / preview results", icon=":material/edit:", expanded=jql is None):
        st.markdown("Paste the **filter number** or the **full link** (e.g. `https://...issues/?filter=12345`). "
                    "If you fill in the JQL, it takes priority over the filter. `{sprint}` in the JQL is replaced "
                    "by the chosen sprint name.")
        fid = st.text_input("Filter (ID or link)", cfg["jira"].get("filtro_id", ""))
        if fid:
            st.caption(f"Detected ID: **{parse_filter_id(fid) or ':material/close: no number found'}**")
        jql_txt = st.text_area("JQL (optional)", cfg["jira"].get("jql", ""), height=90,
                               placeholder='project = QA AND sprint in openSprints()   or   sprint = "{sprint}"')
        ps = st.number_input("Tickets per page", 10, 500, int(cfg["jira"].get("page_size", 100)), step=10)
        a, b = st.columns(2)
        if a.button("Save filter", icon=":material/save:", type="primary"):
            cfg["jira"]["filtro_id"] = parse_filter_id(fid)
            cfg["jira"]["jql"], cfg["jira"]["page_size"] = jql_txt.strip(), int(ps)
            save_config(cfg)
            _limpiar_caches()
            st.rerun()
        if b.button("Preview results", icon=":material/visibility:", disabled=not env_ok()):
            try:
                tmp = dict(cfg, jira=dict(cfg["jira"], filtro_id=parse_filter_id(fid), jql=jql_txt.strip()))
                cli = client_from_env(tmp)
                q = build_jql(tmp, "SPRINT")
                if not jql_txt.strip() and parse_filter_id(fid):
                    try:
                        info = cli.filter_info(parse_filter_id(fid))
                        st.info(f"Filter **{info.get('name')}** → `{info.get('jql')}`")
                    except Exception:
                        pass
                issues = cli.search(q, requested_fields(tmp), 100)
                df = normalize(issues, tmp, datetime.now())
                st.success(f"{len(df)} tickets")
                cols_prev = ["key", "summary", "issue_type", "status", "categoria"] \
                    + (["componente"] if uses_components(tmp) else []) + ["sprint_actual", "bloqueado"]
                st.dataframe(df[cols_prev].head(200)
                             .rename(columns={"categoria": "category", "componente": "component",
                                              "sprint_actual": "current_sprint", "bloqueado": "blocked"}),
                             hide_index=True, use_container_width=True)
            except Exception as e:
                st.error(str(e))
    return jql


def pagina_extraccion():
    st.title(":material/cloud_download: Extraction from Jira")
    if not env_ok():
        st.error("Missing credentials. Go to :material/settings: Settings → Connection.")
    jql_base = seccion_filtro()

    st.subheader("Snapshot")
    tipo = st.radio("Snapshot type", ["inicio", "cierre", "intermedio"], horizontal=True, format_func=tipo_txt,
                    help="**Weekly flow:** 1) **start** (Tuesday 9:00) = the commitment. "
                         "2) optional **mid-sprint** snapshots to follow progress. "
                         "3) **close** (next Tuesday 17:30) = the outcome, taken *before* closing the sprint "
                         "in Jira if your filter uses `openSprints()`. The report compares start and close; "
                         "the Power BI CSVs update automatically. Everything is counted in tickets.")
    sprint, sprints_jira = selector_sprint()
    ir = st.button("Run extraction", icon=":material/play_arrow:", type="primary",
                   disabled=not env_ok() or sprints_jira == [])
    if ir:
        logs = []
        with st.status("Extracting from Jira...", expanded=True) as stt:
            try:
                df, path = extract(cfg, tipo, sprint, log=lambda t: (logs.append(t), st.write(t)),
                                  sprints_jira=sprints_jira)
                export_powerbi(cfg)
                stt.update(label=f"Done: {len(df)} tickets · {os.path.basename(path)}", state="complete")
            except Exception as e:
                stt.update(label="Extraction error", state="error")
                st.exception(e)

    st.subheader("Rebuild from Jira history")
    st.caption("For sprints without snapshots taken on time: the start and close are rebuilt from each ticket's "
               "changelog (Sprint field, status, assignee, Flagged and labels) at the date the sprint was started "
               "and completed in Jira. Real snapshots are preferred whenever they exist. Takes about one Jira "
               "call per ticket.")
    if env_ok():
        cfg_yaml = yaml.safe_dump(cfg, allow_unicode=True)
        try:
            catalogo = _catalogo(cfg_yaml)
            reconstruibles = _sprints_reconstruibles(cfg_yaml)
        except Exception as e:
            catalogo, reconstruibles = {}, []
            st.caption(f":material/warning: Could not load the sprints of the team's boards: {e}")
        if reconstruibles:
            fmt = lambda t: t.strftime("%Y-%m-%d") if t is not None else "…"
            opts_r = {f"{s['name']} · {fmt(s['start'])} → {fmt(s['complete'])}"
                      + (" · active (start only)" if s["state"] == "active" else ""): s["name"]
                      for s in reconstruibles}
            rc = cfg.get("reconstruccion", {}) or {}
            c1, c2 = st.columns([3, 1])
            modo = c1.radio("Match the Jira sprints of each sprint by", list(MODOS_GRUPO), horizontal=True,
                            format_func=MODOS_GRUPO.get, key="rebuild_modo",
                            index=list(MODOS_GRUPO).index(rc.get("agrupar_por", "nombre"))
                            if rc.get("agrupar_por", "nombre") in MODOS_GRUPO else 0,
                            help="Normalized name: QA - PI39.4 and PI39.4 Automation are one sprint. "
                                 "+ dates: also sprints of other boards with another name whose start and end "
                                 "are within the tolerance.")
            tol = c2.number_input("Tolerance (days)", 0, 14, int(rc.get("tolerancia_dias", 2)),
                                  key="rebuild_tol", disabled=modo != "fechas")
            st.caption("The 24 h rule (added right after the start → committed, removed right before closing → "
                       "carry over) is set in Settings → Metrics & formulas and applies to rebuilt sprints too.")
            elegidos = st.multiselect("Sprints to rebuild", list(opts_r), key="rebuild_sel")
            if jql_base is None:
                st.warning("The filter's JQL is not available: the rebuild would use only `sprint in (<IDs>)`, "
                           "without the rest of your filter (see the Filter section above).")
            for e in elegidos:  # JQL preview: the filter with its Sprint condition replaced by these IDs
                grupo = sprints_del_grupo(cfg, catalogo, opts_r[e], modo, tol)
                st.markdown(f"**{opts_r[e]}** · {len(grupo)} Jira sprint(s): " + ", ".join(
                    f"{s['name']} (id {s['id']}, {fmt(s['start'])} → {fmt(s['complete'] or s['end'])})" for s in grupo))
                st.code(armar_jql_reconstruccion(cfg, jql_base, grupo), language="sql")
            if st.button("Rebuild", icon=":material/history:", disabled=not elegidos):
                with st.status("Rebuilding from the Jira history...", expanded=True) as stt:
                    try:
                        cfg_r = dict(cfg, reconstruccion=dict(rc, tolerancia_dias=int(tol)))
                        for e in elegidos:
                            st.write(f"**{opts_r[e]}**")
                            reconstruir(cfg_r, opts_r[e], log=st.write, modo=modo, catalogo=catalogo)
                        export_powerbi(cfg)
                        stt.update(label=f"Done: {len(elegidos)} sprint(s) rebuilt", state="complete")
                    except Exception as ex:
                        stt.update(label="Rebuild error", state="error")
                        st.exception(ex)
            if st.button("Refresh board sprints", icon=":material/refresh:", key="refrescar_reconstruibles"):
                _limpiar_caches()
                st.rerun()
    else:
        st.caption("Missing credentials. Go to :material/settings: Settings → Connection.")

    st.subheader("Saved snapshots")
    lst = list_snapshots(cfg)
    if lst.empty:
        st.caption("None yet.")
    else:
        # one folder per sprint (latest sprint first and open), split into taken on time / rebuilt
        orden = lst.assign(fecha=lst["fecha"].astype(str)).groupby("sprint")["fecha"].max() \
                   .sort_values(ascending=False).index
        fuentes = {"snapshot": ("Taken on time", ":material/photo_camera:"),
                   FUENTE_CHANGELOG: ("Rebuilt from Jira history", ":material/history:")}
        for i, sp in enumerate(orden):
            g = lst[lst["sprint"] == sp]
            partes = [f"{(g['fuente'] == f).sum()} {txt.split()[0].lower()}" for f, (txt, _) in fuentes.items()
                      if (g["fuente"] == f).any()]
            with st.expander(f"{sp} · {len(g)} snapshot(s) ({', '.join(partes)}) · latest {str(g['fecha'].max())[:16]}",
                             icon=":material/folder:", expanded=i == 0):
                for f, (txt, icono) in fuentes.items():
                    sub = g[g["fuente"] == f].sort_values("fecha")
                    if sub.empty:
                        continue
                    st.markdown(f"{icono} **{txt}**")
                    st.dataframe(sub.assign(tipo=sub["tipo"].map(tipo_txt))[["tipo", "fecha", "tickets"]]
                                 .rename(columns={"tipo": "type", "fecha": "date"}),
                                 hide_index=True, use_container_width=True)
        with st.expander("Delete a snapshot", icon=":material/delete:"):
            sp_del = st.selectbox("Sprint", list(orden), key="borrar_sprint")
            g = lst[lst["sprint"] == sp_del].sort_values("fecha")
            opts = {f"{tipo_txt(r['tipo'])} · {r['fecha']}"
                    + (" · from Jira history" if r["fuente"] == FUENTE_CHANGELOG else ""): r["archivo"]
                    for _, r in g.iterrows()}
            sel = st.selectbox("Snapshot", list(opts))
            ok = st.checkbox("I confirm I want to delete it (cannot be undone)")
            if st.button("Delete", disabled=not ok):
                os.remove(opts[sel])
                export_powerbi(cfg)  # the Power BI CSVs must not keep the deleted snapshot
                st.rerun()

    st.subheader("Power BI")
    out = data_dir(cfg) / "powerbi"
    st.caption(f"The CSVs are regenerated after each extraction in: `{out}` (this team) and "
               f"`{data_root(cfg) / 'powerbi'}` (every team stacked, with `team_id` and `team` columns). "
               "In Power BI: Get data → Folder (or Text/CSV), point to that path, then 'Refresh'.")
    if st.button("Regenerate Power BI CSVs", icon=":material/sync:"):
        files = export_powerbi(cfg)
        st.success(f"{len(files)} files generated")
    if out.exists():
        cols = st.columns(5)
        for i, p in enumerate(sorted(out.glob("*.csv"))):
            cols[i % 5].download_button(p.name, p.read_bytes(), p.name, "text/csv", key=f"pbi_{p.name}")

    st.subheader("Sample data")
    c1, c2 = st.columns(2)
    if c1.button("Generate 4 demo sprints"):
        demo.generate(cfg)
        export_powerbi(cfg)
        st.rerun()
    if c2.button("Delete demo sprints"):
        for p in (lambda l: l[l["sprint"].astype(str).str.startswith("DEMO")])(list_snapshots(cfg))["archivo"]:
            os.remove(p)
        export_powerbi(cfg)
        st.rerun()

    st.subheader("Automatic scheduling")
    st.markdown(f"Configured schedule: **{cfg.get('horario', {}).get('inicio')}** (start) and "
                f"**{cfg.get('horario', {}).get('cierre')}** (close). To run it automatically:")
    st.code(f'powershell -ExecutionPolicy Bypass -File "{BASE_DIR / "scripts" / "schedule_windows.ps1"}"',
            language="powershell")
    st.caption("The scheduled tasks extract **every team** that has a filter (one run, one snapshot per team). "
               f"Only this team from the command line: `python extract.py close --team {equipo}`. "
               "Linux/Mac: see scripts/crontab.txt. Details in the README.")


# ========================================================================
#  SETTINGS
# ========================================================================
def pagina_config():
    st.title(":material/settings: Settings")
    c = cfg
    st.caption(f":material/groups: Team **{EQUIPOS.get(equipo, equipo)}**. The filter (Extraction page), "
               "components, board IDs and team name are saved for this team only; everything else is shared "
               "by all teams. To give one team its own value of a shared setting, add it under "
               f"`equipos.{equipo}` in Advanced YAML.")
    t = st.tabs(["Teams", "Connection", "Fields", "Statuses", "Components",
                 "Metrics & formulas", "General", "Advanced YAML"])

    with t[0]:
        equipos_tab()
    t = t[1:]

    # ---------------------------------------------------------- connection
    with t[0]:
        st.caption("Credentials are stored in the **.env** file in this folder (not in config.yaml).")
        tipo = st.radio("Jira type", ["cloud", "server"], horizontal=True,
                        index=0 if c["jira"].get("tipo", "cloud") == "cloud" else 1,
                        help="cloud = *.atlassian.net · server = Jira Server / Data Center on your network")
        url = st.text_input("Jira URL", env.get("JIRA_URL", ""), placeholder="https://yourcompany.atlassian.net")
        email = st.text_input("Email (Cloud) or username", env.get("JIRA_EMAIL", ""),
                              help="Leave empty on Server when using a Personal Access Token")
        token = st.text_input("API token / PAT", type="password",
                              placeholder="(one is already saved — leave empty to keep it)" if env.get("JIRA_TOKEN") else "")
        ssl = st.checkbox("Verify SSL certificate", c["jira"].get("verificar_ssl", True))
        app_pw = st.text_input("Web app password (optional)", type="password",
                               placeholder="(one is saved)" if env.get("APP_PASSWORD") else "no password")
        a, b = st.columns(2)
        if a.button("Save connection", icon=":material/save:", type="primary"):
            save_env({"JIRA_URL": url.strip().rstrip("/"), "JIRA_EMAIL": email.strip(),
                      "JIRA_TOKEN": token.strip() or None, "APP_PASSWORD": app_pw or None})
            c["jira"]["tipo"], c["jira"]["verificar_ssl"] = tipo, ssl
            guardar(c, "Connection saved (reload the page if you changed the password)")
        if b.button("Test connection", icon=":material/cable:"):
            try:
                me = client_from_env(c).myself()
                st.success(f"Connected as **{me.get('displayName', me.get('name'))}**")
            except Exception as e:
                st.error(str(e))

    # ------------------------------------------------------------ fields
    with t[1]:
        st.caption("Custom field IDs (customfield_XXXXX). Use the search below if you don't know them.")
        f = c.setdefault("campos", {})
        f.pop("story_points", None)  # no longer used: everything is measured in tickets
        labels = {"sprint": "Sprint", "flagged": "Flagged / Impediment",
                  "razon_bloqueo": "Block reason (optional)", "equipo_responsable": "Owning team (optional)",
                  "eta": "ETA (optional)", "proxima_accion": "Next action (optional)"}
        cols = st.columns(2)
        nuevos = {k: cols[i % 2].text_input(v, f.get(k, "") or "", key=f"campo_{k}")
                  for i, (k, v) in enumerate(labels.items())}
        if st.button("Save fields", icon=":material/save:", type="primary"):
            f.update({k: v.strip() for k, v in nuevos.items()})
            guardar(c)
        st.divider()
        busca = st.text_input(":material/search: Search Jira fields by name", placeholder="sprint, flag, team...")
        if st.button("Search fields"):
            try:
                fl = pd.DataFrame(client_from_env(c).fields())
                fl = fl[["id", "name", "custom"]] if "custom" in fl else fl[["id", "name"]]
                if busca:
                    fl = fl[fl["name"].str.contains(busca, case=False, na=False)]
                st.dataframe(fl.sort_values("name"), hide_index=True, use_container_width=True)
            except Exception as e:
                st.error(str(e))

    # ----------------------------------------------------------- statuses
    with t[2]:
        buckets = list(c.get("orden_categorias", []))
        st.caption("Map each Jira status to a report category. Only the statuses loaded with **Load statuses "
                   "found in the filter** are saved; statuses not in the table fall back to their Jira category.")
        cols_est = ["Jira status", "Jira category", "Category"]
        cat_jira_guardada = {str(k).lower(): v for k, v in (c.get("estados_jira") or {}).items()}
        if "estados_extra" in st.session_state:  # just loaded from the filter: replaces the saved list
            rows = st.session_state["estados_extra"]
            st.info(f"{len(rows)} statuses loaded from the workflows of the filter's projects. Review the "
                    "categories and press **Save statuses**.", icon=":material/info:")
            if st.session_state.get("estados_aviso"):
                st.warning(st.session_state["estados_aviso"])
        else:
            rows = [{"Jira status": s, "Jira category": cat_jira_guardada.get(str(s).lower(), ""), "Category": b}
                    for b, ss in (c.get("mapeo_estados") or {}).items() for s in ss or []]
        ed = st.data_editor(pd.DataFrame(rows, columns=cols_est), num_rows="fixed",
                            use_container_width=True, hide_index=True,
                            key=f"estados_ed_{equipo}_{st.session_state.get('estados_carga', 0)}",
                            column_config={
                                "Jira status": st.column_config.TextColumn(disabled=True),
                                "Jira category": st.column_config.TextColumn(
                                    disabled=True, help="Status category in Jira (informative): To Do, "
                                                        "In Progress or Done. Empty = not loaded yet."),
                                "Category": st.column_config.SelectboxColumn(
                                    "Report category", options=buckets, required=True)})
        a, b = st.columns(2)
        if b.button("Load statuses found in the filter", icon=":material/playlist_add:"):
            st.session_state.pop("estados_aviso", None)
            try:
                cli = client_from_env(c)
                issues = cli.search(build_jql(c, "SPRINT"), ["status", "project", "issuetype"], 100)
                actual = status_lookup(c)
                por_nombre = {x.lower(): x for x in buckets}
                vistos, fallos = {}, []

                def _agrega(stt: dict):
                    nombre = str(stt.get("name", "")).strip()
                    if not nombre or nombre.lower() in {k.lower() for k in vistos}:
                        return
                    cat = JIRA_CAT.get((stt.get("statusCategory") or {}).get("key", ""), "In Progress")
                    # saved mapping > report category with the same name (Verifying, Blocked...) > Jira category
                    previa = actual.get(nombre.lower())
                    categoria = (previa if previa in buckets else por_nombre.get(nombre.lower())
                                 or (cat if cat in buckets else buckets[0] if buckets else cat))
                    vistos[nombre] = {"Jira status": nombre, "Jira category": cat, "Category": categoria}

                proyectos, tipos = set(), set()
                for it in issues:
                    fl = it["fields"]
                    _agrega(fl["status"])
                    proyectos.add((fl.get("project") or {}).get("key", ""))
                    tipos.add(str((fl.get("issuetype") or {}).get("name", "")).lower())
                # every status of the workflows of those projects (for the issue types in the filter),
                # not only the statuses that have tickets right now
                for pk in sorted(p for p in proyectos if p):
                    try:
                        por_tipo = cli.project_statuses(pk)
                    except Exception as e:
                        fallos.append(f"{pk}: {e}")
                        continue
                    usados = [t for t in por_tipo if str(t.get("name", "")).lower() in tipos] or por_tipo
                    for t_ in usados:
                        for stt in t_.get("statuses") or []:
                            _agrega(stt)
                if fallos:
                    st.session_state["estados_aviso"] = ("Could not read the workflow statuses of "
                                                         + "; ".join(fallos) + ". Only statuses with tickets "
                                                         "were loaded for those projects.")
                if not vistos:
                    st.warning("The filter returned no tickets: nothing loaded.")
                else:
                    orden_jira = list(JIRA_CAT.values())
                    st.session_state["estados_extra"] = sorted(
                        vistos.values(), key=lambda r: (orden_jira.index(r["Jira category"]), r["Jira status"].lower()))
                    st.session_state["estados_carga"] = st.session_state.get("estados_carga", 0) + 1
                    st.rerun()
            except Exception as e:
                st.error(str(e))
        with st.expander(":material/info: Jira status categories"):
            st.markdown("Jira groups every status in one of three categories. They are informative here; the "
                        "**Report category** is what the report uses. A status missing from the table is counted "
                        "with the category in the right column.")
            st.dataframe(pd.DataFrame([
                {"Jira category": "To Do", "Jira key": "new", "Meaning": "Work not started",
                 "Fallback report category": "To Do"},
                {"Jira category": "In Progress", "Jira key": "indeterminate", "Meaning": "Work under way",
                 "Fallback report category": "In Progress"},
                {"Jira category": "Done", "Jira key": "done", "Meaning": "Work finished",
                 "Fallback report category": "Done"}]), hide_index=True, use_container_width=True)
        st.markdown("**Blocked detection**")
        bq = c.setdefault("bloqueo", {})
        x1, x2 = st.columns(2)
        por_estado = x1.checkbox("'Blocked' category = blocked", bq.get("por_estado", True))
        por_flag = x2.checkbox("Flagged ticket = blocked", bq.get("por_flag", True))
        lbls = st.text_input("Labels that mean blocked (comma separated)", ", ".join(bq.get("labels", [])))
        orden = st.text_input("Category order (comma separated)", ", ".join(buckets),
                              help="You can add new categories here, e.g. 'Code Review'")
        if a.button("Save statuses", icon=":material/save:", type="primary"):
            mapa, cats_jira = {}, {}
            for _, r in ed.dropna(subset=["Jira status", "Category"]).iterrows():
                nombre = str(r["Jira status"]).strip()
                if nombre:
                    mapa.setdefault(r["Category"], []).append(nombre)
                    if str(r.get("Jira category") or "").strip():
                        cats_jira[nombre] = str(r["Jira category"]).strip()
            c["mapeo_estados"] = mapa
            c["estados_jira"] = cats_jira
            c["orden_categorias"] = [x.strip() for x in orden.split(",") if x.strip()]
            bq.update(por_estado=por_estado, por_flag=por_flag,
                      labels=[x.strip() for x in lbls.split(",") if x.strip()])
            st.session_state.pop("estados_extra", None)
            st.session_state.pop("estados_aviso", None)
            st.session_state["estados_carga"] = st.session_state.get("estados_carga", 0) + 1  # fresh table
            guardar(c)

    # ------------------------------------------------------- components
    with t[3]:
        cp = c.setdefault("componentes", {})
        fuentes = ["components", "labels", "campo"]
        fuente = st.radio("Where does the component come from?", fuentes, horizontal=True,
                          index=fuentes.index(cp.get("fuente", "components")),
                          format_func={"components": "Jira Components field", "labels": "Labels",
                                       "campo": "Custom field"}.get)
        campo = st.text_input("customfield (if custom field)", cp.get("campo", ""),
                              disabled=fuente != "campo")
        valores = st.text_input("Components to report (comma separated)", ", ".join(cp.get("valores", [])),
                                help="Leave it empty if this team does not split its work by component: "
                                     "the component page and columns are hidden from its report.")
        otro = st.text_input("Name for tickets without a component", cp.get("sin_componente", "Other"))
        if st.button("Save components", icon=":material/save:", type="primary"):
            cp.update(fuente=fuente, campo=campo.strip(), sin_componente=otro.strip() or "Other",
                      valores=[v.strip() for v in valores.split(",") if v.strip()])
            guardar(c)

    # ------------------------------------------------- metrics and formulas
    with t[4]:
        mt = c.setdefault("metricas", {})
        mt.pop("unidad", None)  # no longer used: everything is measured in tickets
        buckets = list(c.get("orden_categorias", []))
        a, b = st.columns(2)
        excl = b.text_input("Excluded ticket types", ", ".join(mt.get("tipos_excluidos", [])))
        ent = a.multiselect("Counts as **Delivered** (Say/Do)", buckets,
                            [x for x in mt.get("categorias_entregado", ["Done"]) if x in buckets])
        ing = b.multiselect("Counts as **Engineering delivered**", buckets,
                            [x for x in mt.get("categorias_ingenieria", ["Done"]) if x in buckets])
        meta_sd = a.slider("Say/Do target", 0.0, 1.0, float(mt.get("meta_say_do", .8)), .05)
        meta_en = b.slider("Engineering target", 0.0, 1.0, float(mt.get("meta_ingenieria", .9)), .05)

        st.markdown("#### 24 h rule")
        h_add0, h_rem0 = margenes_24h(c)
        a2, b2 = st.columns(2)
        h_add = a2.number_input("Added up to … hours after the sprint start count as **committed**", 0, 168,
                               int(h_add0), key="h_added",
                               help="Tickets loaded right after the sprint was started in Jira (end of the planning) "
                                    "count as committed, not added. 0 = off. Needs the Jira history: snapshots taken "
                                    "from now on, or rebuilt sprints.")
        h_rem = b2.number_input("Removed up to … hours before closing count as **carry over**", 0, 168,
                               int(h_rem0), key="h_removed",
                               help="Tickets taken out of the sprint shortly before the close snapshot (usually "
                                    "unfinished work moved by hand to the next sprint) count as carry over, not "
                                    "removed. 0 = off. Applies to close snapshots taken from now on and to rebuilt "
                                    "sprints; not to mid-sprint snapshots.")
        st.caption("Applied when the report is built: change it and every sprint is recalculated, without "
                   "extracting again. The **Detail** tab shows which tickets it moved (column rule_24h).")

        st.markdown("#### Formulas")
        with st.expander("Available variables"):
            st.markdown("\n".join(f"- `{v}`" for v in VARIABLES))
            st.caption("All of them are numbers of tickets.")
            st.markdown("Operators `+ - * / **` and functions `min max abs round`. "
                        "The keys `say_do_ratio` and `engineering_delivery_ratio` feed the main tiles.")
        cols_es = ["clave", "nombre", "expresion", "formato"]
        cols_en = {"clave": "key", "nombre": "name", "expresion": "expression", "formato": "format"}
        fdf = pd.DataFrame(c.get("formulas", []), columns=cols_es).rename(columns=cols_en)
        fed = st.data_editor(fdf, num_rows="dynamic", use_container_width=True, hide_index=True, key="form_ed",
                             column_config={"format": st.column_config.SelectboxColumn(options=["pct", "num", "int"]),
                                            "expression": st.column_config.TextColumn(width="large")})
        fed = fed.rename(columns={v: k for k, v in cols_en.items()})
        x, y = st.columns(2)
        nuevo = dict(c)
        nuevo["formulas"] = [r for r in fed.fillna("").to_dict("records") if r["clave"] and r["expresion"]]
        nuevo["metricas"] = dict(mt, categorias_entregado=ent, categorias_ingenieria=ing,
                                 tipos_excluidos=[t_.strip() for t_ in excl.split(",") if t_.strip()],
                                 meta_say_do=meta_sd, meta_ingenieria=meta_en,
                                 horas_added_committed=int(h_add), horas_removed_carry_over=int(h_rem))
        if x.button("Test with the latest sprint", icon=":material/science:"):
            lst = list_snapshots(c)
            if lst.empty:
                st.warning("No snapshots to test with.")
            else:
                spr = lst.iloc[0]["sprint"]
                g = lst[lst["sprint"] == spr]
                ini = g[g["tipo"] == "inicio"]
                fin = g[g["tipo"] != "inicio"]
                rep = build_report(load_snapshot((ini if len(ini) else g)["archivo"].iloc[-1]),
                                   load_snapshot(fin["archivo"].iloc[0]) if len(fin) else None, nuevo)
                st.caption(f"Sprint: {spr}")
                st.dataframe(pd.DataFrame(rep["formulas"])[["nombre", "texto", "error"]]
                             .rename(columns={"nombre": "name", "texto": "value"}),
                             hide_index=True, use_container_width=True)
        if y.button("Save metrics & formulas", icon=":material/save:", type="primary"):
            guardar(nuevo)

    # ----------------------------------------------------------- general
    with t[5]:
        ap = c.setdefault("app", {})
        titulo = st.text_input("Report title (all teams)", ap.get("titulo", "Sprint Report"))
        nombre_eq = st.text_input("Team name", ap.get("equipo", ""))
        h = c.setdefault("horario", {})
        hi = st.text_input("Start schedule (informational)", h.get("inicio", "Tuesday 09:00"))
        hc = st.text_input("Close schedule (informational)", h.get("cierre", "Tuesday 17:30"))
        sp = c.setdefault("sprints", {})
        patron = st.text_input("Sprint name pattern (regex)", sp.get("patron", PATRON_SPRINT_DEFAULT),
                               help="Extracts the clean name from the Jira Sprint field, e.g. 'QA - PI34.1 Automation' "
                                    "→ 'PI34.1', 'PI39 | Sprint 4' → 'PI39.4'. With two capture groups "
                                    "(PI number, sprint number) the result is PI<n>.<s>. Empty = use the full Jira name.")
        prueba = st.text_input("Test with a Jira name", placeholder="QA - PI34.1 Automation")
        if prueba:
            st.caption(f"→ **{normaliza_sprint(prueba, {'sprints': {'patron': patron}})}**")
        if st.button("Save general", icon=":material/save:", type="primary"):
            ap.update(titulo=titulo, equipo=nombre_eq)
            h.update(inicio=hi, cierre=hc)
            sp.update(patron=patron.strip())
            guardar(c)

    # -------------------------------------------------------------- yaml
    with t[6]:
        st.caption("Edit config.yaml directly (shared settings + the `equipos` section of every team). "
                   "A copy is saved to config.backup.yaml before overwriting.")
        raw = st.text_area("config.yaml", yaml.safe_dump(raw_cfg, allow_unicode=True, sort_keys=False), height=500)
        a, b = st.columns(2)
        if a.button("Save YAML", icon=":material/save:", type="primary"):
            try:
                nuevo = yaml.safe_load(raw)
                if not isinstance(nuevo, dict) or not nuevo.get("equipos"):
                    st.error("The YAML must keep an `equipos` section with at least one team.")
                else:
                    save_raw_config(nuevo)
                    st.success("Settings saved", icon=":material/check:")
            except yaml.YAMLError as e:
                st.error(f"Invalid YAML: {e}")
        bk = BASE_DIR / "config.backup.yaml"
        if bk.exists() and b.button("Restore previous backup", icon=":material/restore:"):
            save_raw_config(yaml.safe_load(bk.read_text(encoding="utf-8")))
            st.success("Backup restored", icon=":material/check:")


def equipos_tab():
    """Teams: list, add, choose the default one, remove."""
    filas = []
    for tid, nombre in EQUIPOS.items():
        ct = load_config(tid)
        j = ct.get("jira", {})
        filas.append({"Team": nombre, "ID": tid, "Default": tid == default_team(raw_cfg),
                      "Filter / JQL": (j.get("jql") or "").strip() or
                                      (f"filter = {parse_filter_id(j.get('filtro_id', ''))}" if has_filter(ct) else "—"),
                      "Components": ", ".join((ct.get("componentes") or {}).get("valores", [])) or "—",
                      "Sprints with snapshots": list_snapshots(ct)["sprint"].nunique(),
                      "Data folder": str(data_dir(ct))})
    st.dataframe(pd.DataFrame(filas), hide_index=True, use_container_width=True)
    st.caption("Link to a team's report: add `?team=<ID>` to this page's address. The scheduled extractions "
               "run every team that has a filter.")

    st.markdown("#### Add a team")
    if st.session_state.pop("_limpiar_eq_nuevo", False):  # empty the form after adding a team
        for k in ("eq_nuevo_nombre", "eq_nuevo_filtro", "eq_nuevo_jql"):
            st.session_state[k] = ""
    a, b = st.columns(2)
    nombre = a.text_input("Name", placeholder="Payments", key="eq_nuevo_nombre")
    fid = b.text_input("Jira filter (ID or link, optional)", key="eq_nuevo_filtro",
                       help="You can also set it later on the Extraction page with this team selected.")
    jql = st.text_input("JQL (optional, takes priority over the filter)", key="eq_nuevo_jql",
                        placeholder='project = PAY AND sprint in openSprints()')
    st.caption("A new team starts with the shared settings (statuses, metrics, formulas, sprint pattern) and "
               "without components. Change the team name later in General.")
    if st.button("Add team", icon=":material/group_add:", type="primary", disabled=not nombre.strip()):
        if fid.strip() and not parse_filter_id(fid):
            st.error("No filter number found in that value.")
        else:
            st.session_state["_equipo_pendiente"] = create_team(nombre, fid, jql)
            st.session_state["_limpiar_eq_nuevo"] = True
            st.rerun()

    st.markdown("#### Default team")
    ids = list(EQUIPOS)
    d = st.selectbox("Opened when no team is in the address", ids, format_func=EQUIPOS.get,
                     index=ids.index(default_team(raw_cfg)), key="eq_default")
    if st.button("Save default team", icon=":material/save:"):
        set_default_team(d)
        st.rerun()

    if len(EQUIPOS) > 1:
        with st.expander("Remove a team", icon=":material/delete:"):
            r = st.selectbox("Team", ids, format_func=EQUIPOS.get, key="eq_borrar")
            st.caption(f"Removes it from config.yaml. Its snapshots stay in `{data_dir(load_config(r))}`; "
                       "adding a team with the same name later picks them up again.")
            ok = st.checkbox("I confirm I want to remove this team", key="eq_borrar_ok")
            if st.button("Remove team", disabled=not ok):
                delete_team(r)
                if r == equipo:
                    st.session_state["_equipo_pendiente"] = default_team()
                st.rerun()


# ========================================================================
#  HELP
# ========================================================================
# ------------------------------------------------------------------ router
{":material/bar_chart: Report": pagina_reporte, ":material/cloud_download: Extraction": pagina_extraccion,
 ":material/settings: Settings": pagina_config}[seccion]()
