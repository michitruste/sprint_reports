"""Exportes: CSV para Power BI, Excel del reporte y reporte HTML autocontenido."""
from __future__ import annotations

import html
import io
from datetime import datetime

import pandas as pd

from .config import data_dir, normaliza_sprint
from .metrics import (SEG_COLORES, SEG_ENTREGADO, SEG_INGENIERIA, SEG_REMOVIDO, SEGMENTOS, build_report,
                      format_value, history)
from .snapshots import list_snapshots, load_notes, load_snapshot


# --------------------------------------------------------------- Power BI
def export_powerbi(cfg: dict) -> list[str]:
    """Regenera la carpeta data/powerbi con tablas planas listas para Power BI.

    Archivos:
      snapshots.csv          todos los snapshots apilados (un renglón por ticket por snapshot)
      resumen_sprints.csv    una fila por sprint con todas las métricas y fórmulas
      detalle_tickets.csv    comparación inicio vs cierre por ticket y su resultado
      blockers.csv           bloqueados al cierre de cada sprint
      carry_over.csv         carry over de cada sprint
    """
    out = data_dir(cfg) / "powerbi"
    out.mkdir(parents=True, exist_ok=True)
    lst = list_snapshots(cfg)
    if lst.empty:
        return []
    notes = load_notes(cfg)

    todos = pd.concat([load_snapshot(p) for p in lst["archivo"]], ignore_index=True)
    todos["sprint"] = todos["sprint"].map(lambda x: normaliza_sprint(x, cfg))
    todos.to_csv(out / "snapshots.csv", index=False, encoding="utf-8-sig")

    detalles, blockers, carry = [], [], []
    for sprint, g in lst.groupby("sprint"):
        ini = g[g["tipo"] == "inicio"].sort_values("fecha")
        fin = g[g["tipo"].isin(["cierre", "intermedio"])].sort_values(["tipo", "fecha"])
        if ini.empty:
            continue
        cierre = g[g["tipo"] == "cierre"].sort_values("fecha")
        end_path = cierre["archivo"].iloc[-1] if len(cierre) else (fin["archivo"].iloc[-1] if len(fin) else None)
        rep = build_report(load_snapshot(ini["archivo"].iloc[0]),
                           load_snapshot(end_path) if end_path else None, cfg, notes)
        det = rep["detalle"][["key", "summary", "issue_type", "componente", "assignee", "categoria_ini",
                              "categoria_fin", "resultado", "en_inicio", "en_cierre",
                              "bloqueado_fin", "num_sprints"]].copy()
        det.insert(0, "sprint", sprint)
        detalles.append(det)
        for df, acc in ((rep["blockers"], blockers), (rep["carry_over"], carry)):
            df = df.copy()
            df.insert(0, "sprint", sprint)
            acc.append(df)

    hist = history(cfg, lst, load_snapshot)
    hist.to_csv(out / "resumen_sprints.csv", index=False, encoding="utf-8-sig")
    for name, parts in (("detalle_tickets", detalles), ("blockers", blockers), ("carry_over", carry)):
        (pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()) \
            .to_csv(out / f"{name}.csv", index=False, encoding="utf-8-sig")
    return [str(p) for p in sorted(out.glob("*.csv"))]


