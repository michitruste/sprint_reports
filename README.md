# Sprint Report — Jira → sprint start and close metrics

An app that takes a "snapshot" of a Jira filter at the **start** and at the **close** of the sprint,
compares them and builds a 6-page report:

1. **Sprint Summary** — committed, carried-in carry over, delivered, Say/Do, Engineering delivery, carry over, added scope, blocked
2. **Breakdown by status** — To Do, In Progress, Verifying, Ready for Acceptance, Done, Blocked (start vs close + flow)
3. **Breakdown by component** — Automation, Framework (or whichever you configure)
4. **Blockers dashboard** — ticket, assignee, reporter, component, blocked since, days blocked, last comment and its date, reason, owning team, ETA, next action
5. **Verifying** — tickets in verification (QA) at close: assignee, reporter, component, committed or added,
   whether it is also blocked, verifying since, days in verifying, last comment and its date
6. **Carry over analysis** — by reason, component and how many sprints it has been carried; plus the
   *carried-in* carry over (committed tickets that already came from previous sprints), visible from the start snapshot

Also: sprint history (with a sprint selector to compare carry over), per-ticket detail, **HTML / Excel / CSV**
exports and CSVs ready for **Power BI**.

**Several teams:** each team has its own Jira filter, components and snapshots, and is picked in the sidebar
(see section 5).

---

## 1. Installation (one time)

Requirements: Python 3.10 or newer.

**Windows:** double click `scripts\install_and_run.bat`
**Linux/Mac:** `bash scripts/install_and_run.sh`

That creates a virtual environment, installs the dependencies and opens the app at `http://localhost:8501`.

Manual:
```bash
python -m venv .venv
.venv\Scripts\activate          # Windows   (Linux/Mac: source .venv/bin/activate)
pip install -r requirements.txt
streamlit run app.py --server.address 0.0.0.0 --server.port 8501
```

## 2. Settings (from the app, no code changes)

In **⚙️ Settings**:

| Tab | What to do |
|---|---|
| Connection | Type (Cloud/Server), URL, email and API token → **Test connection** |
| Fields | Find the *Sprint* and *Flagged* field IDs with the search box |
| Statuses | **Load statuses found in the filter** and map each one to its category (only the loaded statuses are saved; their Jira category is shown for reference) |
| Components | Where Automation/Framework comes from (Components, Labels or a custom field) |
| Metrics & formulas | What counts as Delivered / Engineering, targets and editable formulas |
| Teams | Add teams, choose the default one, remove one (see section 5) |
| General | Report title, team name, schedule and the sprint name pattern |

The **filter** is chosen on the ⬇️ Extraction page (see section 3).

Settings apply to the team selected in the sidebar: the filter, components, board IDs and team name are
saved for that team; everything else is shared by all teams.

Credentials are stored in `.env` (never in `config.yaml`). Everything else lives in `config.yaml`,
which you can also edit by hand. The keys in `config.yaml` are kept in Spanish for compatibility with
existing installations.

> **Tip:** before connecting Jira, go to ⬇️ Extraction → *Generate 4 demo sprints* to see the report with fake data.

### Jira Cloud vs Server
- **Cloud** (`*.atlassian.net`): email + API token. Uses the `/rest/api/2/search/jql` endpoint (the old `/search` no longer exists in Cloud).
- **Server / Data Center**: leave the email empty and use a *Personal Access Token*; uses `/rest/api/2/search`.

## 3. Extraction

From the app (⬇️ Extraction) or from the command line:
```bash
python extract.py start     # Tuesday 9:00
python extract.py close     # next Tuesday 17:30
python extract.py mid       # any time mid-sprint
python extract.py report    # only regenerates Power BI + HTML
python extract.py rebuild --sprint PI39.4   # rebuilds start/close from the Jira history (see below)
python extract.py close --team payments     # only one team (several: --team qa,payments)
```
Without `--team`, every team that has a filter or JQL is processed; an error in one team does not stop the others.
The old Spanish names (`inicio`, `cierre`, `intermedio`, `reporte`) still work, so existing scheduled tasks keep running.

