# Sprint Report — Jira → métricas de inicio y cierre de sprint

App que saca una "foto" (snapshot) de un filtro de Jira al **inicio** y al **cierre** del sprint,
las compara y genera el reporte de 5 páginas:

1. **Sprint Summary** — committed, delivered, Say/Do, Engineering delivery, carry over, added scope, blocked
2. **Breakdown por estado** — To Do, In Progress, Verifying, Ready for Acceptance, Done, Blocked (inicio vs cierre + flujo)
3. **Breakdown por componente** — Automation, Framework (o los que configures)
4. **Dashboard de blockers** — ticket, assignee, reporter, componente, fecha de bloqueo, días bloqueado, último comentario y su fecha, razón, equipo, ETA, próxima acción
5. **Carry over analysis** — por motivo, componente y cuántos sprints lleva arrastrado; además, el carry over
   *traído* (tickets del compromiso que ya venían de sprints anteriores), visible desde el snapshot de inicio

Además: histórico de sprints, detalle por ticket, exportes **HTML / Excel / CSV** y CSV listos para **Power BI**.

---

## 1. Instalación (una sola vez)

Requisitos: Python 3.10 o superior.

**Windows:** doble clic en `scripts\instalar_y_correr.bat`
**Linux/Mac:** `bash scripts/instalar_y_correr.sh`

Eso crea un entorno virtual, instala dependencias y abre la app en `http://localhost:8501`.

Manual:
```bash
python -m venv .venv
.venv\Scripts\activate          # Windows   (Linux/Mac: source .venv/bin/activate)
pip install -r requirements.txt
streamlit run app.py --server.address 0.0.0.0 --server.port 8501
```

## 2. Configuración (desde la app, sin tocar código)

En **⚙️ Configuración**:

| Pestaña | Qué hacer |
|---|---|
| Conexión | Tipo (Cloud/Server), URL, correo y API token → **Probar conexión** |
| Filtro / JQL | Pega el link del filtro o sólo el número (`...?filter=12345`) → **Previsualizar** |
| Campos | Busca los IDs de *Sprint* y *Flagged* con el buscador |
| Estados | **Traer estados del filtro** y asigna cada uno a su categoría |
| Componentes | De dónde sale Automation/Framework (Components, Labels o campo) |
| Métricas y fórmulas | Qué cuenta como Delivered / Engineering, metas y fórmulas editables |

Las credenciales se guardan en `.env` (nunca en `config.yaml`). Todo lo demás en `config.yaml`,
que también puedes editar a mano.

> **Tip:** antes de conectar Jira, en ⬇️ Extracción → *Generar 4 sprints demo* para ver el reporte con datos falsos.

### Jira Cloud vs Server
- **Cloud** (`*.atlassian.net`): correo + API token. Usa el endpoint `/rest/api/2/search/jql` (el `/search` viejo ya no existe en Cloud).
- **Server / Data Center**: deja el correo vacío y pon un *Personal Access Token*; usa `/rest/api/2/search`.

## 3. Extracción

Desde la app (⬇️ Extracción) o por consola:
```bash
python extract.py inicio        # martes 9:00
python extract.py cierre        # martes siguiente 17:30
python extract.py intermedio    # cuando quieras a mitad de sprint
python extract.py reporte       # sólo regenera Power BI + HTML
```
El nombre del sprint se detecta del campo Sprint (sprint activo). Si prefieres fijarlo: `--sprint "QA Sprint 42"`.
En la app se elige de una **lista de sprints sacada de Jira** (campo Sprint de los tickets del filtro; el activo viene
preseleccionado). Si tu JQL usa `{sprint}` la lista no se puede consultar y se escribe el nombre.
Los nombres se **normalizan** con un patrón (por defecto `PI\s*\d+\.\d+`): `QA - PI34.1 Automation` → `PI34.1`.
Se cambia en Configuración → General (`sprints.patron` en config.yaml).

