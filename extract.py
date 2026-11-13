"""Extracción por línea de comandos (para programarla con el Programador de tareas / cron).

Ejemplos:
    python extract.py inicio
    python extract.py cierre
    python extract.py cierre --sprint "QA Sprint 42"
    python extract.py intermedio
    python extract.py reporte                # sólo regenera CSV de Power BI + HTML del último sprint

Cada ejecución:
  1) guarda el snapshot en data/snapshots/<sprint>/
  2) regenera los CSV de Power BI en data/powerbi/
  3) si es cierre, guarda el reporte HTML en data/reportes/
  4) escribe un log en data/logs/
"""
from __future__ import annotations

import argparse
import sys
import traceback
from datetime import datetime

from core.config import data_dir, load_config
from core.export import export_powerbi, to_html
from core.metrics import build_report
from core.snapshots import extract, list_snapshots, load_notes, load_snapshot, slug


def guardar_html(cfg, sprint=None, log=print):
    lst = list_snapshots(cfg)
    if lst.empty:
        return None
    sprint = sprint or lst.iloc[0]["sprint"]
    g = lst[lst["sprint"] == sprint]
    ini = g[g["tipo"] == "inicio"].sort_values("fecha")
    fin = g[g["tipo"] == "cierre"].sort_values("fecha")
    if ini.empty:
        log(f"El sprint {sprint} no tiene snapshot de inicio; no se genera HTML.")
        return None
    rep = build_report(load_snapshot(ini["archivo"].iloc[0]),
                       load_snapshot(fin["archivo"].iloc[-1]) if len(fin) else None, cfg, load_notes(cfg))
    out = data_dir(cfg) / "reportes"
    out.mkdir(exist_ok=True)
    path = out / f"{slug(sprint)}.html"
    path.write_text(to_html(rep, cfg), encoding="utf-8")
    log(f"Reporte HTML: {path}")
    return path


def main():
    ap = argparse.ArgumentParser(description="Extrae un snapshot de Jira para el reporte de sprint")
    ap.add_argument("tipo", choices=["inicio", "cierre", "intermedio", "reporte"])
    ap.add_argument("--sprint", help="Nombre del sprint (si no, se detecta el sprint activo)")
    args = ap.parse_args()

    cfg = load_config()
    logs_dir = data_dir(cfg) / "logs"
    logs_dir.mkdir(exist_ok=True)
    logfile = open(logs_dir / f"{datetime.now():%Y%m%d-%H%M%S}_{args.tipo}.log", "w", encoding="utf-8")

    def log(msg):
        line = f"[{datetime.now():%H:%M:%S}] {msg}"
        print(line)
        logfile.write(line + "\n")
        logfile.flush()

    try:
        sprint = args.sprint
        if args.tipo != "reporte":
            df, path = extract(cfg, args.tipo, args.sprint, log=log)
            sprint = load_snapshot(path)["sprint"].iloc[0] if len(df) else args.sprint
        files = export_powerbi(cfg)
        log(f"Power BI: {len(files)} CSV actualizados en {data_dir(cfg) / 'powerbi'}")
        if args.tipo in ("cierre", "reporte"):
            guardar_html(cfg, sprint, log)
        log("OK")
    except Exception as e:
        log(f"ERROR: {e}")
        logfile.write(traceback.format_exc())
        sys.exit(1)
    finally:
        logfile.close()


if __name__ == "__main__":
    main()
