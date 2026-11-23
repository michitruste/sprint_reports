"""Minimal Jira REST client (Cloud and Server/Data Center).

- Cloud: uses POST /rest/api/2/search/jql with nextPageToken pagination
  (the old /search endpoint was retired from Jira Cloud in 2025).
- Server / Data Center: uses /rest/api/2/search with startAt.
"""
from __future__ import annotations

import time

import requests

try:  # Use the Windows/macOS certificate store (corporate proxies, internal CAs)
    import truststore
    truststore.inject_into_ssl()
except ImportError:  # without truststore, the certifi bundle is used
    pass

SSL_AYUDA = (
    "SSL certificate error while connecting to Jira. This usually happens on corporate networks "
    "(SSL-inspecting proxy) or with Jira Server using its own certificate. Solutions:\n"
    "  1) Install truststore to use the Windows certificates: "
    ".venv\\Scripts\\python -m pip install truststore\n"
    "  2) Or in config.yaml set  verificar_ssl: C:/path/to/company_ca.pem\n"
    "  3) Last resort (insecure): verificar_ssl: false"
)

BASE_FIELDS = [
    "summary", "status", "issuetype", "assignee", "reporter", "priority",
    "components", "labels", "created", "updated", "resolutiondate", "parent",
]


class JiraError(RuntimeError):
    pass


