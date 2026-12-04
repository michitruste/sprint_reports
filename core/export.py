"""Exports: CSVs for Power BI, Excel report and self-contained HTML report."""
from __future__ import annotations

import html
import io
import re
from datetime import datetime
from urllib.parse import quote

import pandas as pd

from .config import data_dir, data_root, list_teams, load_env, load_raw_config, normaliza_sprint
from .metrics import (COLOR_CARRY, COLOR_ENG, GRP_COMMITTED, GRP_ADDED, SEG_COLORES, EN_DONE, EN_RFA, EN_TOTAL, TRANS_DONE, TRANS_RFA, ideales_transiciones, lecturas_transiciones,
                      SEGMENTOS, build_report, comentario_del_dia, detail_table, format_value, history, resumen_por_dia,
                      texto_sprints_jira)
from .snapshots import TIPO_LABEL, list_snapshots, load_notes, load_snapshot, opciones_sprint

# Raw snapshot columns (internal names) -> English names for Power BI
SNAPSHOT_COLUMNS = {
    "snapshot_tipo": "snapshot_type", "categoria": "category", "componentes": "components",
    "componente": "component", "sprint_actual": "current_sprint", "bloqueado": "blocked",
    "bloqueado_desde": "blocked_since", "dias_bloqueado": "days_blocked",
    "verificando_desde": "verifying_since", "dias_verificando": "days_verifying", "ultimo_comentario": "last_comment",
    "fecha_ultimo_comentario": "last_comment_date", "razon_bloqueo": "block_reason",
    "equipo_responsable": "owning_team", "proxima_accion": "next_action",
    "entro_sprint": "entered_sprint", "salio_sprint": "left_sprint",
}
# Power BI files that had Spanish names in earlier versions (removed so they don't go stale)
LEGACY_FILES = ["resumen_sprints.csv", "detalle_tickets.csv"]


# --------------------------------------------------------------- Power BI
def export_powerbi(cfg: dict) -> list[str]:
    """Regenerates the data/powerbi folder with flat tables ready for Power BI.

    Files:
      snapshots.csv          all snapshots stacked (one row per ticket per snapshot)
      sprint_summary.csv     one row per sprint with every metric and formula
      ticket_detail.csv      start vs close comparison per ticket and its outcome
      blockers.csv           blocked tickets at the close of each sprint
      verifying.csv          tickets in verification (Verifying) at the close of each sprint
      carry_over.csv         carry over of each sprint
      carried_in.csv         committed tickets that came from previous sprints

    With teams, this is <carpeta_datos>/teams/<id>/powerbi, and the same files with every team stacked
    (columns team_id, team) are rebuilt in <carpeta_datos>/powerbi.
    """
    files = _export_powerbi_equipo(cfg)
    if cfg.get("_equipo"):
        export_powerbi_consolidado(cfg)
    return files


def export_powerbi_consolidado(cfg: dict) -> list[str]:
    """<carpeta_datos>/powerbi: each Power BI CSV of every team stacked, with team_id and team columns."""
    root = data_root(cfg)
    out = root / "powerbi"
    out.mkdir(parents=True, exist_ok=True)
    partes: dict[str, list[pd.DataFrame]] = {}
    for t in list_teams(load_raw_config()):
        for p in sorted((root / "teams" / t["id"] / "powerbi").glob("*.csv")):
            try:
                df = pd.read_csv(p, encoding="utf-8-sig", dtype=str, keep_default_na=False)
            except pd.errors.EmptyDataError:
                continue
            df.insert(0, "team", t["nombre"])
            df.insert(0, "team_id", t["id"])
            partes.setdefault(p.name, []).append(df)
    for viejo in out.glob("*.csv"):
        if viejo.name not in partes:
            viejo.unlink()
    for name, dfs in partes.items():
        pd.concat(dfs, ignore_index=True).to_csv(out / name, index=False, encoding="utf-8-sig")
    return [str(out / n) for n in sorted(partes)]


def _export_powerbi_equipo(cfg: dict) -> list[str]:
    out = data_dir(cfg) / "powerbi"
    out.mkdir(parents=True, exist_ok=True)
    lst = list_snapshots(cfg)
    if lst.empty:
        for viejo in out.glob("*.csv"):  # no snapshots left: no stale data
            viejo.unlink()
        return []
    notes = load_notes(cfg)

    for viejo in LEGACY_FILES:
        (out / viejo).unlink(missing_ok=True)

    # snapshot_source: "snapshot" (taken on time) or "changelog" (rebuilt from the Jira history)
    todos = pd.concat([load_snapshot(p).assign(snapshot_source=f) for p, f in zip(lst["archivo"], lst["fuente"])],
                      ignore_index=True)
    todos["sprint"] = todos["sprint"].map(lambda x: normaliza_sprint(x, cfg))
    todos["snapshot_tipo"] = todos["snapshot_tipo"].map(lambda x: TIPO_LABEL.get(x, x))
    todos.rename(columns=SNAPSHOT_COLUMNS).to_csv(out / "snapshots.csv", index=False, encoding="utf-8-sig")

    detalles, blockers, verifying, carry, carry_in = [], [], [], [], []
    for sprint, g in lst.groupby("sprint"):
        ini, fin = opciones_sprint(g)  # real snapshots first, then rebuilt from the Jira history
        if ini.empty:
            continue
        end_path = fin["archivo"].iloc[0] if len(fin) else None
        rep = build_report(load_snapshot(ini["archivo"].iloc[0]),
                           load_snapshot(end_path) if end_path else None, cfg, notes)
        det = detail_table(rep["detalle"])
        det.insert(0, "sprint", sprint)
        detalles.append(det)
        for df, acc in ((rep["blockers"], blockers), (rep["verifying"], verifying), (rep["carry_over"], carry),
                        (rep["carry_in"], carry_in)):
            df = df.copy()
            df.insert(0, "sprint", sprint)
            acc.append(df)

    hist = history(cfg, lst, load_snapshot)
    hist.to_csv(out / "sprint_summary.csv", index=False, encoding="utf-8-sig")
    for name, parts in (("ticket_detail", detalles), ("blockers", blockers), ("verifying", verifying),
                        ("carry_over", carry),
                        ("carried_in", carry_in)):
        (pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()) \
            .to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig")
    return [str(p) for p in sorted(out.glob("*.csv"))]