# ------------------------------------------------------------------ Excel
def to_excel(rep: dict) -> bytes:
    buf = io.BytesIO()
    s = rep["summary"]
    r = (lambda v: "— (se calcula al cierre)") if s.get("sin_cierre") else (lambda v: v)
    resumen = pd.DataFrame(
        [("Sprint", s["sprint"]), ("Snapshot inicio", s["inicio_ts"]), ("Snapshot cierre", s["cierre_ts"]),
         ("Total committed (tickets)", s["committed"]),
         ("Delivered (tickets)", r(s["delivered"])),
         ("Engineering done (tickets)", r(s["engineering_done"])),
         ("Carry over (tickets)", r(s["carry_over"])),
         ("Added scope (tickets)", r(s["added"])),
         ("Removed (tickets)", r(s["removed"])), ("Blocked (tickets)", s["blocked"])]
        + [(f["nombre"], f["texto"]) for f in rep["formulas"]],
        columns=["Métrica", "Valor"])
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        resumen.to_excel(xw, sheet_name="1 Sprint Summary", index=False)
        rep["estados"].to_excel(xw, sheet_name="2 Por estado", index=False)
        rep["flujo"].to_excel(xw, sheet_name="2b Flujo inicio-cierre")
        rep["componentes"].to_excel(xw, sheet_name="3 Por componente", index=False)
        rep["blockers"].to_excel(xw, sheet_name="4 Blockers", index=False)
        rep["carry_over"].to_excel(xw, sheet_name="5 Carry over", index=False)
        rep["carry_in"].to_excel(xw, sheet_name="5b Carry over traído", index=False)
        rep["detalle"][["key", "summary", "issue_type", "componente", "assignee", "categoria_ini",
                        "categoria_fin", "resultado"]] \
            .to_excel(xw, sheet_name="Detalle", index=False)
        for ws in xw.book.worksheets:
            for col in ws.columns:
                width = max(len(str(c.value or "")) for c in col[:200])
                ws.column_dimensions[col[0].column_letter].width = min(max(10, width + 2), 60)
            ws.freeze_panes = "A2"
    return buf.getvalue()


# ------------------------------------------------------------------- HTML
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]