**Filter:** on the ⬇️ Extraction page, at the top. It shows the **extraction JQL** (the JQL saved in your Jira
filter, read from Jira, or the JQL you typed) and, under *Change filter / preview results*, lets you paste the
filter number or link, type a JQL (it takes priority over the filter) and preview the tickets it returns.

The sprint name is detected from the Sprint field (active sprint). To set it yourself: `--sprint "PI34.1"`.
In the app, **Jira sprints to include** lists the open sprints (active / future) of the filter's tickets one by one,
as they are named in Jira, with their ticket count: untick old sprints a team never closed, and only the filter's
tickets in the chosen sprints go into the snapshot. **Snapshot name** suggests the chosen active sprint with the most
tickets (or pick an existing name / type one). Each snapshot saves the Jira sprints it covers (`sprints_incluidos`):
the report and the HTML show them under the dates, and they all count as *this* sprint for carry-in.
For scheduled runs, *Scheduled runs take* (saved per team, `jira.sprints_auto`) chooses between the whole filter
(`todos`, default) and only the newest active sprint (`reciente`; active sprints with the same normalized name are
taken together). If your JQL uses `{sprint}`, the list cannot be queried and you type the name.
Names are **normalized** with a pattern: `QA - PI34.1 Automation` → `PI34.1`, `PI39 | Sprint 4` → `PI39.4`
(also `PI 34-1`, `PI-34.1`, `PI39 Sprint 4`). With two capture groups (PI number, sprint number) the result is `PI<n>.<s>`.
Change it in Settings → General (`sprints.patron` in config.yaml).

**Important:** if your filter uses `sprint in openSprints()`, run the **close snapshot before closing the sprint in Jira**.
Robust alternative: JQL `project = QA AND sprint = "{sprint}"` and pass `--sprint` (with the full Jira name).

If only a start snapshot exists, the report shows the commitment and marks Delivered, carry over and Say/Do as
"calculated at close" instead of showing everything as carry over.

**Carry-in and the Sprint history:** when a ticket is moved by hand from an active sprint to another one, Jira
removes the first sprint from its Sprint field. That is why every extraction also reads each ticket's Sprint
history (changelog) and adds the sprints the ticket was in while they were active, so it still counts as
carry-in. It costs one extra Jira call per ticket; turn it off with `reconstruccion.carry_in_con_historial: false`
(then only the Sprint field is used). If the boards' sprints cannot be read, the extraction carries on with the field.
The same history gives `entered_sprint` (when each ticket entered the current sprint). In the report's **Detail**
tab, added tickets also show how many hours after the start they entered, with a summary (within 1 h / 24 h /
later) to tell tickets loaded right after the start from real added scope. **Close** snapshots also keep the tickets
of the start snapshot that were taken out of the sprint, with the date they left (`left_sprint`), and the Detail tab
shows how many left in the last 24 h before closing.

**Transitions chart** (page 2 · By status): on which day of the sprint the tickets moved **into Ready for
Acceptance** (from any status) and **from Ready for Acceptance to Done**, as cumulative lines (x = sprint day, from the
day the sprint started in Jira to the close / mid-sprint snapshot, **working days only**: Saturdays and Sundays are
left out and a move on a weekend counts on the next working day; y = tickets). Each ticket counts
once per transition, its last time (a ticket that went back and forth counts on the last day it got there). Above
it: how many got there, the share in the last 2 working days and the average working days in Ready for Acceptance,
plus one sentence with the reading of the chart; the shaded band marks the last 2 days. The area between the two
lines is shaded and the gap at the end is marked (**Δ**: tickets sent to acceptance and not accepted yet; hover shows
it every day). The **dashed lines are the ideal**: the same tickets sent evenly every day and accepted one day later,
so both lines stay close and meet at the end. Below it, a bar chart shows
the same moves **per day** (not cumulative), with the **average per working day** of each one as a dashed line
(total ÷ working days). If both lines stay
flat and jump on the last days the team sends work late; if Ready for Acceptance rises steadily but Done jumps at
the end, acceptance happens late. A second line chart shows how many tickets **were** in Ready for Acceptance and in Done at the
end of each working day (a ticket counts every day it stays there), from each ticket's status timeline
(`historial_estados`); its green line is both together (all the work in the review stage). Its dashed lines: the
average of tickets in Ready for Acceptance during the sprint (constant), and the ideal for Done, growing evenly up to
everything that was in the review stage at the close.
The dates come from the Jira history (snapshots taken from now on with
`carry_in_con_historial: true`, or rebuilt sprints) and are also in the Excel (sheet *2b Transitions by day*), the
HTML report and `ticket_detail.csv`. The HTML report shows the same three charts (shaded gap and Δ, ideal and average
lines, weekends left out, last 2 days) with the same KPIs and reading sentences as the app.