# ------------------------------------------------------------------ Excel
def to_excel(rep: dict) -> bytes:
    buf = io.BytesIO()
    s = rep["summary"]
    r = (lambda v: "— (calculated at close)") if s.get("sin_cierre") else (lambda v: v)
    resumen = pd.DataFrame(
        [("Sprint", s["sprint"]), ("Start snapshot", s["inicio_ts"]),
         ("Close snapshot", "—" if s.get("sin_cierre") else s["cierre_ts"]),
         ("Jira sprints (start)", " · ".join(s.get("sprints_jira_inicio") or [])),
         ("Jira sprints (close)", "—" if s.get("sin_cierre") else " · ".join(s.get("sprints_jira_cierre") or [])),
         ("Total committed (tickets)", s["committed"]),
         ("Carried-in carry over (tickets)", s["carry_in"]),
         ("Delivered (tickets)", r(s["delivered"])),
         ("Engineering done (tickets)", r(s["engineering_done"])),
         ("Carry over (tickets)", r(s["carry_over"])),
         ("Added scope (tickets)", r(s["added"])),
         ("Removed (tickets)", r(s["removed"])), ("Blocked (tickets)", s["blocked"]),
         ("In verifying (tickets)", s["verifying"])]
        + [(f["nombre"], f["texto"]) for f in rep["formulas"]],
        columns=["Metric", "Value"])
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        resumen.to_excel(xw, sheet_name="1 Sprint Summary", index=False)
        rep["estados"].to_excel(xw, sheet_name="2 By status", index=False)
        tr = rep.get("transiciones")
        if tr is not None and len(tr):
            tr.drop(columns="label").to_excel(xw, sheet_name="2b Transitions by day", index=False)
        if len(rep["componentes"]):
            rep["componentes"].to_excel(xw, sheet_name="3 By component", index=False)
        rep["blockers"].to_excel(xw, sheet_name="4 Blockers", index=False)
        rep["verifying"].to_excel(xw, sheet_name="5 Verifying", index=False)
        rep["carry_over"].to_excel(xw, sheet_name="6 Carry over", index=False)
        rep["carry_in"].to_excel(xw, sheet_name="6b Carried-in", index=False)
        detail_table(rep["detalle"]).to_excel(xw, sheet_name="Detail", index=False)
        for ws in xw.book.worksheets:
            for col in ws.columns:
                width = max(len(str(c.value or "")) for c in col[:200])
                ws.column_dimensions[col[0].column_letter].width = min(max(10, width + 2), 60)
            ws.freeze_panes = "A2"
    return buf.getvalue()


# ------------------------------------------------------------------- HTML
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]


def _paso_eje(tope: float) -> float:
    """Round step for about 4-5 gridlines up to `tope`."""
    for p in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000):
        if tope / p <= 5:
            return p
    return max(1.0, round(tope / 5))