def _table(df: pd.DataFrame, pct_cols=(), num_cols=()) -> str:
    if df is None or df.empty:
        return "<p class='muted'>Sin datos.</p>"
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
            tds.append(f"<td{cls}>{html.escape(t)}</td>")
        body.append("<tr>" + "".join(tds) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def _bars(rows: list[tuple[str, list[float]]], series: list[str], unit="tickets") -> str:
    """Barras horizontales agrupadas en HTML/CSS (sin librerías)."""
    mx = max([v for _, vals in rows for v in vals] + [1])
    legend = "".join(f"<span><i style='background:{SERIES[i]}'></i>{html.escape(s)}</span>"
                     for i, s in enumerate(series)) if len(series) > 1 else ""
    out = [f"<div class='legend'>{legend}</div>" if legend else ""]
    for label, vals in rows:
        bars = "".join(
            f"<div class='bar' title='{html.escape(label)} · {html.escape(series[i])}: {v:g} {unit}'>"
            f"<div class='fill' style='width:{v / mx * 100:.1f}%;background:{SERIES[i]}'></div>"
            f"<span>{v:g}</span></div>" for i, v in enumerate(vals))
        out.append(f"<div class='row'><div class='lbl'>{html.escape(str(label))}</div><div>{bars}</div></div>")
    return "<div class='bars'>" + "".join(out) + "</div>"


def _stack(comp: pd.DataFrame, corchetes: bool = True) -> str:
    """Barras apiladas (HTML/CSS) de lo comprometido y lo agregado, en una misma escala."""
    grupos = [g for g in ("Comprometido", "Agregado") if comp.loc[comp["grupo"] == g, "tickets"].sum() > 0]
    if not grupos:
        return "<p class='muted'>Sin tickets.</p>"
    tot = {g: int(comp.loc[comp["grupo"] == g, "tickets"].sum()) for g in grupos}
    escala = max(tot.values())
    usados = [sg for sg in SEGMENTOS if comp.loc[comp["segmento"] == sg, "tickets"].sum() > 0]
    legend = "".join(f"<span><i style='background:{SEG_COLORES[sg][0]}'></i>{html.escape(sg)}</span>" for sg in usados)
    filas = []
    for g in grupos:
        c = comp[comp["grupo"] == g].set_index("segmento")["tickets"]
        # ancho exactamente proporcional; el número sólo se imprime si cabe (si no, queda en el tooltip)
        bloques = "".join(
            f"<div class='seg' style='width:{c[sg] / tot[g] * 100:.2f}%;background:{SEG_COLORES[sg][0]};"
            f"color:{SEG_COLORES[sg][1]}' title='{html.escape(g)} · {html.escape(sg)}: {int(c[sg])} tickets "
            f"({c[sg] / tot[g]:.0%})'>{int(c[sg]) if c[sg] / escala >= 0.04 else ''}</div>"
            for sg in usados if c[sg] > 0)
        extra = ""
        if corchetes and g == "Comprometido":
            n = tot[g]
            ent, eng = int(c[SEG_ENTREGADO]), int(c[SEG_ENTREGADO] + c[SEG_INGENIERIA])
            carry = n - int(c[SEG_REMOVIDO]) - ent
            extra = (f"<div class='muted brk'>Engineering done: <b>{eng}</b> ({eng / n:.0%}) = Entregado + En verificación/aceptación"
                     f" · Carry over del compromiso: <b>{carry}</b> ({carry / n:.0%})</div>")
        filas.append(f"<div class='srow'><div class='lbl'>{html.escape(g)} · {tot[g]}</div><div>"
                     f"<div class='stack' style='width:{tot[g] / escala * 100:.1f}%'>{bloques}</div>{extra}</div></div>")
    return f"<div class='legend'>{legend}</div>" + "".join(filas)


def to_html(rep: dict, cfg: dict) -> str:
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
    AL_CIERRE = "se calcula al cierre"

    def res(label, value, sub="", estado=""):  # KPI que depende del cierre
        return kpi(label, "—", AL_CIERRE) if sin else kpi(label, value, sub, estado)

    kpis = "".join([
        kpi("Total committed", f"{s['committed']} {u}"),
        kpi("Carry over traído", f"{s['carry_in']} {u}",
            f"{s['carry_in'] / s['committed']:.0%} del compromiso" if s["committed"] else ""),
        res("Delivered", f"{s['delivered']} {u}"),
        res("Say/Do ratio", format_value(s["say_do_ratio"], "pct"),
            f"meta {m.get('meta_say_do', 0.8) * 100:.0f}%", meta(s["say_do_ratio"], m.get("meta_say_do", .8))),
        res("Engineering delivery", format_value(s["engineering_delivery_ratio"], "pct"),
            f"meta {m.get('meta_ingenieria', 0.9) * 100:.0f}%",
            meta(s["engineering_delivery_ratio"], m.get("meta_ingenieria", .9))),
        res("Carry over", f"{s['carry_over']} {u}", f"del compromiso: {s['carry_over_committed']}"),
        res("Added scope", f"{s['added']} {u}", f"removidos: {s['removed']}"),
        kpi("Blocked al inicio", f"{s['blocked_start']} {u}") if sin else
        kpi("Blocked", f"{s['blocked']} {u}", f"al inicio: {s['blocked_start']}"),
    ])
    extra = "".join(f"<tr><td>{html.escape(f['nombre'])}</td><td class='n'>{html.escape(f['texto'])}</td></tr>"
                    for f in rep["formulas"])

    est = rep["estados"]
    comp = rep["componentes"]
    if sin:
        est = est[["categoria", "tickets_inicio"]]
        est_bars = _bars([(r["categoria"], [r["tickets_inicio"]]) for _, r in est.iterrows()], ["Inicio"])
        comp_bars = _bars([(r["componente"], [r["committed_tickets"], r["blocked_tickets"]])
                           for _, r in comp.iterrows()], ["Committed", "Bloqueados"]) if len(comp) else ""
    else:
        est_bars = _bars([(r["categoria"], [r["tickets_inicio"], r["tickets_cierre"]]) for _, r in est.iterrows()],
                         ["Inicio", "Cierre"])
        comp_bars = _bars([(r["componente"], [r["committed_tickets"], r["delivered_tickets"], r["carry_over_tickets"]])
                           for _, r in comp.iterrows()], ["Committed", "Delivered", "Carry over"]) if len(comp) else ""
    titulo_comp = ("Estado al inicio (el resultado se verá con el snapshot de cierre)" if sin else
                   "Compromiso vs resultado (cómo " + ("va cada ticket a la fecha)" if s["cierre_tipo"] == "intermedio"
                                                      else "terminó cada ticket al cierre)"))
    co_titulo = ("5 · Carry over analysis (se calcula al cierre)" if sin else
                 f"5 · Carry over analysis ({len(rep['carry_over'])} tickets)")
    co = rep["carry_over"]
    co_bars = _bars([(k, [v]) for k, v in co.groupby("Motivo")["Ticket"].count().sort_values(ascending=False).items()],
                    ["Tickets"]) if len(co) else ""

    titulo = f"{cfg.get('app', {}).get('titulo', 'Sprint Report')} — {s['sprint']}"
    return f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(titulo)}</title>
