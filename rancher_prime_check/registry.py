"""Image references, registry classification and a minimal read-only OCI registry client."""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Iterable, Optional, Tuple

PRIME_REGISTRY = "registry.rancher.com"
DOCKER_HUB = ("docker.io", "index.docker.io", "registry-1.docker.io")
RANCHER_IMAGE_RE = re.compile(r"^(?:(?:docker\.io|index\.docker\.io|registry-1\.docker\.io)/)?rancher/")

MANIFEST_TYPES = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])


def registry_of(image: str) -> str:
    """Registry host of an image reference; names without a registry are Docker Hub."""
    first = image.split("/", 1)[0]
    if "/" in image and ("." in first or ":" in first or first == "localhost"):
        return first
    return "docker.io"


def classify(registry: str, mirrors: Iterable[str] = ()) -> str:
    """prime | mirror | community | other"""
    if registry == PRIME_REGISTRY:
        return "prime"
    if registry in {m.split("/", 1)[0] for m in mirrors}:
        return "mirror"
    if registry in DOCKER_HUB:
        return "community"
    return "other"


def is_rancher_community(image: str, mirrors: Iterable[str] = ()) -> bool:
    """A Rancher-maintained image pulled from Docker Hub."""
    return classify(registry_of(image), mirrors) == "community" and bool(RANCHER_IMAGE_RE.match(image))


def split_ref(ref: str) -> Tuple[str, str, str]:
    """'host/repo:tag' -> (api host, repository, tag or digest)."""
    reg = registry_of(ref)
    rest = ref[len(reg) + 1:] if ref.startswith(reg + "/") else ref
    if "@" in rest:
        repo, tag = rest.split("@", 1)
    else:
        repo, _, tag = rest.rpartition(":") if ":" in rest.rsplit("/", 1)[-1] else (rest, "", "latest")
    if reg in DOCKER_HUB:
        reg = "registry-1.docker.io"
        if "/" not in repo:
            repo = "library/" + repo
    return reg, repo, tag


def load_credentials() -> Dict[str, str]:
    """host -> base64 'user:password' from the usual container auth files (never printed)."""
    creds = {}
    for path in (os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/nonexistent"), "containers/auth.json"),
                 os.path.expanduser("~/.config/containers/auth.json"),
                 os.path.expanduser("~/.docker/config.json")):
        try:
            with open(path) as f:
                auths = json.load(f).get("auths", {})
        except (OSError, ValueError):
            continue
        for host, entry in auths.items():
            host = re.sub(r"^https?://", "", host).split("/", 1)[0]
            if host in ("index.docker.io", "docker.io"):
                host = "registry-1.docker.io"
            if entry.get("auth") and host not in creds:
                creds[host] = entry["auth"]
    return creds


class RegistryClient:
    """GET-only registry v2 client: resolves the image ID (config digest) of a reference."""

    def __init__(self, credentials: Optional[Dict[str, str]] = None, opener=None, timeout: int = 30):
        self.creds = load_credentials() if credentials is None else credentials
        self.open = opener or urllib.request.urlopen
        self.timeout = timeout
        self.tokens: Dict[Tuple[str, str], str] = {}

    def _token(self, host: str, repo: str, challenge: str) -> Optional[str]:
        params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        if "realm" not in params:
            return None
        query = {"scope": params.get("scope", "repository:%s:pull" % repo)}
        if "service" in params:
            query["service"] = params["service"]
        req = urllib.request.Request(params["realm"] + "?" + urllib.parse.urlencode(query))
        if host in self.creds:
            req.add_header("Authorization", "Basic " + self.creds[host])
        with self.open(req, timeout=self.timeout) as r:
            body = json.load(r)
        return body.get("token") or body.get("access_token")

    def _get_json(self, host: str, repo: str, ref: str) -> Optional[dict]:
        url = "https://%s/v2/%s/manifests/%s" % (host, repo, ref)
        for attempt in (0, 1):
            req = urllib.request.Request(url, headers={"Accept": MANIFEST_TYPES})
            tok = self.tokens.get((host, repo))
            if tok:
                req.add_header("Authorization", "Bearer " + tok)
            elif host in self.creds and attempt:
                req.add_header("Authorization", "Basic " + self.creds[host])
            try:
                with self.open(req, timeout=self.timeout) as r:
                    return json.load(r)
            except urllib.error.HTTPError as err:
                if err.code == 401 and attempt == 0:
                    challenge = err.headers.get("WWW-Authenticate", "")
                    if challenge.lower().startswith("bearer"):
                        tok = self._token(host, repo, challenge)
                        if tok:
                            self.tokens[(host, repo)] = tok
                    continue
                if err.code in (401, 403, 404):
                    return None
                raise
        return None

    def image_id(self, ref: str, platform: str = "linux/amd64") -> Optional[str]:
        """Config digest of the image for the platform, or None when absent or not readable."""
        host, repo, tag = split_ref(ref)
        doc = self._get_json(host, repo, tag)
        if doc is None:
            return None
        if "manifests" in doc:
            os_, _, arch = platform.partition("/")
            pick = [m for m in doc["manifests"]
                    if m.get("platform", {}).get("os") == os_ and m.get("platform", {}).get("architecture") == arch]
            if not pick:
                return None
            doc = self._get_json(host, repo, pick[0]["digest"])
            if doc is None:
                return None
        return (doc.get("config") or {}).get("digest")


def basic(user: str, password: str) -> str:
    return base64.b64encode(("%s:%s" % (user, password)).encode()).decode()
