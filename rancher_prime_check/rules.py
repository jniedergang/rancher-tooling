"""Rules: each evaluation gives pass, finding or not_evaluable, never a silent pass on missing data."""
from typing import Iterable, List, Optional, Set

from rancher_prime_check.registry import PRIME_REGISTRY, classify, is_rancher_community, registry_of

DOC = "https://documentation.suse.com/cloudnative/rancher-manager/"
RULES = {
    "RANCHER-IMAGE": dict(
        severity="critical", title="Rancher server image comes from the Prime registry",
        why="Prime and Community images share their names; only the registry tells them apart. From 2.16.2 the patch builds exist only in the Prime registry.",
        fix="Upgrade the Rancher release with `--set rancherImage=registry.rancher.com/rancher/rancher` (or your mirror) from the `rancher-prime` chart repository.",
        refs=[DOC]),
    "SYSTEM-DEFAULT-REGISTRY": dict(
        severity="critical", title="Global system-default-registry points to Prime",
        why="An empty `system-default-registry` makes downstream clusters pull their system images from Docker Hub, that is Community builds.",
        fix="Set the `system-default-registry` setting (Global Settings) or the Helm value `systemDefaultRegistry` to `registry.rancher.com` or your mirror.",
        refs=[DOC]),
    "RANCHER-VERSION-PRIME": dict(
        severity="warning", title="Running Rancher version is a Prime release",
        why="A version published only in the Community repositories is not a Prime build and cannot receive Prime patches; Rancher does not support downgrades.",
        fix="Move to the Prime release of the same or a later version as soon as it is published, from the `rancher-prime` chart repository.",
        refs=["https://charts.rancher.com/server-charts/prime/index.yaml"]),
    "RANCHER-PATCH": dict(
        severity="info", title="Latest Prime patch of the running minor is installed",
        why="Prime keeps a minor patched (CVE fixes and backports) without forcing a minor upgrade.",
        fix="Plan the upgrade to the latest Prime patch of your minor.",
        refs=["https://charts.rancher.com/server-charts/prime/index.yaml"]),
    "SCC-REGISTRATION": dict(
        severity="warning", title="Rancher is registered with SUSE Customer Center",
        why="Registration with SUSE Customer Center is planned to become mandatory with Rancher 2.17 (April 2027 target).",
        fix="Global Settings > Registration: online with a registration code, or offline (registration request, offline certificate from SCC).",
        refs=[DOC + "v2.15/en/rancher-admin/scc-registration.html"]),
    "CLUSTER-REGISTRY": dict(
        severity="critical", title="Downstream cluster registry override points to Prime",
        why="A cluster-level `system-default-registry` overrides the global one for that cluster's system images.",
        fix="Cluster Management > Edit Config > Registries: set the system default registry to `registry.rancher.com` or your mirror, or remove the override.",
        refs=[DOC]),
    "CLUSTER-SCC-CREDENTIALS": dict(
        severity="warning", title="Cluster pulling from registry.rancher.com has registry credentials",
        why="From Rancher 2.16.2 patch builds are served only to authenticated SCC subscribers; nodes pulling directly from registry.rancher.com will need credentials.",
        fix="Cluster Management > Edit Config > Registries: add an authentication secret for `registry.rancher.com` with your SCC registry credentials once SUSE publishes them.",
        refs=[DOC]),
    "PODS-COMMUNITY": dict(
        severity="critical", title="No running Rancher image is pulled from Docker Hub",
        why="Rancher images (`rancher/...`) pulled from Docker Hub are Community builds.",
        fix="Point the registry settings (global, cluster, Helm values) to `registry.rancher.com` or your mirror, then redeploy or upgrade the affected components.",
        refs=[DOC]),
    "NODES-COMMUNITY": dict(
        severity="warning", title="Nodes hold no Rancher image named docker.io/rancher",
        why="Images cached on nodes under Docker Hub names were pulled from Docker Hub, unless the node redirects docker.io to a mirror in registries.yaml.",
        fix="Check the node registries.yaml (check-node-registry.sh of the guide); remove the stale images once the registry settings are fixed.",
        refs=[DOC]),
    "MIRROR-CONTENT": dict(
        severity="critical", title="Private registry holds the Prime images",
        why="An air-gapped registry filled with rancher-save-images.sh without --source-registry holds Docker Hub (Community) builds, and misses Prime-only patches.",
        fix="Refill the registry from Prime: `rancher-save-images.sh --source-registry registry.rancher.com`, or `skopeo copy --all` from registry.rancher.com.",
        refs=["https://prime.ribs.rancher.io/"]),
}


