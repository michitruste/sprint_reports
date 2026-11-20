"""Command-line extraction (to schedule with Windows Task Scheduler / cron).

Examples:
    python extract.py start
    python extract.py close
    python extract.py close --sprint "PI34.1"
    python extract.py mid
    python extract.py report                 # only regenerates the Power BI CSVs + HTML of the latest sprint
    python extract.py rebuild --sprint PI39.4   # rebuilds start/close from the Jira history (changelog)
    python extract.py close --team payments     # only one team (several: --team qa,payments)

Without --team every team in config.yaml is processed (teams with no filter/JQL yet are skipped), so
the scheduled tasks cover new teams without changes. An error in one team does not stop the others.

The old Spanish names (inicio / cierre / intermedio / reporte) still work, so existing
scheduled tasks keep running.

Each run, for each team:
  1) saves the snapshot to data/teams/<team>/snapshots/<sprint>/
  2) regenerates the Power BI CSVs in data/teams/<team>/powerbi/ (and all teams together in data/powerbi/)
  3) on close, saves the HTML report to data/teams/<team>/reports/
  4) writes a log to data/logs/
"""
from __future__ import annotations

import argparse
import sys
import traceback
from datetime import datetime

from core.config import data_dir, data_root, has_filter, list_teams, load_config, normaliza_sprint
from core.export import export_powerbi, to_html
from core.metrics import build_report
from core.reconstruct import reconstruir
from core.snapshots import TIPO_ALIAS, extract, list_snapshots, load_notes, load_snapshot, opciones_sprint, slug

ACCIONES = ["start", "close", "mid", "report", "rebuild", "inicio", "cierre", "intermedio", "reporte", "reconstruir"]


def guardar_html(cfg, sprint=None, log=print):
    lst = list_snapshots(cfg)
    if lst.empty:
        return None
    sprint = sprint or lst.iloc[0]["sprint"]
    ini, fin = opciones_sprint(lst[lst["sprint"] == sprint])
    fin = fin[fin["tipo"] == "cierre"]
    if ini.empty:
        log(f"Sprint {sprint} has no start snapshot; no HTML is generated.")
        return None
    rep = build_report(load_snapshot(ini["archivo"].iloc[0]),
                       load_snapshot(fin["archivo"].iloc[0]) if len(fin) else None, cfg, load_notes(cfg))
    out = data_dir(cfg) / "reports"
    out.mkdir(exist_ok=True)
    path = out / f"{slug(sprint)}.html"
    path.write_text(to_html(rep, cfg), encoding="utf-8")
    log(f"HTML report: {path}")
    return path


def main():
    ap = argparse.ArgumentParser(description="Pulls a Jira snapshot for the sprint report")
    ap.add_argument("tipo", choices=ACCIONES, metavar="{start,close,mid,report,rebuild}")
    ap.add_argument("--sprint", help="Sprint name (otherwise the active sprint is detected). "
                                     "Required by rebuild; several separated by commas: PI39.3,PI39.4")
    ap.add_argument("--team", help="Team id(s) from config.yaml, separated by commas. Default: all teams")
    args = ap.parse_args()
    accion = {"report": "reporte", "rebuild": "reconstruir"}.get(args.tipo, TIPO_ALIAS.get(args.tipo, args.tipo))
    if accion == "reconstruir" and not args.sprint:
        ap.error("rebuild needs --sprint (e.g. --sprint PI39.4)")

    todos = [t["id"] for t in list_teams()]
    equipos = [t.strip() for t in args.team.split(",") if t.strip()] if args.team and args.team != "all" else todos
    desconocidos = [t for t in equipos if t not in todos]
    if desconocidos:
        ap.error(f"unknown team(s): {', '.join(desconocidos)}. Teams: {', '.join(todos)}")

    logs_dir = data_root(load_config()) / "logs"
    logs_dir.mkdir(exist_ok=True)
    logfile = open(logs_dir / f"{datetime.now():%Y%m%d-%H%M%S}_{args.tipo}.log", "w", encoding="utf-8")

    def log(msg):
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        print(line)
        logfile.write(line + "\n")
        logfile.flush()

    fallos = []
    try:
        for tid in equipos:
            cfg = load_config(tid)
            log(f"##### Team {cfg['_equipo']['nombre']} ({tid}) #####")
            if accion != "reporte" and not has_filter(cfg):
                log("No filter or JQL configured for this team: skipped.")
                continue
            try:
                ejecutar(cfg, accion, args.sprint, log)
            except Exception as e:
                log(f"ERROR: {e}")
                logfile.write(traceback.format_exc())
                fallos.append(tid)
        if fallos:
            log(f"Finished with errors in: {', '.join(fallos)}")
            sys.exit(1)
        log("OK")
    finally:
        logfile.close()


def ejecutar(cfg: dict, accion: str, sprint_arg: str | None, log) -> None:
    """Runs one action (start / close / mid / report / rebuild) for one team."""
    sprint = sprint_arg
    if accion == "reconstruir":
        nombres = [s.strip() for s in sprint_arg.split(",") if s.strip()]
        for nombre in nombres:
            log(f"=== Rebuilding {nombre} from the Jira history ===")
            reconstruir(cfg, nombre, log=log)
        files = export_powerbi(cfg)
        log(f"Power BI: {len(files)} CSVs updated in {data_dir(cfg) / 'powerbi'}")
        for nombre in nombres:
            guardar_html(cfg, normaliza_sprint(nombre, cfg), log)
        return
    if accion != "reporte":
        df, path = extract(cfg, accion, sprint_arg, log=log)
        sprint = load_snapshot(path)["sprint"].iloc[0] if len(df) else sprint_arg
    files = export_powerbi(cfg)
    log(f"Power BI: {len(files)} CSVs updated in {data_dir(cfg) / 'powerbi'}")
    if accion in ("cierre", "reporte"):
        guardar_html(cfg, sprint, log)


if __name__ == "__main__":
    main()