**24 h rule** (Settings → Metrics & formulas; `metricas.horas_added_committed` / `horas_removed_carry_over`):
- tickets that entered the sprint up to N hours after it **started in Jira** count as **committed**, not added
  (end of the planning);
- in a **close** snapshot, tickets taken out of the sprint up to N hours before the close count as **carry over**
  with their current status, not removed (unfinished work moved by hand to the next sprint). Not applied to
  mid-sprint snapshots: there the sprint is not closing.

The report applies it when it is built, so changing the hours recalculates every sprint without extracting again;
the Detail tab (column `rule_24h`) shows which tickets it moved. It needs the Jira history: snapshots taken from now
on (with `carry_in_con_historial: true`) and rebuilt sprints; older snapshots are not affected.

### Rebuild a sprint from the Jira history

For sprints that have no snapshot taken on time (or to check them), the start and close can be rebuilt
from each ticket's changelog. From the app (⬇️ Extraction → *Rebuild from Jira history*) or:
```bash
python extract.py rebuild --sprint PI39.4
python extract.py rebuild --sprint PI39.3,PI39.4
```
How it works:
1. **Sprints and dates:** reads every sprint of the team's boards (detected from the Sprint field of the
   filter, or `reconstruccion.boards`) with its `startDate` and `completeDate`. The Jira sprints of the rebuilt
   sprint are matched by (`reconstruccion.agrupar_por`, also a choice on the page):
   - `nombre`: same normalized name (`QA - PI39 | Sprint 4`, `PI39.4 Automation` → PI39.4);
   - `fechas`: those plus sprints of other boards with another naming (e.g. `Automation Sprint 12`) whose start
     and end are within `tolerancia_dias` of theirs.
   **Tickets:** your filter's JQL with its Sprint condition (`sprint in openSprints()`, `sprint = "{sprint}"`,
   `sprint not in futureSprints()`…) replaced by `sprint in (<IDs of those sprints>)`, so the rest of the filter
   (project, component, issue type…) still applies. Example:
   `project = QA AND sprint in openSprints() ORDER BY Rank` → `project = QA AND sprint in (102, 103) ORDER BY Rank`.
   If the filter has no Sprint condition, `AND sprint in (…)` is added. The page shows this JQL for each chosen
   sprint before rebuilding.
2. **Periods per ticket:** replays the changes of the Sprint field by sprint ID, so a ticket moved by hand
   from one sprint to another keeps the first one (Jira removes it from the field, not from the history).
3. **Start / close:** a ticket enters the start if it was in the sprint when it was started and the close if it
   was still in it when it was completed. Tickets taken out of the sprint while it was active are also kept in the
   close with the date they left (status at completion). Committed, added, removed and carry over then come out as
   usual, and the **24 h rule** (see above) applies the same way as for normal snapshots.
4. **State at each date:** status, assignee, Flagged and labels are the last change before that date.
   Blocked since and the last comment are also taken up to that date.
5. **Entry / exit:** each ticket keeps when it entered the sprint and, if it was taken out before the sprint
   was completed, when it left (`entered_sprint`, `left_sprint`).

Notes:
- Tickets removed from the sprint no longer have it in their field: they are added from Jira's sprint report
  (internal endpoint), still limited by the rest of your filter (`... AND key in (…)`). If that endpoint is not
  available, they are missing.