def _svg_dias(tr: pd.DataFrame, lineas: list = (), barras: list = (), relleno: tuple | None = None,
              delta: bool = False, ultimos2: bool = False) -> str:
    """SVG chart by working day, like the app's page-2 charts (one slot per day, labels D1 + date).
    lineas = [(name, values, color, kind)], kind: "solid", "wide" (total, drawn thick and underneath) or "ideal"
    (dashed); barras = [(name, values, color, average per day)], grouped, each average as a dashed line;
    relleno = (color, upper, lower): area shaded between two series; delta: bracket with upper - lower at the
    last day; ultimos2: shade the last 2 days. A dotted divider marks each skipped weekend."""
    n = len(tr)
    if not n:
        return ""
    W, H, L, R, T, B = 760, 260, 34, 84, 24, 34  # size and left / right / top / bottom margins
    valores = [v for _, vals, *_ in list(lineas) + list(barras) for v in vals] + [p for *_, p in barras]
    paso = _paso_eje(max(valores + [1]) * (1.12 if barras else 1.04))
    tope = paso * -(-max(valores + [1]) * (1.12 if barras else 1.04) // paso)
    slot = (W - L - R) / n
    x = lambda i: L + (i + 0.5) * slot
    y = lambda v: T + (H - T - B) * (1 - v / tope)
    gris, svg = "#8888", []
    if ultimos2 and n > 2:
        svg.append(f"<rect x='{L + (n - 2) * slot:.1f}' y='{T}' width='{2 * slot:.1f}' height='{H - T - B}' "
                   f"fill='#8882'/><text x='{L + (n - 1) * slot:.1f}' y='{H - B - 5}' font-size='10' "
                   f"text-anchor='middle' fill='{gris}'>last 2 days</text>")
    v = 0
    while v <= tope + 1e-9:  # gridlines
        svg.append(f"<line x1='{L}' x2='{W - R}' y1='{y(v):.1f}' y2='{y(v):.1f}' stroke='#8884' stroke-width='1'/>"
                   f"<text x='{L - 6}' y='{y(v) + 4:.1f}' font-size='10' text-anchor='end' fill='currentColor'>"
                   f"{v:g}</text>")
        v += paso
    fechas = pd.to_datetime(tr["date"])
    for i in range(n):
        svg.append(f"<text x='{x(i):.1f}' y='{H - 18}' font-size='10' text-anchor='middle' fill='currentColor'>"
                   f"D{int(tr['day'].iloc[i])}</text><text x='{x(i):.1f}' y='{H - 6}' font-size='9' "
                   f"text-anchor='middle' fill='{gris}'>{fechas.iloc[i]:%a %d}</text>")
        if i and (fechas.iloc[i] - fechas.iloc[i - 1]).days > 1:
            xw = L + i * slot
            svg.append(f"<line x1='{xw:.1f}' x2='{xw:.1f}' y1='{T}' y2='{H - B}' stroke='{gris}' "
                       f"stroke-dasharray='2 3'/><text x='{xw:.1f}' y='{T - 6}' font-size='9' text-anchor='middle' "
                       f"fill='{gris}'>weekend</text>")
    pts = lambda vals: " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vals))
    if relleno:
        col, arriba, abajo = relleno
        poly = pts(arriba) + " " + " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in reversed(list(enumerate(abajo))))
        svg.append(f"<polygon points='{poly}' fill='{col}' fill-opacity='.15' stroke='none'/>")
    if barras:
        ancho = slot * 0.7 / len(barras)
        for k, (nombre, vals, col, _) in enumerate(barras):
            for i, v in enumerate(vals):
                if not v:
                    continue
                bx = x(i) - slot * 0.35 + k * ancho
                svg.append(f"<rect x='{bx + 1:.1f}' y='{y(v):.1f}' width='{ancho - 2:.1f}' height='{y(0) - y(v):.1f}' "
                           f"fill='{col}' rx='2'><title>D{int(tr['day'].iloc[i])} · {html.escape(nombre)}: {v:g}"
                           f"</title></rect><text x='{bx + ancho / 2:.1f}' y='{y(v) - 4:.1f}' font-size='10' "
                           f"text-anchor='middle' fill='currentColor'>{v:g}</text>")
        proms = [p for *_, p in barras]
        for nombre, _, col, prom in barras:
            dy = -5 if prom >= max(proms) else 13  # two close averages: higher label up, the other down
            svg.append(f"<line x1='{L}' x2='{W - R}' y1='{y(prom):.1f}' y2='{y(prom):.1f}' stroke='{col}' "
                       f"stroke-width='1.8' stroke-dasharray='6 4'/><text x='{W - R + 4}' y='{y(prom) + dy:.1f}' "
                       f"font-size='11' fill='{col}'>avg {prom:g}/day</text>")
    etiquetados = set()
    for nombre, vals, col, tipo in sorted(lineas, key=lambda s: {"wide": 0, "solid": 1, "ideal": 2}[s[3]]):
        vals = [float(v) for v in vals]
        if tipo == "ideal":
            svg.append(f"<polyline points='{pts(vals)}' fill='none' stroke='{col}' stroke-width='1.6' "
                       f"stroke-dasharray='6 4' opacity='.75'/>")
            continue
        svg.append(f"<polyline points='{pts(vals)}' fill='none' stroke='{col}' "
                   f"stroke-width='{7 if tipo == 'wide' else 2.5}' opacity='{.6 if tipo == 'wide' else 1}' "
                   f"stroke-linejoin='round'/>")
        svg.extend(f"<circle cx='{x(i):.1f}' cy='{y(v):.1f}' r='{4 if tipo == 'wide' else 3}' fill='{col}'>"
                   f"<title>D{int(tr['day'].iloc[i])} · {html.escape(nombre)}: {v:g}</title></circle>"
                   for i, v in enumerate(vals))
        if vals[-1] not in etiquetados:
            etiquetados.add(vals[-1])
            svg.append(f"<text x='{x(n - 1) + 7:.1f}' y='{y(vals[-1]) + 4:.1f}' font-size='12' font-weight='600' "
                       f"fill='{col}'>{vals[-1]:g}</text>")
    if delta and relleno:
        _, arriba, abajo = relleno
        d, xd, y1, y2 = arriba[-1] - abajo[-1], x(n - 1) + 30, y(arriba[-1]), y(abajo[-1])
        if d:
            svg.append(f"<path d='M{xd - 4:.1f},{y1:.1f}H{xd:.1f}V{y2:.1f}H{xd - 4:.1f}' fill='none' stroke='{gris}' "
                       f"stroke-width='1.5'/><text x='{xd + 5:.1f}' y='{(y1 + y2) / 2 + 4:.1f}' font-size='13' "
                       f"font-weight='700' fill='{gris}'>Δ {d:g}</text>")
    nombres = [(nm, col, tipo) for nm, _, col, tipo in lineas] + [(nm, col, "bar") for nm, _, col, _ in barras]
    leyenda = "".join(
        f"<span><i style='background:none;border-top:2px dashed {col};height:0;width:16px;vertical-align:3px'>"
        f"</i>{html.escape(nm)}</span>" if tipo == "ideal" else
        f"<span><i style='background:{col}{';height:6px;width:16px;vertical-align:1px' if tipo == 'wide' else ''}'>"
        f"</i>{html.escape(nm)}</span>" for nm, col, tipo in nombres)
    return (f"<div class='legend'>{leyenda}</div>"
            f"<svg viewBox='0 0 {W} {H}' style='width:100%;max-width:{W}px;height:auto'>{''.join(svg)}</svg>")


def _md_html(txt: str) -> str:
    """The app's markdown insight sentences -> HTML (**bold**, :orange[...], :green[...])."""
    t = html.escape(txt, quote=False)
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    return re.sub(r":(orange|green)\[(.+?)\]",
                  lambda m: f"<span style='color:{'#d9730d' if m[1] == 'orange' else 'var(--ok)'};"
                            f"font-weight:600'>{m[2]}</span>", t)


def _transiciones_html(rep: dict) -> str:
    """Page 2 like the app: transition KPIs; cumulative moves into Ready for Acceptance / to Done (gap shaded,
    Δ, ideal lines); moves per day with the average; tickets in each stage every day. Each chart with its
    plain-language reading."""
    tr, res = rep.get("transiciones"), rep.get("transiciones_resumen") or {}
    if tr is None or not res.get("con_datos"):
        return ""
    a, b = res[TRANS_RFA], res[TRANS_DONE]
    ideal, lect = ideales_transiciones(tr, res), lecturas_transiciones(tr, res)
    pct = lambda x_, t: f"{x_ / t:.0%}" if t else "—"
    tile = lambda k, v, s="": (f"<div class='kpi'><div class='k'>{html.escape(k)}</div><div class='v'>{html.escape(str(v))}"
                               f"</div><div class='s'>{html.escape(s)}</div></div>")
    kpis = "".join([tile("Any → Ready for Acc.", a["total"]),
                    tile("… in the last 2 days", pct(a["ultimos2"], a["total"]), f"{a['ultimos2']} tickets"),
                    tile("Accepted → Done", b["total"]),
                    tile("… in the last 2 days", pct(b["ultimos2"], b["total"]), f"{b['ultimos2']} tickets"),
                    tile("Days to accept", "—" if res["dias_rfa_done"] is None else res["dias_rfa_done"],
                         "working days")])
    h3 = lambda t: f"<h3 class='muted' style='font-size:14px;margin-top:22px'>{t}</h3>"
    lectura = lambda k: f"<p class='insight'>💡 {_md_html(lect[k])}</p>" if k in lect else ""
    rfa, done = tr[TRANS_RFA].cumsum().tolist(), tr[TRANS_DONE].cumsum().tolist()
    azul, naranja = SERIES[0], SERIES[1]  # same colors as the app charts
    out = (h3("When tickets reach Ready for Acceptance and Done (cumulative, working days Mon–Fri; "
              "shaded = gap Δ, sent and not accepted yet; dashed = ideal)")
           + f"<div class='kpis'>{kpis}</div>" + lectura("llegada")
           + _svg_dias(tr, lineas=[(TRANS_RFA, rfa, azul, "solid"), (TRANS_DONE, done, naranja, "solid"),
                                   (f"Ideal {TRANS_RFA}", ideal[TRANS_RFA], azul, "ideal"),
                                   (f"Ideal {TRANS_DONE}", ideal[TRANS_DONE], naranja, "ideal")],
                       relleno=(azul, rfa, done), delta=True, ultimos2=True)
           + h3("Tickets moved to Ready for Acceptance and Done per day (dashed = average per working day)")
           + lectura("por_dia")
           + _svg_dias(tr, barras=[(TRANS_RFA, tr[TRANS_RFA].tolist(), azul, a["promedio"]),
                                   (TRANS_DONE, tr[TRANS_DONE].tolist(), naranja, b["promedio"])]))
    if res.get("con_historial"):
        out += (h3("Tickets in Ready for Acceptance and Done each working day (at the end of the day)")
                + lectura("en_estado")
                + _svg_dias(tr, lineas=[("Total in review stage", tr[EN_TOTAL].tolist(), SERIES[2], "wide"),
                                        (EN_RFA, tr[EN_RFA].tolist(), azul, "solid"),
                                        (EN_DONE, tr[EN_DONE].tolist(), naranja, "solid"),
                                        (f"Average {EN_RFA} ({ideal[EN_RFA][0]:g})", ideal[EN_RFA], azul, "ideal"),
                                        (f"Ideal {EN_DONE}", ideal[EN_DONE], naranja, "ideal")]))
    return out


def _ticket(key, base: str = "") -> str:
    """Ticket key as a link to its Jira page (base = JIRA_URL); plain text without base."""
    k = html.escape(str(key))
    if not base or not str(key).strip():
        return k
    return f"<a class='jira' href='{html.escape(base)}/browse/{quote(str(key))}' target='_blank' rel='noopener'>{k}</a>"


def _table(df: pd.DataFrame, pct_cols=(), num_cols=(), base: str = "", visibles: int | None = None) -> str:
    """HTML table. visibles = rows shown before "Show all" (the rest get class 'extra'); None = all."""
    if df is None or df.empty:
        return "<p class='muted'>No data.</p>"
    head = "".join(f"<th>{html.escape(str(c))}</th>" for c in df.columns)
    body = []
    for _, r in df.iterrows():
        tds = []
        for c in df.columns:
            v = r[c]
            if c in pct_cols:
                t = format_value(v, "pct")
            elif c in num_cols or isinstance(v, float):
                t = "" if pd.isna(v) else f"{v:,.1f}".rstrip("0").rstrip(".")
            else:
                t = "" if (v is None or (not isinstance(v, str) and pd.isna(v))) else str(v)
            cls = " class='n'" if c in pct_cols or c in num_cols or isinstance(v, (int, float)) else ""
            tds.append(f"<td{cls}>{_ticket(t, base) if c == 'Ticket' else html.escape(t)}</td>")
        extra = " class='extra'" if visibles is not None and len(body) >= visibles else ""
        body.append(f"<tr{extra}>" + "".join(tds) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _matriz_por_dia(rep: dict, clave: str, base: str = "") -> str:
    """Pages 4 and 5: ticket × working-day grid; a colored cell = blocked / in verifying at the end of that day,
    with the days it had been in that state. Prints well (unlike a slider)."""
    estado, color = {"blocked": ("blocked", SERIES[7]), "verifying": ("in verifying", SERIES[0])}[clave]
    pdia = rep.get("por_dia") or {}
    h3 = (f"<h3 class='muted' style='font-size:14px;margin-top:18px'>Day by day: tickets {estado} at the end of "
          f"each working day</h3>")
    if rep["summary"].get("sin_cierre"):
        return ""
    df = pdia.get(clave)
    if df is None:
        return h3 + ("<p class='muted' style='font-size:13px'>No history in these snapshots: it comes from snapshots "
                     "taken from now on or sprints rebuilt again.</p>")
    if df.empty:
        return h3 + f"<p class='empty ok'>No ticket was {estado} on any day of the sprint</p>"
    dias, fechas = pdia["dias"], pdia["fechas"]
    r = resumen_por_dia(pdia, clave)
    col_dias = "days blocked" if clave == "blocked" else "days in verifying"
    tile = lambda k, v, sub="": (f"<div class='kpi'><div class='k'>{html.escape(k)}</div><div class='v'>"
                                 f"{html.escape(str(v))}</div><div class='s'>{html.escape(sub)}</div></div>")
    resumen = ("<div class='kpis'>"
               + tile(f"{estado.capitalize()} at some point", f"{r['tickets']} tickets", "during the whole sprint")
               + tile("Most at once", r["a_la_vez"], r["dia_a_la_vez"])
               + tile(f"Longest {col_dias}", "—" if r["max_dias"] is None else f"{r['max_dias']} d",
                      f"{r['ticket_max']} · {r['dia_max']}")
               + tile(f"Average longest {col_dias}", f"{r['promedio_max']:g} d", "per ticket")
               + "</div>")
    head = "".join(f"<th>{html.escape(d.replace('Day ', 'D'))}<br>{html.escape(f[:3])}</th>" for d, f in zip(dias, fechas))
    con_com = bool(pdia.get("con_comentarios"))
    filas = []
    for _, fila in df.iterrows():
        celdas = []
        for k, d in enumerate(dias):
            if pd.isna(fila[d]):
                celdas.append("<td></td>")
                continue
            c = comentario_del_dia(pdia, fila["Ticket"], k) if con_com else None
            nota = (f"\nLast comment ({c['t']:%a %d %b %H:%M}): " + (f"{c['autor']}: " if c["autor"] else "")
                    + c["texto"][:300]) if c else ""
            marca = " cm" if c and c["nuevo"] else ""
            celdas.append(f"<td class='on{marca}' style='background:{color}38' title='{html.escape(str(fila['Ticket']))}"
                          f" · {html.escape(d)}: {int(fila[d])} d{html.escape(nota)}'>{int(fila[d])}</td>")
        filas.append(f"<tr><th class='tk' title='{html.escape(str(fila['Summary']))}'>{_ticket(fila['Ticket'], base)}"
                     f"</th>{''.join(celdas)}</tr>")
    total = "".join(f"<td><b>{int(df[d].notna().sum())}</b></td>" for d in dias)
    leyenda = (f"<div class='legend'><span><i style='background:{color}38'></i>{html.escape(estado.capitalize())} "
               "(number = days in that state, calendar days like the table) · empty = not " + html.escape(estado)
               + (" · <b class='cm-key'>•</b> = a comment was written that day (hover a cell for the last comment)"
                  if con_com else "") + " · hover a ticket for its summary</span></div>")
    return (h3 + resumen + f"<div class='scroll'><table class='mx'><thead><tr><th></th>{head}</tr></thead><tbody>"
            + "".join(filas) + f"<tr class='tot'><th class='tk'>Total</th>{total}</tr></tbody></table></div>"
            + leyenda + _comentarios_html(pdia, df, base))


def _comentarios_html(pdia: dict, df: pd.DataFrame, base: str = "") -> str:
    """Comments written during the sprint by the tickets of the day-by-day grid, by ticket and sprint day
    (the printable version of the cell tooltips). Empty without comments."""
    if not pdia.get("con_comentarios"):
        return ("<p class='muted' style='font-size:12px'>The comments of each day come from snapshots taken from now "
                "on or sprints rebuilt again.</p>")
    momentos, inicio = pdia["momentos"], pdia["inicio"]
    dia_de = lambda t: next((k for k, m in enumerate(momentos) if t <= m), None)
    bloques = []
    for ticket in df["Ticket"]:
        items = []
        for t, autor, texto in (pdia.get("comentarios") or {}).get(ticket) or []:
            k = dia_de(t) if t >= inicio else None
            if k is None:
                continue
            items.append(f"<li><span class='muted'>{html.escape(pdia['dias'][k].replace('Day ', 'D'))} · "
                         f"{t:%a %d %b %H:%M}</span> " + (f"<b>{html.escape(autor)}:</b> " if autor else "")
                         + f"{html.escape(texto)}</li>")
        if items:
            bloques.append(f"<div class='com'><div>{_ticket(ticket, base)}</div><ul>{''.join(items)}</ul></div>")
    if not bloques:
        return "<p class='muted' style='font-size:12px'>No comments were written on these tickets during the sprint.</p>"
    return ("<details class='coms' open><summary>Comments during the sprint "
            f"({sum(b.count('<li>') for b in bloques)})</summary>{''.join(bloques)}</details>")


FILAS_VISIBLES = 10  # rows of the Blockers / Verifying / Carry over / Carry-in tables shown before "Show all"


def _scroll_table(df: pd.DataFrame, vacio: str, style: str = "", ok: bool = True, base: str = "",
                  visibles: int = FILAS_VISIBLES) -> str:
    """Full-height table (horizontal scroll only if it is too wide): the first `visibles` rows and a
    "Show all" button for the rest (printing always shows every row). A short message when there are no rows.
    ok=True marks the message as good news (check mark); False is a neutral note."""
    st = f" style='{style}'" if style else ""
    if df is None or df.empty:
        return f"<p class='empty{' ok' if ok else ''}'{st}>{html.escape(vacio)}</p>"
    if len(df) <= visibles:
        return f"<div class='tbl'{st}>{_table(df, base=base)}</div>"
    n = len(df)
    mas, menos = f"Show all {n} rows", f"Show only the first {visibles}"
    boton = (f"<button type='button' class='more' data-more='{mas}' data-less='{menos}' onclick=\"var t=this."
             "previousElementSibling;t.classList.toggle('collapsed');this.textContent=t.classList.contains("
             f"'collapsed')?this.dataset.more:this.dataset.less\">{mas}</button>")
    return f"<div class='tbl collapsed'{st}>{_table(df, base=base, visibles=visibles)}</div>{boton}"


def _bars(rows: list[tuple[str, list[float]]], series: list[str], unit="tickets", base: str = "") -> str:
    """Grouped horizontal bars in HTML/CSS (no libraries). base = JIRA_URL: the labels are ticket keys,
    linked to Jira."""
    mx = max([v for _, vals in rows for v in vals] + [1])
    legend = "".join(f"<span><i style='background:{SERIES[i]}'></i>{html.escape(s)}</span>"
                     for i, s in enumerate(series)) if len(series) > 1 else ""
    out = [f"<div class='legend'>{legend}</div>" if legend else ""]
    for label, vals in rows:
        bars = "".join(
            f"<div class='bar' title='{html.escape(label)} · {html.escape(series[i])}: {v:g} {unit}'>"
            f"<div class='fill' style='width:{v / mx * 100:.1f}%;background:{SERIES[i]}'></div>"
            f"<span>{v:g}</span></div>" for i, v in enumerate(vals))
        etiqueta = _ticket(label, base) if base else html.escape(str(label))
        out.append(f"<div class='row'><div class='lbl'>{etiqueta}</div><div>{bars}</div></div>")
    return "<div class='bars'>" + "".join(out) + "</div>"


def _stack(comp: pd.DataFrame, corchetes: bool = True, s: dict | None = None, meta=None) -> str:
    """Stacked bars (HTML/CSS) of committed and added scope (status category at close), on one shared
    scale. Segments too thin to print their number are listed after the bar. On the committed bar:
    Engineering done band above, committed carry over band below."""
    grupos = [g for g in (GRP_COMMITTED, GRP_ADDED) if comp.loc[comp["grupo"] == g, "tickets"].sum() > 0]
    if not grupos:
        return "<p class='muted'>No tickets.</p>"
    tot = {g: int(comp.loc[comp["grupo"] == g, "tickets"].sum()) for g in grupos}
    escala = max(tot.values())
    usados = [sg for sg in SEGMENTOS if comp.loc[comp["segmento"] == sg, "tickets"].sum() > 0]
    legend = "".join(f"<span><i style='background:{SEG_COLORES[sg][0]}'></i>{html.escape(sg)}</span>" for sg in usados)
    filas = []
    for g in grupos:
        c = comp[comp["grupo"] == g].set_index("segmento")["tickets"]
        # width exactly proportional; the number is printed only if it fits (otherwise it is in the tooltip)
        bloques = "".join(
            f"<div class='seg' style='width:{c[sg] / tot[g] * 100:.2f}%;background:{SEG_COLORES[sg][0]};"
            f"color:{SEG_COLORES[sg][1]}' title='{html.escape(g)} · {html.escape(sg)}: {int(c[sg])} tickets "
            f"({c[sg] / tot[g]:.0%})'>{int(c[sg]) if c[sg] / escala >= 0.04 else ''}</div>"
            for sg in usados if c[sg] > 0)
        chicos = [f"{sg} {int(c[sg])}" for sg in usados if 0 < c[sg] / escala < 0.04]
        extra = f"<div class='muted brk'>+ {html.escape(' · '.join(chicos))}</div>" if chicos else ""
        arriba = abajo = ""
        if corchetes and g == GRP_COMMITTED and s:
            n = tot[g]
            ent, eng, carry = int(s["delivered"]), int(s["engineering_done"]), int(s["carry_over_committed"])
            if eng:
                arriba = (f"<div class='band up' style='width:{eng / n * 100:.2f}%;background:{COLOR_ENG}'>"
                          f"<span style='color:{COLOR_ENG}'>Engineering done {eng} · {eng / n:.0%}"
                          + (f" (target {meta:.0%})" if meta else "") + "</span></div>")
            if carry:
                abajo = (f"<div class='band down' style='margin-left:{ent / n * 100:.2f}%;width:{carry / n * 100:.2f}%;"
                         f"background:{COLOR_CARRY}'><span style='color:{COLOR_CARRY}'>Committed carry over {carry}"
                         f" · {carry / n:.0%}</span></div>")
        alto = " style='padding-top:32px'" if arriba else ""  # label level with the bar, below the band
        filas.append(f"<div class='srow'><div class='lbl'{alto}>{html.escape(g)} · {tot[g]}</div>"
                     f"<div><div style='width:{tot[g] / escala * 100:.1f}%'>{arriba}<div class='stack'>{bloques}</div>"
                     f"{abajo}</div>{extra}</div></div>")
    return "".join(filas) + f"<div class='legend'>{legend}</div>"


def to_html(rep: dict, cfg: dict, jira_url: str | None = None) -> str:
    """One-page HTML report. Ticket keys link to their Jira page (jira_url, by default JIRA_URL from .env;
    "" = no links)."""
    base = str(load_env().get("JIRA_URL", "") if jira_url is None else jira_url).strip().rstrip("/")
    s = rep["summary"]
    m = cfg.get("metricas", {})
    u = "tickets"

    def kpi(label, value, sub="", estado=""):
        return (f"<div class='kpi {estado}'><div class='k'>{html.escape(label)}</div>"
                f"<div class='v'>{html.escape(value)}</div><div class='s'>{html.escape(sub)}</div></div>")

    def meta(v, objetivo):
        if v is None:
            return ""
        return "ok" if v >= objetivo else "bad"

    sin = s.get("sin_cierre", False)
    AL_CIERRE = "calculated at close"

    def res(label, value, sub="", estado=""):  # KPI that depends on the close snapshot
        return kpi(label, "—", AL_CIERRE) if sin else kpi(label, value, sub, estado)

    kpis = "".join([
        kpi("Total committed", f"{s['committed']} {u}"),
        kpi("Carried-in carry over", f"{s['carry_in']} {u}",
            f"{s['carry_in'] / s['committed']:.0%} of commitment" if s["committed"] else ""),
        res("Delivered", f"{s['delivered']} {u}"),
        res("Say/Do ratio", format_value(s["say_do_ratio"], "pct"),
            f"target {m.get('meta_say_do', 0.8) * 100:.0f}%", meta(s["say_do_ratio"], m.get("meta_say_do", .8))),
        res("Engineering delivery", format_value(s["engineering_delivery_ratio"], "pct"),
            f"target {m.get('meta_ingenieria', 0.9) * 100:.0f}%",
            meta(s["engineering_delivery_ratio"], m.get("meta_ingenieria", .9))),
        res("Carry over", f"{s['carry_over']} {u}", f"from commitment: {s['carry_over_committed']}"),
        res("Added scope", f"{s['added']} {u}", f"removed: {s['removed']}"),
        kpi("Blocked at start", f"{s['blocked_start']} {u}") if sin else
        kpi("Blocked", f"{s['blocked']} {u}", f"at start: {s['blocked_start']}"),
    ])
    extra = "".join(f"<tr><td>{html.escape(f['nombre'])}</td><td class='n'>{html.escape(f['texto'])}</td></tr>"
                    for f in rep["formulas"])

    est = rep["estados"]
    comp = rep["componentes"]
    if sin:
        est = est[["category", "tickets_start"]]
        est_bars = _bars([(r["category"], [r["tickets_start"]]) for _, r in est.iterrows()], ["Start"])
        comp_bars = _bars([(r["component"], [r["committed_tickets"], r["blocked_tickets"]])
                           for _, r in comp.iterrows()], ["Committed", "Blocked"]) if len(comp) else ""
    else:
        est_bars = _bars([(r["category"], [r["tickets_start"], r["tickets_end"]]) for _, r in est.iterrows()],
                         ["Start", "Close"])
        comp_bars = _bars([(r["component"], [r["committed_tickets"], r["delivered_tickets"], r["carry_over_tickets"],
                                             r["added_tickets"]])
                           for _, r in comp.iterrows()], ["Committed", "Delivered", "Carry over", "Added"]) if len(comp) else ""
    titulo_comp = ("Status at start (the outcome will show with the close snapshot)" if sin else
                   "Commitment vs outcome (how " + ("each ticket is doing to date)" if s["cierre_tipo"] == "intermedio"
                                                   else "each ticket ended at close)"))
    co_titulo = ("6 · Carry over analysis (calculated at close)" if sin else
                 f"6 · Carry over analysis ({len(rep['carry_over'])} tickets)")
    co = rep["carry_over"]
    co_bars = _bars([(k, [v]) for k, v in co.groupby("Reason")["Ticket"].count().sort_values(ascending=False).items()],
                    ["Tickets"]) if len(co) else ""
    cierre_txt = ("No close yet" if sin else
                  f"Close: {html.escape(s['cierre_ts'])} ({html.escape(TIPO_LABEL.get(s['cierre_tipo'], s['cierre_tipo']))})")

    # KPI cards of pages 3–6 (the same tiles as the app tabs)
    kpis_row = lambda tiles: f"<div class='kpis'>{''.join(tiles)}</div>"

    def dias_kpis(df, col):  # average / max days of a Blockers or Verifying table
        d = pd.to_numeric(df[col], errors="coerce") if len(df) and col in df else pd.Series(dtype=float)
        return (f"{d.mean():.1f}" if d.notna().any() else "—"), (f"{d.max():.0f}" if d.notna().any() else "—")

    bl, vf, ci = rep["blockers"], rep["verifying"], rep["carry_in"]
    bl_prom, bl_max = dias_kpis(bl, "Days blocked")
    momento = "at start" if sin else "to date" if s["cierre_tipo"] == "intermedio" else "at close"
    solo = f"only tickets {{}} {momento}"
    bl_kpis = kpis_row([kpi(f"Blocked {momento}", str(len(bl))), kpi("Blocked at start", str(s["blocked_start"])),
                        kpi(f"Average days blocked {momento}", bl_prom, solo.format("blocked")),
                        kpi(f"Max days blocked {momento}", bl_max, solo.format("blocked"))])
    vf_prom, vf_max = dias_kpis(vf, "Days in verifying")
    vf_kpis = kpis_row([kpi(f"In verifying {momento}", str(len(vf))),
                        kpi("In verifying at start", str(s["verifying_start"])),
                        kpi(f"Average days in verifying {momento}", vf_prom, solo.format("in verifying")),
                        kpi(f"Max days in verifying {momento}", vf_max, solo.format("in verifying"))])
    def dias_bars(df, col):  # days per ticket, like the app chart under the table
        if not len(df) or col not in df:
            return ""
        d = pd.to_numeric(df[col], errors="coerce").fillna(0)
        return ("<div style='margin-top:12px'>" + _bars([(k, [float(v)]) for k, v in zip(df["Ticket"], d)],
                                                        [col], unit="days", base=base) + "</div>")

    pct_comp = lambda v: format_value(v / s["committed"], "pct") if s["committed"] else "—"
    co_kpis = "" if sin else kpis_row([
        kpi("Tickets in carry over", str(len(co))),
        kpi("From the commitment", str(s["carry_over_committed"])),
        kpi("% of commitment", pct_comp(s["carry_over_committed"])),
        kpi("Carried 2+ sprints", str(int((co["Sprints carried"] > 1).sum()) if len(co) else 0))])
    ci_kpis = kpis_row([
        kpi("Carried-in carry over", f"{len(ci)} {u}"),
        kpi("% of commitment", pct_comp(len(ci))),
        kpi("Carried 3+ sprints", str(int((ci["Sprints carried"] >= 3).sum()) if len(ci) else 0)),
        kpi("Blocked at start", str(int((ci["Blocked at start"] == "Yes").sum()) if len(ci) else 0))])
    comp_cards = "" if sin else "<div class='kpis'>" + "".join(
        f"<div class='kpi'><div class='v' style='font-size:17px'>{html.escape(str(r['component']))}</div>"
        f"<div class='k' style='margin-top:6px'>Say/Do</div><div class='v'>{format_value(r['say_do'], 'pct')}</div>"
        f"<div class='k'>Engineering</div><div class='v'>{format_value(r['engineering_ratio'], 'pct')}</div>"
        f"<div class='s'>{r['committed_tickets']} committed tickets · {r['blocked_tickets']} blocked</div></div>"
        for _, r in comp.iterrows()) + "</div>"

    # page numbers: the component page only exists when the team reports components
    con_comp = len(comp) > 0
    num = dict(zip(["bl", "vf", "co"], range(4, 7) if con_comp else range(3, 6)))
    co_titulo = co_titulo.replace("6 ·", f"{num['co']} ·", 1)
    comp_html = (f"""<h2>3 · Breakdown by component</h2>
{comp_cards}
{comp_bars}
<div class="scroll" style="margin-top:12px">{_table(comp, pct_cols=['say_do', 'engineering_ratio'])}</div>
""" if con_comp else "")
    co_comp_html = (f"""<div><h3 class="muted" style="font-size:14px">By component</h3>{_bars([(k, [v]) for k, v in co.groupby('Component')['Ticket'].count().items()], ['Tickets']) if len(co) else ''}</div>"""
                    if "Component" in co else "")
    co_age_html = (f"""<div><h3 class="muted" style="font-size:14px">Age (# sprints)</h3>{_bars([(f'{k} sprint(s)', [v]) for k, v in co.groupby('Sprints carried')['Ticket'].count().items()], ['Tickets'])}</div>"""
                   if len(co) and "Sprints carried" in co else "")
    equipo = (cfg.get("_equipo") or {}).get("nombre")
    titulo = (f"{cfg.get('app', {}).get('titulo', 'Sprint Report')} — "
              + (f"{equipo} · " if equipo else "") + f"{s['sprint']}")
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(titulo)}</title>
<style>
:root{{--bg:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--line:#e4e3df;--ok:#008300;--bad:#c62f2e;--card:#fff;--link:#1f63b8}}
@media (prefers-color-scheme:dark){{:root{{--bg:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--line:#3a3a37;--card:#232321;--link:#7fb2ef}}}}
*{{box-sizing:border-box}}body{{margin:0;font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--ink)}}
.wrap{{max-width:1150px;margin:0 auto;padding:28px 20px 60px}}
h1{{font-size:24px;margin:0 0 4px}}h2{{font-size:18px;margin:36px 0 12px;padding-top:16px;border-top:1px solid var(--line)}}
.muted{{color:var(--ink2)}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin:18px 0}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}}
.kpi .k{{font-size:12px;color:var(--ink2)}}.kpi .v{{font-size:24px;font-weight:650;margin:2px 0}}.kpi .s{{font-size:12px;color:var(--ink2)}}
.kpi.ok .v::after{{content:" ✔";color:var(--ok);font-size:16px}}.kpi.bad .v::after{{content:" ▼";color:var(--bad);font-size:16px}}
table{{border-collapse:collapse;width:100%;font-size:13px;background:var(--card)}}
th,td{{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}}
th{{font-weight:600;color:var(--ink2);position:sticky;top:0;background:var(--card)}}td.n{{text-align:right;font-variant-numeric:tabular-nums}}
.scroll{{max-height:520px;overflow:auto;border:1px solid var(--line);border-radius:8px}}
.empty{{margin:0;padding:10px 14px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--ink2)}}
.mx{{width:auto;min-width:100%}}.mx th,.mx td{{text-align:center;padding:4px 6px;font-size:12px;border-bottom:1px solid var(--line)}}
.mx th.tk{{text-align:left;white-space:nowrap;position:static}}.mx td.on{{font-variant-numeric:tabular-nums}}
.mx tr.tot td,.mx tr.tot th{{border-top:2px solid var(--line)}}
@media print{{.mx td.on{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}}}
a.jira{{color:var(--link);text-decoration:none}}a.jira:hover{{text-decoration:underline}}
@media print{{a.jira{{color:inherit}}}}
.mx td.cm{{position:relative}}.mx td.cm::after{{content:"•";position:absolute;top:-2px;right:3px;font-size:13px;color:var(--ink)}}
.cm-key{{color:var(--ink)}}
.coms{{margin:10px 0 4px;font-size:13px}}.coms summary{{cursor:pointer;color:var(--ink2);font-size:14px;margin-bottom:6px}}
.com{{display:grid;grid-template-columns:90px 1fr;gap:8px;padding:6px 0;border-bottom:1px solid var(--line)}}
.com ul{{margin:0;padding-left:16px}}.com li{{margin:2px 0}}
.tbl{{overflow-x:auto;border:1px solid var(--line);border-radius:8px}}
.tbl.collapsed tr.extra{{display:none}}
.more{{margin:6px 0 2px;font:inherit;font-size:13px;padding:5px 12px;border:1px solid var(--line);border-radius:6px;
background:var(--card);color:var(--ink);cursor:pointer}}.more:hover{{border-color:var(--ink2)}}
@media print{{.tbl.collapsed tr.extra{{display:table-row}}.more{{display:none}}.tbl{{overflow:visible}}}}
.empty.ok::before{{content:"✔ ";color:var(--ok)}}
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:20px}}@media(max-width:800px){{.grid2{{grid-template-columns:1fr}}}}
.grid3{{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:20px}}
.bars .row{{display:grid;grid-template-columns:150px 1fr;gap:10px;align-items:center;margin:6px 0}}
.bars .lbl{{font-size:13px;color:var(--ink2);text-align:right}}
.bar{{display:flex;align-items:center;gap:6px;height:16px;margin:2px 0}}
.bar .fill{{height:12px;border-radius:0 4px 4px 0;min-width:2px}}.bar span{{font-size:12px;color:var(--ink2)}}
.legend{{display:flex;gap:14px;font-size:12px;color:var(--ink2);margin:8px 0 6px}}
.legend i{{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}}
.legend{{flex-wrap:wrap}}
.insight{{font-size:13px;margin:8px 0 2px;line-height:1.5}}
.srow{{display:grid;grid-template-columns:150px 1fr;gap:10px;align-items:start;margin:10px 0}}
.srow .lbl{{font-size:13px;color:var(--ink2);text-align:right;line-height:28px}}
.stack{{display:flex;height:28px;min-width:2px;position:relative}}
.band{{height:5px;border-radius:3px;position:relative}}
.band span{{position:absolute;left:50%;transform:translateX(-50%);white-space:nowrap;font-size:13px;font-weight:600}}
.band.up{{margin:24px 0 3px}} .band.up span{{bottom:8px}}
.band.down{{margin:3px 0 26px}} .band.down span{{top:8px}}

.seg{{flex:none;border-radius:4px;border-right:2px solid var(--bg);display:flex;align-items:center;padding-left:6px;
font-size:12px;font-weight:600;white-space:nowrap}}
.seg:last-child{{border-right:0}}
.brk{{font-size:12px;margin-top:4px}}
@media print{{.seg{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}}}
@media print{{.scroll{{max-height:none;overflow:visible}}h2{{break-before:page}}}}
</style></head><body><div class="wrap">
<h1>{html.escape(titulo)}</h1>
<div class="muted">Start: {html.escape(s['inicio_ts'])} · {cierre_txt} ·
Generated {datetime.now():%Y-%m-%d %H:%M} · Unit: tickets</div>
{f'<div class="muted">{html.escape(texto_sprints_jira(s))}</div>' if texto_sprints_jira(s) else ''}

<h2>1 · Sprint Summary</h2>
<div class="kpis">{kpis}</div>
<h3 class="muted" style="font-size:14px;margin-top:18px">{html.escape(titulo_comp)}</h3>
{_stack(rep['composicion'], corchetes=not sin, s=s, meta=m.get('meta_ingenieria'))}
<table style="max-width:520px"><thead><tr><th>Formula</th><th>Value</th></tr></thead><tbody>{extra}</tbody></table>

<h2>2 · Breakdown by status</h2>
<div class="grid2"><div>{est_bars}</div><div>{_table(est, pct_cols=['pct_tickets_end'])}</div></div>
{_transiciones_html(rep)}

{comp_html}
<h2>{num['bl']} · Blockers dashboard ({len(rep['blockers'])})</h2>
{bl_kpis}
{_scroll_table(bl, "No blockers in this snapshot", base=base)}
{dias_bars(bl, "Days blocked")}
{_matriz_por_dia(rep, "blocked", base)}

<h2>{num['vf']} · Verifying ({len(rep['verifying'])})</h2>
{vf_kpis}
{_scroll_table(vf, "No tickets in verifying in this snapshot", base=base)}
{dias_bars(vf, "Days in verifying")}
{_matriz_por_dia(rep, "verifying", base)}

<h2>{html.escape(co_titulo)}</h2>
{co_kpis}
<div class="grid3"><div><h3 class="muted" style="font-size:14px">By reason</h3>{co_bars}</div>
{co_comp_html}{co_age_html}</div>
{_scroll_table(co, "No carry over: every ticket was delivered" if not sin else
                "Carry over is calculated at sprint close", "margin-top:12px", ok=not sin, base=base)}
<h3 class="muted" style="font-size:14px;margin-top:18px">Carry over brought in from previous sprints ({len(rep['carry_in'])} tickets)</h3>
{ci_kpis}
{_scroll_table(ci, "No committed ticket comes from a previous sprint", base=base)}
</div></body></html>"""