def R(rule, status, cluster, detail, items=None):
    return {"rule": rule, "severity": RULES[rule]["severity"], "status": status, "cluster": cluster,
            "detail": detail, "items": items or []}


def _registry_judge(rule, cluster, label, reg, mirrors):
    cls = classify(reg, mirrors)
    if cls in ("prime", "mirror"):
        return R(rule, "pass", cluster, "%s: %s (%s)" % (label, reg, "Prime registry" if cls == "prime" else "approved mirror"))
    if cls == "community":
        return R(rule, "finding", cluster, "%s: %s (Docker Hub, Community builds)" % (label, reg))
    return R(rule, "finding", cluster, "%s: %s is not a known Prime registry; declare it with --mirror if it mirrors %s"
             % (label, reg, PRIME_REGISTRY))


def evaluate(snap: dict, mirrors: Iterable[str] = (), prime_versions: Optional[Set[str]] = None,
             community_versions: Optional[Set[str]] = None, mirror_results: Optional[list] = None) -> List[dict]:
    from rancher_prime_check.indexes import latest_patch
    mirrors = list(mirrors)
    out = []
    rch = snap.get("rancher")
    local = next((c["name"] for c in snap.get("clusters", []) if c["id"] == "local"), "local")
    if rch:
        img = rch.get("image")
        out.append(_registry_judge("RANCHER-IMAGE", local, "image %s" % img, registry_of(img), mirrors) if img
                   else R("RANCHER-IMAGE", "not_evaluable", local,
                          "single-node Docker install: check the image of the Rancher container (docker ps), it must be registry.rancher.com/rancher/rancher"
                          if rch.get("install") == "docker" else "Rancher deployment image not readable"))
        sdr = rch.get("system_default_registry")
        if sdr is None:
            out.append(R("SYSTEM-DEFAULT-REGISTRY", "not_evaluable", local, "setting not readable"))
        elif not sdr:
            out.append(R("SYSTEM-DEFAULT-REGISTRY", "finding", local, "empty: system images come from Docker Hub"))
        else:
            out.append(_registry_judge("SYSTEM-DEFAULT-REGISTRY", local, "value", sdr.split("/", 1)[0], mirrors))
        ver = (rch.get("version") or "").lstrip("v")
        if not ver or prime_versions is None:
            out.append(R("RANCHER-VERSION-PRIME", "not_evaluable", local,
                         "Prime chart index not available (offline: pass --prime-index FILE)" if ver else "version unknown"))
            out.append(R("RANCHER-PATCH", "not_evaluable", local, "Prime chart index not available"))
        else:
            if ver in prime_versions:
                out.append(R("RANCHER-VERSION-PRIME", "pass", local, "v%s is published in the Prime chart repository" % ver))
            elif community_versions and ver in community_versions:
                out.append(R("RANCHER-VERSION-PRIME", "finding", local, "v%s is a Community release, not (yet) published for Prime" % ver))
            else:
                out.append(R("RANCHER-VERSION-PRIME", "finding", local, "v%s is in no public chart index (pre-release or custom build?)" % ver))
            latest = latest_patch(prime_versions, ver)
            if latest and tuple(map(int, latest.split("."))) > tuple(int(x) for x in ver.split("-")[0].split(".")):
                out.append(R("RANCHER-PATCH", "finding", local, "v%s runs, latest Prime patch of this minor is v%s" % (ver, latest)))
            elif latest:
                out.append(R("RANCHER-PATCH", "pass", local, "v%s is the latest Prime patch of its minor" % ver))
            else:
                out.append(R("RANCHER-PATCH", "not_evaluable", local, "no Prime release of this minor"))
        reg = rch.get("registration")
        if reg is None:
            out.append(R("SCC-REGISTRATION", "not_evaluable", local, "registration API absent (Rancher before 2.12) or not readable"))
        else:
            act = [r for r in reg["registrations"] if r.get("active")]
            if act:
                out.append(R("SCC-REGISTRATION", "pass", local, "registered (%s mode, system ID %s)"
                             % (act[0].get("mode") or "online", act[0].get("system_id") or "n/a")))
            elif reg["registrations"]:
                out.append(R("SCC-REGISTRATION", "finding", local, "a registration exists but is not active"))
            else:
                out.append(R("SCC-REGISTRATION", "finding", local, "not registered"))
        for pc in rch.get("provisioned_clusters") or []:
            name = "%s/%s" % (pc.get("namespace"), pc.get("name"))
            if not pc.get("rke"):
                continue
            o = pc.get("system_default_registry")
            if o:
                out.append(_registry_judge("CLUSTER-REGISTRY", name, "override", o.split("/", 1)[0], mirrors))
            else:
                out.append(R("CLUSTER-REGISTRY", "pass", name, "no override: inherits the global setting"))
            effective = (o or sdr or "").split("/", 1)[0]
            pulls_prime = effective == PRIME_REGISTRY or any(
                any(PRIME_REGISTRY in e for e in eps) for eps in (pc.get("mirrors") or {}).values())
            if not pulls_prime:
                continue
            if PRIME_REGISTRY in (pc.get("registry_auth") or []):
                out.append(R("CLUSTER-SCC-CREDENTIALS", "pass", name, "credentials referenced for registry.rancher.com"))
            else:
                out.append(R("CLUSTER-SCC-CREDENTIALS", "finding", name, "pulls from registry.rancher.com without credentials"))

    for c in snap.get("clusters", []):
        name = c["name"]
        if c.get("pod_images") is None:
            out.append(R("PODS-COMMUNITY", "not_evaluable", name, "pods not readable"))
        else:
            bad = sorted({p["image"] for p in c["pod_images"] if is_rancher_community(p["image"], mirrors)})
            out.append(R("PODS-COMMUNITY", "finding" if bad else "pass", name,
                         "%d Rancher images from Docker Hub" % len(bad) if bad else
                         "%d distinct images, none of them a Rancher image from Docker Hub" % len({p["image"] for p in c["pod_images"]}),
                         bad))
        if c.get("node_images") is None:
            out.append(R("NODES-COMMUNITY", "not_evaluable", name, "nodes not readable"))
        else:
            bad = sorted({n["image"] for n in c["node_images"] if is_rancher_community(n["image"], mirrors)})
            out.append(R("NODES-COMMUNITY", "finding" if bad else "pass", name,
                         "%d Rancher images cached under Docker Hub names" % len(bad) if bad else "no Rancher image under a Docker Hub name", bad))

    if mirror_results is not None:
        bad = [m for m in mirror_results if m["status"] in ("missing", "community", "different")]
        unk = [m for m in mirror_results if m["status"] == "unreadable"]
        detail = "%d images checked: %d identical to Prime, %d missing, %d Community builds, %d other differences" % (
            len(mirror_results), sum(m["status"] == "same" for m in mirror_results),
            sum(m["status"] == "missing" for m in mirror_results), sum(m["status"] == "community" for m in mirror_results),
            sum(m["status"] == "different" for m in mirror_results))
        if unk:
            detail += ", %d not readable in the Prime registry" % len(unk)
        out.append(R("MIRROR-CONTENT", "finding" if bad else ("not_evaluable" if not mirror_results else "pass"),
                     mirror_results[0]["mirror"] if mirror_results else "mirror", detail,
                     ["%s: %s" % (m["image"], m["status"]) for m in bad]))
    return out


def verify_mirror(client, mirror: str, images: List[str], platform: str = "linux/amd64", jobs: int = 8) -> List[dict]:
    """Compare each image of the list in the mirror with registry.rancher.com (and Docker Hub when they differ)."""
    from concurrent.futures import ThreadPoolExecutor

    def one(img):
        prime = client.image_id("%s/%s" % (PRIME_REGISTRY, img), platform)
        mine = client.image_id("%s/%s" % (mirror, img), platform)
        if prime is None:
            status = "unreadable"
        elif mine is None:
            status = "missing"
        elif mine == prime:
            status = "same"
        elif mine == client.image_id("docker.io/" + img, platform):
            status = "community"
        else:
            status = "different"
        return {"mirror": mirror, "image": img, "status": status}

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        return list(pool.map(one, images))
