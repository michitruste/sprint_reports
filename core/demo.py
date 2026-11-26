"""Generates sample snapshots to try the app without connecting to Jira."""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta

import pandas as pd

from .snapshots import COLUMNAS, save_snapshot

NOMBRES = ["Alex Kim", "Sam Rivera", "Jordan Lee", "Taylor Brooks", "Morgan Diaz", "Unassigned"]
TAREAS = ["Regression pipeline", "Runner refactor", "Coverage report", "Fix flaky tests",
          "API v2 support", "Migrate to Playwright", "Payment mocks", "Parallelize suite",
          "Results dashboard", "Data seeding", "Retry policy", "Structured logs"]
RAZONES = ["Waiting for QA environment", "Dependency on another team", "No database access",
           "Bug in external library", "Pending business decision"]
EQUIPOS = ["DevOps", "Backend Core", "Security", "Product"]
COMENTARIOS = ["Still waiting for an answer from the owning team.", "Escalated to the tech lead.",
               "Environment down since yesterday, ticket open with infrastructure.",
               "Workaround available, still needs validation."]

STATUS_POR_CAT = {"To Do": "To Do", "In Progress": "In Progress", "Verifying": "Verifying",
                  "Ready for Acceptance": "Ready for Acceptance", "Done": "Done", "Blocked": "Blocked"}


def _row(key, cat, comp, sprints, rnd, ts):
    bloq, verif = cat == "Blocked", cat == "Verifying"
    desde = (ts - timedelta(days=rnd.randint(1, 9))).strftime("%Y-%m-%d %H:%M:%S") if bloq else ""
    v_desde = (ts - timedelta(days=rnd.randint(0, 6), hours=rnd.randint(1, 8))).strftime("%Y-%m-%d %H:%M:%S")         if verif else ""
    con_comentario = (bloq or verif) and rnd.random() < .8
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
        "verificando_desde": v_desde,
        "dias_verificando": (ts - datetime.strptime(v_desde, "%Y-%m-%d %H:%M:%S")).days if verif else None,
        "razon_bloqueo": rnd.choice(RAZONES) if bloq and rnd.random() < .6 else "",
        "equipo_responsable": rnd.choice(EQUIPOS) if bloq and rnd.random() < .6 else "",
        "eta": "", "proxima_accion": "", "created": "", "updated": ts.strftime("%Y-%m-%d %H:%M:%S"),
        "resolutiondate": "", "parent": "",
    }


ORDEN = ["To Do", "In Progress", "Verifying", "Ready for Acceptance", "Done"]
_TXT = "%Y-%m-%d %H:%M:%S"


def _historia(cat_ini: str, cat_fin: str, t_ini: datetime, t_fin: datetime, rnd: random.Random) -> dict:
    """Plausible status history between the start and the close (page 2 and the day-by-day view of
    Blockers / Verifying): forward through ORDEN, sometimes with a Blocked stretch in between."""
    pos = lambda c: ORDEN.index(c) if c in ORDEN else 1
    a = pos(cat_ini)
    b = max(a, pos(cat_fin) if cat_fin != "Blocked" else a)
    camino = ORDEN[a:b + 1]
    if cat_ini == "Blocked":
        camino = ["Blocked"] + (camino if camino[0] != "To Do" else camino[1:] or ["In Progress"])
    if cat_fin == "Blocked":
        camino = camino + ["Blocked"]
    elif len(camino) > 1 and rnd.random() < .25:  # blocked for a while, then it went on
        i = rnd.randint(1, len(camino) - 1)
        camino = camino[:i] + ["Blocked"] + camino[i:]
    segundos = int((t_fin - t_ini).total_seconds())
    tiempos = sorted(t_ini + timedelta(seconds=rnd.randint(3600, segundos - 3600)) for _ in camino[1:])
    cambios = list(zip(tiempos, camino[1:]))
    # the start category was reached some time before the sprint (except To Do: since always)
    t_pre = t_ini - timedelta(days=rnd.randint(0, 3), hours=rnd.randint(1, 8))
    pre = [] if camino[0] == "To Do" else [f"{t_pre:{_TXT}}|{camino[0]}"]
    out = {"historial_estados": "; ".join(["|To Do"] + pre + [f"{t:{_TXT}}|{c}" for t, c in cambios]),
           "entro_rfa": "", "rfa_a_done": "", "desde": t_pre}
    bloq = ["|No"] + ([f"{t_pre:{_TXT}}|Yes"] if camino[0] == "Blocked" else [])
    previo = camino[0]
    for t, c in cambios:
        if (c == "Blocked") != (previo == "Blocked"):
            bloq.append(f"{t:{_TXT}}|{'Yes' if c == 'Blocked' else 'No'}")
        if c == "Ready for Acceptance":
            out["entro_rfa"] = f"{t:{_TXT}}"
        if c == "Done" and previo == "Ready for Acceptance":
            out["rfa_a_done"] = f"{t:{_TXT}}"
        previo = c
    out["historial_bloqueo"] = "; ".join(bloq)
    if cambios:
        out["desde"] = cambios[-1][0]  # since when it is in its close category
    return out


