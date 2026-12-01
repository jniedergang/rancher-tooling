"""Rancher chart indexes (Prime and Community) and Prime air-gap artifacts."""
import hashlib
import re
import urllib.request
from typing import Callable, List, Optional, Set

PRIME_INDEX = "https://charts.rancher.com/server-charts/prime/index.yaml"
COMMUNITY_INDEXES = ("https://releases.rancher.com/server-charts/latest/index.yaml",
                     "https://releases.rancher.com/server-charts/stable/index.yaml")
ARTIFACTS = "https://prime.ribs.rancher.io/rancher"
VERSION_RE = re.compile(r"^\s+(?:-\s+)?version:\s*[\"']?v?(\d+\.\d+\.\d+(?:-[\w.]+)?)[\"']?\s*$", re.M)


def fetch(url: str, opener: Callable = urllib.request.urlopen, timeout: int = 60) -> bytes:
    if url.startswith("/") or url.startswith("file:"):
        with open(url[5:] if url.startswith("file:") else url, "rb") as f:
            return f.read()
    with opener(url, timeout=timeout) as r:
        return r.read()


def versions(index_text: str) -> Set[str]:
    return set(VERSION_RE.findall(index_text))


def _key(v: str):
    return tuple(int(x) for x in v.split("-")[0].split("."))


def latest_patch(all_versions: Set[str], version: str) -> Optional[str]:
    minor = ".".join(version.lstrip("v").split(".")[:2])
    same = [v for v in all_versions if "-" not in v and v.startswith(minor + ".")]
    return max(same, key=_key) if same else None


def prime_image_list(version: str, opener: Callable = urllib.request.urlopen) -> List[str]:
    """rancher-images.txt of a Prime release, checked against the published sha256sum.txt."""
    base = "%s/%s" % (ARTIFACTS, version if version.startswith("v") else "v" + version)
    images = fetch(base + "/rancher-images.txt", opener)
    sums = fetch(base + "/sha256sum.txt", opener).decode()
    want = next((l.split()[0] for l in sums.splitlines() if l.strip().endswith(" rancher-images.txt")), None)
    if want != hashlib.sha256(images).hexdigest():
        raise ValueError("rancher-images.txt does not match the published sha256sum.txt")
    return parse_image_list(images.decode())


def parse_image_list(text: str) -> List[str]:
    return [l.split("#", 1)[0].strip() for l in text.splitlines() if l.split("#", 1)[0].strip()]
