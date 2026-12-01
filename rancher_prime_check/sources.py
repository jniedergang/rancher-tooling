"""Read-only data sources. Every source answers get(cluster_id, path) with parsed JSON or raises
SourceError; a 404 returns None (the object or the API does not exist on that version)."""
import json
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable, List, Optional


class SourceError(Exception):
    pass


def _check_path(path: str) -> None:
    if not path.startswith("/") or any(c in path for c in " \n\r\t"):
        raise SourceError("refusing a malformed API path: %r" % path)


class RancherApiSource:
    """Rancher API token, every cluster through the Rancher proxy /k8s/clusters/<id>. GET only."""

    def __init__(self, url: str, token: str, ca_file: Optional[str] = None, insecure: bool = False,
                 opener: Optional[Callable] = None, timeout: int = 60):
        self.url = url.rstrip("/")
        self.token = token
        self.timeout = timeout
        if opener:
            self.open = opener
        else:
            ctx = ssl.create_default_context(cafile=ca_file)
            if insecure:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            self.open = lambda req, timeout: urllib.request.urlopen(req, timeout=timeout, context=ctx)

    def get(self, cluster: str, path: str):
        _check_path(path)
        req = urllib.request.Request("%s/k8s/clusters/%s%s" % (self.url, cluster, path), method="GET",
                                     headers={"Authorization": "Bearer " + self.token,
                                              "Accept": "application/json"})
        try:
            with self.open(req, timeout=self.timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return None
            raise SourceError("HTTP %d on %s %s" % (err.code, cluster, path))
        except (urllib.error.URLError, OSError, ValueError) as err:
            raise SourceError("%s on %s %s" % (type(err).__name__, cluster, path))


class KubectlSource:
    """One cluster through `kubectl get --raw`. Any other kubectl verb is refused."""

    def __init__(self, kubeconfig: Optional[str] = None, context: Optional[str] = None,
                 run: Callable = subprocess.run):
        self.base: List[str] = ["kubectl"]
        if kubeconfig:
            self.base += ["--kubeconfig", kubeconfig]
        if context:
            self.base += ["--context", context]
        self.run = run

    def get(self, cluster: str, path: str):
        _check_path(path)
        args = self.base + ["get", "--raw", path]
        if args[len(self.base)] != "get":
            raise SourceError("refusing non read-only verb")
        p = self.run(args, capture_output=True, text=True, timeout=120)
        if p.returncode != 0:
            err = (p.stderr or "").strip()
            if "NotFound" in err or "(404)" in err or "the server could not find" in err:
                return None
            raise SourceError("kubectl: %s" % (err.splitlines()[-1] if err else "exit %d" % p.returncode))
        try:
            return json.loads(p.stdout)
        except ValueError:
            raise SourceError("kubectl returned non-JSON output for %s" % path)


def list_all(source, cluster: str, path: str, limit: int = 500) -> Optional[list]:
    """Follow Kubernetes list pagination; None when the resource type does not exist."""
    items, cont = [], ""
    while True:
        sep = "&" if "?" in path else "?"
        page = source.get(cluster, "%s%slimit=%d%s" % (path, sep, limit, "&continue=" + urllib.parse.quote(cont, safe="") if cont else ""))
        if page is None:
            return None if not items else items
        items += page.get("items") or []
        cont = (page.get("metadata") or {}).get("continue") or ""
        if not cont:
            return items