- If the filter's JQL cannot be read from Jira, only `sprint in (<IDs>)` is used (with a warning);
  `reconstruccion.jql_alcance` adds an extra JQL restriction in any case (e.g. `component = Automation`).
- Summary, type and component are the current ones. About one Jira call per ticket.
- Rebuilt files end in `_changelog.csv` and show as *from Jira history*. Snapshots taken on time are
  preferred whenever they exist; rebuilding again replaces the previous rebuild. An active sprint only gets
  its start rebuilt.
- Carry-in also uses the history: a previous sprint counts only if the ticket was in it while it was active
  (being planned into it and moved out before it started does not count).

### Schedule it automatically
- **Windows:** `powershell -ExecutionPolicy Bypass -File scripts\schedule_windows.ps1`
  (creates 3 tasks, every 2 weeks: Wednesday 09:00 start, Tuesday 17:30 close, and mid-sprint on Monday and Friday
  16:00 of the middle week; all wake the PC, and only the close does not run late if it was missed. Edit the variables at the top of the script to change days/times/weeks or the
  sprint start date that sets which weeks they run on).
  It also removes the tasks created by older versions (`SprintReport_Inicio` / `SprintReport_Cierre`).
- **Linux/Mac:** see `scripts/crontab.txt`.
- Each scheduled run extracts **every team** with a filter, so new teams need no new tasks.
- Logs in `data/logs/`. The computer must be on at that time.

## 4. Viewing the report from other computers

With the app running with `--server.address 0.0.0.0`, from any computer on the network: `http://<computer-IP-or-name>:8501`.
- Set a **password** in Settings → Connection (otherwise anyone on the network could open it).
- You may need to allow port 8501 in the Windows firewall.
- To keep it always up, use a team server/VM, or ask IT to host it.

## 5. Power BI

Every extraction regenerates `data/powerbi/`:

| File | Content |
|---|---|
| `sprint_summary.csv` | 1 row per sprint with every metric and formula (trends); `start_source`/`end_source` = snapshot or changelog |
| `ticket_detail.csv` | Every ticket of the sprint: category at start/close, outcome, `entered_sprint`, `entered_hours_after_start` (added tickets), `left_sprint` (tickets taken out of the sprint), `rule_24h`, `entered_ready_for_acceptance` and `ready_for_acceptance_to_done` |
| `blockers.csv` | Blockers at the close of each sprint |
| `verifying.csv` | Tickets in verification (Verifying) at the close of each sprint |
| `carry_over.csv` | Carry over of each sprint with its reason |
| `carried_in.csv` | Committed tickets that came from previous sprints |
| `snapshots.csv` | All raw snapshots stacked (`snapshot_source` = snapshot or changelog) |

In Power BI: *Get data → Text/CSV* (or *Folder*) pointing to that path, then *Refresh*.
If the folder is on OneDrive/SharePoint, the Power BI Service can refresh by itself.

## 6. How it is calculated

| Variable | Default definition |
|---|---|
| `committed` | Tickets in the start snapshot |
| `delivered` | Committed tickets that are *Done* at close |
| `engineering_done` | Committed tickets in *Done + Ready for Acceptance + Verifying* |
| `added` / `removed` | Present only at close / only at start |
| `added_delivered` | Added tickets that ended Done |
| `carry_over` | Everything at close that is not Done (`carry_over_committed` = committed part only) |
| `blocked` / `blocked_start` | Blocked at close / at start (Blocked status, flag or label) |
| `total_end` | Everything present at close |
| `carry_in` | Start tickets that already came from previous sprints |

All variables are **numbers of tickets** (story points are not used). Default formulas:

- **Say/Do** = `delivered / committed`
- **Engineering delivery** = `engineering_done / committed`
- **Scope change** = `(added - removed) / committed`
- **Carry over %** = `carry_over_committed / committed`

Add or edit them in Settings → Metrics & formulas.

### Blockers
- **Blocked since** comes from the Jira history (changelog): the last move to Blocked status, flag or label.
- **Last comment / date**: the most recent comment of the ticket in Jira (author: text), read during
  extraction. It is only fetched for blocked and Verifying tickets.