class JiraClient:
    def __init__(self, url: str, email: str, token: str, tipo: str = "cloud",
                 verify_ssl: bool | str = True, timeout: int = 60):
        if not url or not token:
            raise JiraError("Missing credentials: JIRA_URL and JIRA_TOKEN are required (.env or Settings).")
        self.url = url.rstrip("/")
        self.tipo = (tipo or "cloud").lower()
        self.timeout = timeout
        self.s = requests.Session()
        self.s.verify = verify_ssl
        self.s.headers.update({"Accept": "application/json", "Content-Type": "application/json"})
        if email:
            self.s.auth = (email, token)
        else:  # Server/DC with a Personal Access Token
            self.s.headers["Authorization"] = f"Bearer {token}"

    # ------------------------------------------------------------ low level
    def _req(self, method: str, path: str, **kw):
        url = f"{self.url}{path}"
        for intento in range(5):
            try:
                r = self.s.request(method, url, timeout=self.timeout, **kw)
            except requests.exceptions.SSLError as e:
                raise JiraError(f"{SSL_AYUDA}\n\nDetails: {e}") from e
            if r.status_code == 429:  # rate limit
                time.sleep(int(r.headers.get("Retry-After", 2 + intento * 2)))
                continue
            if r.status_code >= 400:
                detalle = r.text[:400]
                if r.status_code == 401:
                    detalle = "Unauthorized: check email/token (Cloud) or PAT (Server)."
                elif r.status_code == 403:
                    detalle = "Forbidden: your user has no permission for this resource/filter."
                elif r.status_code == 410 and "search" in path:
                    detalle = "Endpoint retired. If you use Jira Cloud, set tipo: cloud in the settings."
                raise JiraError(f"HTTP {r.status_code} on {path}: {detalle}")
            return r.json() if r.text else {}
        raise JiraError("Too many requests (429). Try again in a few minutes.")

    # ------------------------------------------------------------- utilities
    def myself(self) -> dict:
        return self._req("GET", "/rest/api/2/myself")

    def fields(self) -> list[dict]:
        return self._req("GET", "/rest/api/2/field")

    def filter_info(self, filter_id: str) -> dict:
        return self._req("GET", f"/rest/api/2/filter/{filter_id}")

    # ---------------------------------------------------------------- search
    def search(self, jql: str, fields: list[str], page_size: int = 100,
               progress=None) -> list[dict]:
        fields = list(dict.fromkeys([f for f in fields if f]))
        if self.tipo == "cloud":
            return self._search_cloud(jql, fields, page_size, progress)
        return self._search_server(jql, fields, page_size, progress)

    def _search_cloud(self, jql, fields, page_size, progress):
        issues, token, vistos = [], None, set()
        while True:
            body = {"jql": jql, "maxResults": page_size, "fields": fields}
            if token:
                body["nextPageToken"] = token
            data = self._req("POST", "/rest/api/2/search/jql", json=body)
            nuevos = [i for i in data.get("issues", []) if i["key"] not in vistos]
            for i in nuevos:
                vistos.add(i["key"])
            issues.extend(nuevos)
            if progress:
                progress(len(issues))
            token = data.get("nextPageToken")
            # guard against repeating pagination
            if not token or data.get("isLast") or not nuevos:
                break
        return issues

    def _search_server(self, jql, fields, page_size, progress):
        issues, start = [], 0
        while True:
            params = {"jql": jql, "startAt": start, "maxResults": page_size,
                      "fields": ",".join(fields)}
            data = self._req("GET", "/rest/api/2/search", params=params)
            batch = data.get("issues", [])
            issues.extend(batch)
            if progress:
                progress(len(issues))
            start += len(batch)
            if not batch or start >= data.get("total", 0):
                break
        return issues

    # ------------------------------------------------------------- changelog
    def changelog(self, key: str) -> list[dict]:
        """List of histories [{created, items:[{field, fromString, toString}]}]."""
        if self.tipo == "cloud":
            out, start = [], 0
            while True:
                data = self._req("GET", f"/rest/api/2/issue/{key}/changelog",
                                 params={"startAt": start, "maxResults": 100})
                vals = data.get("values", [])
                out.extend(vals)
                start += len(vals)
                if data.get("isLast", True) or not vals:
                    break
            return out
        data = self._req("GET", f"/rest/api/2/issue/{key}",
                         params={"expand": "changelog", "fields": "status"})
        return (data.get("changelog") or {}).get("histories", [])

    # ------------------------------------------------------------ sprints
    def sprint(self, sprint_id) -> dict:
        """One sprint {id, name, state, startDate, endDate, completeDate, originBoardId}."""
        return self._req("GET", f"/rest/agile/1.0/sprint/{sprint_id}")

    def board_sprints(self, board_id) -> list[dict]:
        """Every sprint of a board (closed, active and future)."""
        out, start = [], 0
        while True:
            data = self._req("GET", f"/rest/agile/1.0/board/{board_id}/sprint",
                             params={"startAt": start, "maxResults": 50})
            vals = data.get("values", [])
            out.extend(vals)
            start += len(vals)
            if data.get("isLast", True) or not vals:
                break
        return out

    def sprint_removed_keys(self, board_id, sprint_id) -> list[str]:
        """Tickets removed from a sprint while it was active, from Jira's own sprint report.

        It is an internal Jira endpoint (the one behind Reports → Sprint report): if it fails,
        callers must carry on without it.
        """
        data = self._req("GET", "/rest/greenhopper/1.0/rapid/charts/sprintreport",
                         params={"rapidViewId": board_id, "sprintId": sprint_id})
        return [i.get("key") for i in (data.get("contents") or {}).get("puntedIssues", []) if i.get("key")]

    def statuses(self) -> list[dict]:
        return self._req("GET", "/rest/api/2/status")

    def project_statuses(self, project_key: str) -> list[dict]:
        """Every status of the project's workflows, per issue type: [{name, statuses: [{name, statusCategory}]}]."""
        return self._req("GET", f"/rest/api/2/project/{project_key}/statuses")

    # ------------------------------------------------------------ comments
    def comments(self, key: str) -> list[dict]:
        data = self._req("GET", f"/rest/api/2/issue/{key}/comment",
                         params={"orderBy": "-created", "maxResults": 100})
        return data.get("comments", [])

    def last_comment(self, key: str) -> dict | None:
        """Latest comment of the ticket {created, author, body}, or None if it has none."""
        comentarios = self.comments(key)
        if not comentarios:
            return None
        # picked by date in case the instance ignores orderBy
        c = max(comentarios, key=lambda x: x.get("created", ""))
        return {"created": c.get("created", ""),
                "author": (c.get("author") or {}).get("displayName", ""),
                "body": c.get("body", "")}
