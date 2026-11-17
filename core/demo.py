"""Genera snapshots de ejemplo para probar la app sin conectarse a Jira."""
from __future__ import annotations

import random
from datetime import datetime, timedelta

import pandas as pd

from .snapshots import COLUMNAS, save_snapshot

NOMBRES = ["Ana López", "Carlos Ruiz", "María Pérez", "Jorge Díaz", "Lucía Gómez", "Sin asignar"]
TAREAS = ["Pipeline de regresión", "Refactor del runner", "Reporte de cobertura", "Fix flaky tests",
          "Soporte API v2", "Migrar a Playwright", "Mocks de pagos", "Paralelizar suite",
          "Dashboard de resultados", "Data seeding", "Retry policy", "Logs estructurados"]
RAZONES = ["Esperando ambiente QA", "Dependencia de otro equipo", "Falta acceso a BD",
           "Bug en librería externa", "Pendiente definición de negocio"]
EQUIPOS = ["DevOps", "Backend Core", "Seguridad", "Producto"]
COMENTARIOS = ["Sigo esperando respuesta del equipo dueño.", "Se escaló con el líder técnico.",
               "Ambiente caído desde ayer, ticket abierto con infraestructura.",
               "Ya hay workaround, falta validarlo."]

STATUS_POR_CAT = {"To Do": "To Do", "In Progress": "In Progress", "Verifying": "Verifying",
                  "Ready for Acceptance": "Ready for Acceptance", "Done": "Done", "Blocked": "Blocked"}


def _row(key, cat, comp, sprints, rnd, ts):
    bloq = cat == "Blocked"
    desde = (ts - timedelta(days=rnd.randint(1, 9))).strftime("%Y-%m-%d %H:%M:%S") if bloq else ""
    con_comentario = bloq and rnd.random() < .8
    return {
        "ultimo_comentario": f"{rnd.choice(NOMBRES[:-1])}: {rnd.choice(COMENTARIOS)}" if con_comentario else "",
        "fecha_ultimo_comentario": (ts - timedelta(days=rnd.randint(0, 3), hours=rnd.randint(1, 8)))
                                   .strftime("%Y-%m-%d %H:%M:%S") if con_comentario else "",
        "key": key, "summary": f"{rnd.choice(TAREAS)} ({comp})",
        "issue_type": rnd.choice(["Story", "Story", "Task", "Bug"]),
        "status": STATUS_POR_CAT[cat], "categoria": cat, "status_category_jira": "",
        "assignee": rnd.choice(NOMBRES), "reporter": "PO", "priority": rnd.choice(["High", "Medium", "Low"]),
        "componentes": comp, "componente": comp, "labels": "",
        "sprints": "; ".join(sprints), "sprint_actual": sprints[-1], "num_sprints": len(sprints),
        "bloqueado": bloq, "flagged": "", "bloqueado_desde": desde,
        "dias_bloqueado": (ts - datetime.strptime(desde, "%Y-%m-%d %H:%M:%S")).days if bloq else None,
        "razon_bloqueo": rnd.choice(RAZONES) if bloq and rnd.random() < .6 else "",
        "equipo_responsable": rnd.choice(EQUIPOS) if bloq and rnd.random() < .6 else "",
        "eta": "", "proxima_accion": "", "created": "", "updated": ts.strftime("%Y-%m-%d %H:%M:%S"),
        "resolutiondate": "", "parent": "",
    }


def generate(cfg: dict, n_sprints: int = 4, seed: int = 7) -> list[str]:
    rnd = random.Random(seed)
    comps = list(cfg.get("componentes", {}).get("valores", ["Automation", "Framework"])) or ["Automation"]
    hoy = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
    # último martes
    hoy -= timedelta(days=(hoy.weekday() - 1) % 7)
    paths, contador, arrastre = [], 100, []
    for i in range(n_sprints):
        nombre = f"DEMO Sprint {i + 1}"
        t_ini = hoy - timedelta(weeks=n_sprints - i)
        t_fin = t_ini + timedelta(days=7, hours=8, minutes=30)
        inicio, cierre = [], []
        # tickets arrastrados del sprint anterior + nuevos
        items = [(k, c, s + [nombre]) for k, c, s in arrastre]
        for _ in range(rnd.randint(14, 20)):
            contador += 1
            items.append((f"QA-{contador}", rnd.choice(comps), [nombre]))
        nuevo_arrastre = []
        for key, comp, sp in items:
            inicio.append(_row(key, rnd.choice(["To Do"] * 6 + ["In Progress", "Blocked"]), comp, sp, rnd, t_ini))
            r = rnd.random()
            fin_cat = ("Done" if r < .62 else "Ready for Acceptance" if r < .72 else "Verifying" if r < .80
                       else "In Progress" if r < .88 else "Blocked" if r < .95 else "To Do")
            if rnd.random() < .04:  # removido del sprint
                continue
            cierre.append(_row(key, fin_cat, comp, sp, rnd, t_fin))
            if fin_cat != "Done":
                nuevo_arrastre.append((key, comp, sp))
        for _ in range(rnd.randint(1, 4)):  # scope agregado
            contador += 1
            cierre.append(_row(f"QA-{contador}", rnd.choice(["Done", "In Progress", "To Do"]),
                               rnd.choice(comps), [nombre], rnd, t_fin))
        arrastre = nuevo_arrastre
        for tipo, rows, ts in (("inicio", inicio, t_ini), ("cierre", cierre, t_fin)):
            df = pd.DataFrame(rows).reindex(columns=[c for c in COLUMNAS
                                                     if c not in ("sprint", "snapshot_tipo", "snapshot_ts")])
            paths.append(str(save_snapshot(df, cfg, nombre, tipo, ts)))
    return paths