**Importante:** si tu filtro usa `sprint in openSprints()`, corre el **cierre antes de cerrar el sprint en Jira**.
Alternativa robusta: JQL `project = QA AND sprint = "{sprint}"` y pasar `--sprint`.

### Programarlo automático
- **Windows:** `powershell -ExecutionPolicy Bypass -File scripts\programar_windows.ps1`
  (crea 2 tareas: martes 09:00 inicio y martes 17:30 cierre; edita las variables arriba del script para cambiar día/hora/semanas).
- **Linux/Mac:** ver `scripts/crontab.txt`.
- Logs en `data/logs/`. La compu debe estar encendida a esa hora.

## 4. Ver el reporte desde otras compus

Con la app corriendo con `--server.address 0.0.0.0`, desde cualquier compu de la red: `http://<IP-o-nombre-de-la-compu>:8501`.
- Pon una **contraseña** en Configuración → Conexión (cualquiera en la red podría entrar si no).
- Puede que tengas que permitir el puerto 8501 en el firewall de Windows.
- Para que siempre esté arriba conviene un servidor/VM del equipo, o pedir a TI que lo hospede.

## 5. Power BI

Cada extracción regenera `data/powerbi/`:

| Archivo | Contenido |
|---|---|
| `resumen_sprints.csv` | 1 fila por sprint con todas las métricas y fórmulas (tendencias) |
| `detalle_tickets.csv` | Cada ticket del sprint: categoría inicio/cierre y resultado |
| `blockers.csv` | Blockers al cierre de cada sprint |
| `carry_over.csv` | Carry over de cada sprint con motivo |
| `snapshots.csv` | Todos los snapshots crudos apilados |

En Power BI: *Obtener datos → Texto/CSV* (o *Carpeta*) apuntando a esa ruta y luego *Actualizar*.
Si la carpeta está en OneDrive/SharePoint, Power BI Service puede refrescar solo.

## 6. Cómo se calcula

| Variable | Definición por defecto |
|---|---|
| `committed` | Tickets en el snapshot de inicio |
| `delivered` | Comprometidos que al cierre están en *Done* |
| `engineering_done` | Comprometidos en *Done + Ready for Acceptance + Verifying* |
| `added` / `removed` | Aparecen sólo al cierre / sólo al inicio |
| `added_delivered` | Agregados que terminaron en Done |
| `carry_over` | Todo lo del cierre que no está Done (`carry_over_committed` = sólo lo comprometido) |
| `blocked` / `blocked_start` | Bloqueados al cierre / al inicio (estado Blocked, flag o label) |
| `total_end` | Todo lo que está al cierre |
| `carry_in` | Tickets del inicio que ya venían de sprints anteriores |

Todas las variables son **número de tickets** (no se usan story points). Fórmulas por defecto:

- **Say/Do** = `delivered / committed`
- **Engineering delivery** = `engineering_done / committed`
- **Cambio de alcance** = `(added - removed) / committed`
- **Carry over %** = `carry_over_committed / committed`

Se agregan/editan en Configuración → Métricas y fórmulas.

### Blockers
- **Fecha de bloqueo** sale del historial (changelog) de Jira: último paso a estado Blocked, flag o label.
- **Último comentario / fecha**: el comentario más reciente del ticket en Jira (autor: texto), leído al
  extraer. Sólo se consulta para los tickets bloqueados.
- **Razón / Equipo / ETA / Próxima acción**: si tienen campo en Jira, configúralo en *Campos*; si no, se llenan
  directamente en la tabla de la página 4 y se guardan en `data/notas_blockers.csv`.

## Estructura
```
app.py               app web (Streamlit)
extract.py           extracción por consola / programada
config.yaml          configuración (editable desde la app)
.env                 credenciales (crear desde .env.example)
.streamlit/          config de Streamlit: sin botón Deploy y sin envío de estadísticas
core/                jira_client, snapshots, metrics, export, demo
scripts/             instalar, programar en Windows/cron
data/                snapshots, powerbi, reportes, logs (se crea solo)
```
