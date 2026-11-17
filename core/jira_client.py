"""Cliente mínimo de Jira REST (Cloud y Server/Data Center).

- Cloud: usa POST /rest/api/2/search/jql con paginación nextPageToken
  (el endpoint viejo /search fue retirado de Jira Cloud en 2025).
- Server / Data Center: usa /rest/api/2/search con startAt.
"""
from __future__ import annotations

import time

import requests

try:  # Usa los certificados de Windows/macOS (proxies corporativos, CA internas)
    import truststore
    truststore.inject_into_ssl()
except ImportError:  # sin truststore se usa el bundle de certifi
    pass

SSL_AYUDA = (
    "Error de certificado SSL al conectar con Jira. Suele pasar en redes corporativas "
    "(proxy con inspección SSL) o con Jira Server con certificado propio. Soluciones:\n"
    "  1) Instala truststore para usar los certificados de Windows: "
    ".venv\\Scripts\\python -m pip install truststore\n"
    "  2) O en config.yaml pon  verificar_ssl: C:/ruta/a/ca_empresa.pem\n"
    "  3) Último recurso (inseguro): verificar_ssl: false"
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
            raise JiraError("Faltan credenciales: JIRA_URL y JIRA_TOKEN son obligatorios (.env o Configuración).")
        self.url = url.rstrip("/")
        self.tipo = (tipo or "cloud").lower()
        self.timeout = timeout
        self.s = requests.Session()
        self.s.verify = verify_ssl
        self.s.headers.update({"Accept": "application/json", "Content-Type": "application/json"})
        if email:
            self.s.auth = (email, token)
        else:  # Server/DC con Personal Access Token
            self.s.headers["Authorization"] = f"Bearer {token}"

    # ------------------------------------------------------------ bajo nivel
    def _req(self, method: str, path: str, **kw):
        url = f"{self.url}{path}"
        for intento in range(5):
            try:
                r = self.s.request(method, url, timeout=self.timeout, **kw)
            except requests.exceptions.SSLError as e:
                raise JiraError(f"{SSL_AYUDA}\n\nDetalle: {e}") from e
            if r.status_code == 429:  # rate limit
                time.sleep(int(r.headers.get("Retry-After", 2 + intento * 2)))
                continue
            if r.status_code >= 400:
                detalle = r.text[:400]
                if r.status_code == 401:
                    detalle = "No autorizado: revisa correo/token (Cloud) o PAT (Server)."
                elif r.status_code == 403:
                    detalle = "Prohibido: tu usuario no tiene permiso para este recurso/filtro."
                elif r.status_code == 410 and "search" in path:
                    detalle = "Endpoint retirado. Si usas Jira Cloud pon tipo: cloud en la configuración."
                raise JiraError(f"HTTP {r.status_code} en {path}: {detalle}")
            return r.json() if r.text else {}
        raise JiraError("Demasiadas peticiones (429). Intenta de nuevo en unos minutos.")

    # ------------------------------------------------------------- utilidades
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
            # protección contra paginación que se repite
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
        """Lista de historias [{created, items:[{field, fromString, toString}]}]."""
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

    # ------------------------------------------------------------ comentarios
    def last_comment(self, key: str) -> dict | None:
        """Último comentario del ticket {created, author, body} o None si no tiene."""
        data = self._req("GET", f"/rest/api/2/issue/{key}/comment",
                         params={"orderBy": "-created", "maxResults": 100})
        comentarios = data.get("comments", [])
        if not comentarios:
            return None
        # se elige por fecha por si la instancia ignora orderBy
        c = max(comentarios, key=lambda x: x.get("created", ""))
        return {"created": c.get("created", ""),
                "author": (c.get("author") or {}).get("displayName", ""),
                "body": c.get("body", "")}