<style>
:root{{--bg:#fcfcfb;--ink:#0b0b0b;--ink2:#52514e;--line:#e4e3df;--ok:#008300;--bad:#c62f2e;--card:#fff}}
@media (prefers-color-scheme:dark){{:root{{--bg:#1a1a19;--ink:#f0efec;--ink2:#c3c2b7;--line:#3a3a37;--card:#232321}}}}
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
.grid2{{display:grid;grid-template-columns:1fr 1fr;gap:20px}}@media(max-width:800px){{.grid2{{grid-template-columns:1fr}}}}
.bars .row{{display:grid;grid-template-columns:150px 1fr;gap:10px;align-items:center;margin:6px 0}}
.bars .lbl{{font-size:13px;color:var(--ink2);text-align:right}}
.bar{{display:flex;align-items:center;gap:6px;height:16px;margin:2px 0}}
.bar .fill{{height:12px;border-radius:0 4px 4px 0;min-width:2px}}.bar span{{font-size:12px;color:var(--ink2)}}
.legend{{display:flex;gap:14px;font-size:12px;color:var(--ink2);margin-bottom:6px}}
.legend i{{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}}
.legend{{flex-wrap:wrap}}
.srow{{display:grid;grid-template-columns:150px 1fr;gap:10px;align-items:start;margin:10px 0}}
.srow .lbl{{font-size:13px;color:var(--ink2);text-align:right;line-height:28px}}
.stack{{display:flex;height:28px;min-width:2px}}
.seg{{flex:none;border-radius:4px;border-right:2px solid var(--bg);display:flex;align-items:center;padding-left:6px;
font-size:12px;font-weight:600;white-space:nowrap}}
.seg:last-child{{border-right:0}}
.brk{{font-size:12px;margin-top:4px}}
@media print{{.seg{{-webkit-print-color-adjust:exact;print-color-adjust:exact}}}}
@media print{{.scroll{{max-height:none;overflow:visible}}h2{{break-before:page}}}}
</style></head><body><div class="wrap">
<h1>{html.escape(titulo)}</h1>
<div class="muted">Inicio: {html.escape(s['inicio_ts'])} · {'Sin cierre todavía' if sin else f"Cierre: {html.escape(s['cierre_ts'])} ({html.escape(s['cierre_tipo'])})"} ·
Generado {datetime.now():%Y-%m-%d %H:%M} · Unidad: tickets</div>

<h2>1 · Sprint Summary</h2>
<div class="kpis">{kpis}</div>
<h3 class="muted" style="font-size:14px;margin-top:18px">{html.escape(titulo_comp)}</h3>
{_stack(rep['composicion'], corchetes=not sin)}
<table style="max-width:520px"><thead><tr><th>Fórmula</th><th>Valor</th></tr></thead><tbody>{extra}</tbody></table>

<h2>2 · Breakdown por estado</h2>
<div class="grid2"><div>{est_bars}</div><div>{_table(est, pct_cols=['pct_tickets_cierre'])}</div></div>
<h3 class="muted" style="font-size:14px;margin-top:18px">Flujo de lo comprometido (fila = estado al inicio, columna = estado al cierre)</h3>
{_table(rep['flujo'].reset_index())}

<h2>3 · Breakdown por componente</h2>
{comp_bars}
<div class="scroll" style="margin-top:12px">{_table(comp, pct_cols=['say_do', 'engineering_ratio'])}</div>

<h2>4 · Dashboard de Blockers ({len(rep['blockers'])})</h2>
<div class="scroll">{_table(rep['blockers'])}</div>

<h2>{html.escape(co_titulo)}</h2>
<div class="grid2"><div><h3 class="muted" style="font-size:14px">Por motivo</h3>{co_bars}</div>
<div><h3 class="muted" style="font-size:14px">Por componente</h3>{_bars([(k, [v]) for k, v in co.groupby('Component')['Ticket'].count().items()], ['Tickets']) if len(co) else ''}</div></div>
<div class="scroll" style="margin-top:12px">{_table(co)}</div>
<h3 class="muted" style="font-size:14px;margin-top:18px">Carry over traído de sprints anteriores ({len(rep['carry_in'])} tickets)</h3>
<div class="scroll">{_table(rep['carry_in'])}</div>
</div></body></html>"""