def _con_historia(fila: dict, cat_ini: str, t_ini: datetime, t_fin: datetime, rnd: random.Random) -> dict:
    """Close row with its history; blocked / verifying since = when its last stretch started."""
    h = _historia(cat_ini, fila["categoria"], t_ini, t_fin, rnd)
    desde = h.pop("desde")
    fila.update(h)
    if fila["bloqueado"]:
        fila["bloqueado_desde"], fila["dias_bloqueado"] = f"{desde:{_TXT}}", (t_fin - desde).days
    if fila["categoria"] == "Verifying":
        fila["verificando_desde"], fila["dias_verificando"] = f"{desde:{_TXT}}", (t_fin - desde).days
    # comments of the tickets blocked or in verifying at some point (day-by-day view of pages 4 and 5)
    if "Blocked" in h["historial_estados"] or "Verifying" in h["historial_estados"]:
        segundos = int((t_fin - t_ini).total_seconds())
        momentos = [t_ini - timedelta(days=rnd.randint(1, 4))] if rnd.random() < .5 else []
        momentos += [t_ini + timedelta(seconds=rnd.randint(1800, segundos - 1800)) for _ in range(rnd.randint(0, 4))]
        comentarios = [{"t": f"{t:{_TXT}}", "a": rnd.choice(NOMBRES[:-1]), "x": rnd.choice(COMENTARIOS)}
                       for t in sorted(momentos)]
        fila["comentarios_sprint"] = json.dumps(comentarios, ensure_ascii=False) if comentarios else ""
        ultimo = comentarios[-1] if comentarios else None
        fila["ultimo_comentario"] = f"{ultimo['a']}: {ultimo['x']}" if ultimo else ""
        fila["fecha_ultimo_comentario"] = ultimo["t"] if ultimo else ""
    return fila


def generate(cfg: dict, n_sprints: int = 4, seed: int = 7) -> list[str]:
    rnd = random.Random(seed)
    hrnd = random.Random(seed + 1)  # history only: the rest of the sample data stays the same
    comps = list(cfg.get("componentes", {}).get("valores", ["Automation", "Framework"])) or ["Automation"]
    hoy = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
    # last Tuesday
    hoy -= timedelta(days=(hoy.weekday() - 1) % 7)
    paths, contador, arrastre = [], 100, []
    for i in range(n_sprints):
        nombre = f"DEMO Sprint {i + 1}"
        t_ini = hoy - timedelta(weeks=n_sprints - i)
        t_fin = t_ini + timedelta(days=7, hours=8, minutes=30)
        inicio, cierre = [], []
        # tickets carried from the previous sprint + new ones
        items = [(k, c, s + [nombre]) for k, c, s in arrastre]
        for _ in range(rnd.randint(14, 20)):
            contador += 1
            items.append((f"QA-{contador}", rnd.choice(comps), [nombre]))
        nuevo_arrastre = []
        for key, comp, sp in items:
            inicio.append(_row(key, rnd.choice(["To Do"] * 6 + ["In Progress", "Blocked"]), comp, sp, rnd, t_ini))
            cat_ini = inicio[-1]["categoria"]
            r = rnd.random()
            fin_cat = ("Done" if r < .62 else "Ready for Acceptance" if r < .72 else "Verifying" if r < .80
                       else "In Progress" if r < .88 else "Blocked" if r < .95 else "To Do")
            if rnd.random() < .04:  # removed from the sprint
                continue
            cierre.append(_con_historia(_row(key, fin_cat, comp, sp, rnd, t_fin), cat_ini, t_ini, t_fin, hrnd))
            if fin_cat != "Done":
                nuevo_arrastre.append((key, comp, sp))
        for _ in range(rnd.randint(1, 4)):  # added scope
            contador += 1
            fila = _row(f"QA-{contador}", rnd.choice(["Done", "In Progress", "To Do"]),
                        rnd.choice(comps), [nombre], rnd, t_fin)
            entra = t_ini + timedelta(hours=hrnd.randint(26, 90))
            fila["entro_sprint"] = f"{entra:{_TXT}}"
            cierre.append(_con_historia(fila, "To Do", entra, t_fin, hrnd))
        arrastre = nuevo_arrastre
        for tipo, rows, ts in (("inicio", inicio, t_ini), ("cierre", cierre, t_fin)):
            df = pd.DataFrame(rows).reindex(columns=[c for c in COLUMNAS
                                                     if c not in ("sprint", "snapshot_tipo", "snapshot_ts")])
            paths.append(str(save_snapshot(df, cfg, nombre, tipo, ts)))
    return paths