- **Reason / Owning team / ETA / Next action**: if they have a field in Jira, set it in *Fields*; otherwise fill
  them in directly in the page 4 table and they are saved to `data/notas_blockers.csv`.

### Verifying
- Tickets whose status is in the **Verifying** category (Settings → Statuses) at close.
- **Verifying since** comes from the changelog: the last time the status moved into that category from another one.
  Snapshots taken before this page existed show it empty.

### Links to Jira
- With `JIRA_URL` set (Settings → Jira connection), every ticket key in the app tables and in the HTML report links to
  its Jira page (`JIRA_URL/browse/KEY`, opens in a new tab). Without it (e.g. demo), keys stay as plain text.
  The HTML report carries that address inside its links. Chart labels stay as text.

### Day by day (Blockers and Verifying)
- Under each table, **Day by day** shows which tickets were blocked / in verifying at the end of every working day
  of the sprint (the last day: at the snapshot), and for how many days. In the app a **day slider** changes the
  cards and the table; the HTML report shows the whole sprint as a **ticket × day grid** (it prints well).
- It comes from each ticket's timeline in the close (or mid-sprint) snapshot: `historial_estados` for Verifying and
  `historial_bloqueo` (status Blocked, Flagged or a blocking label) for Blockers. They are saved by snapshots taken
  with `carry_in_con_historial: true` and by rebuilt sprints; older snapshots show a note instead.
- Only tickets in the sprint at close, from the moment they entered it.
- **Last comment of each day**: the day table in the app adds the latest comment of each ticket up to that day and
  whether one was written that day; the HTML grid marks those days with a dot (hover a cell for the comment) and lists
  the comments written during the sprint. They come from the column `comentarios_sprint` (comments of the sprint, plus
  the last one before it, of the tickets blocked or in verifying at some point), saved by snapshots taken from now on
  and by rebuilt sprints. Edited comments show their current text; deleted ones are gone.

## Structure
```
app.py               web app (Streamlit)
extract.py           command-line / scheduled extraction
config.yaml          settings (editable from the app)
.env                 credentials (create it from .env.example)
.streamlit/          Streamlit settings: no Deploy button and no usage statistics
core/                jira_client, snapshots, reconstruct, metrics, export, demo
scripts/             install and run, scheduling on Windows/cron
data/                snapshots, powerbi, reports, logs (created automatically)
```

## 5. Teams

Each team is an entry in `equipos` in `config.yaml`, with what it changes over the shared settings:

```yaml
equipos:
  qa-automation:
    nombre: QA Automation
    jira: {filtro_id: '12345'}
    componentes: {valores: [Automation, Framework]}
  payments:
    nombre: Payments
    jira: {jql: 'project = PAY AND sprint in openSprints()'}
equipo_default: qa-automation
```

- **Add a team:** ⚙️ Settings → Teams → name and Jira filter (or set the filter later on ⬇️ Extraction with the
  team selected). A new team starts with the shared settings and **without components**: its report has no
  component page. Give it components in Settings → Components if it needs them.
- **Per team:** filter/JQL, components, `reconstruccion.boards` / `jql_alcance`, name. Any other setting
  (statuses, metrics, formulas…) is shared; to give one team its own value, add it under `equipos.<id>` in
  Settings → Advanced YAML (e.g. its own `mapeo_estados`).
- **Data:** `data/teams/<id>/` (snapshots, blocker notes, Power BI CSVs, HTML reports).
- **Power BI:** `data/teams/<id>/powerbi/` has one team; `data/powerbi/` has every team stacked, with
  `team_id` and `team` columns — filter or slice by `team` there, or totals will add up all teams.
- **Link to a team's report:** `http://<computer>:8501/?team=<id>`.
- **Upgrading from a single-team version:** the first time it runs, the old `config.yaml` becomes one team
  (named after `app.equipo`) and `data/snapshots`, `data/reports` and `data/notas_blockers.csv` move into
  `data/teams/<id>/`. Existing scheduled tasks keep working.
