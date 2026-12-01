"""Collect a minimal snapshot: only the fields the rules need (image names, registry settings,
registration status). No pod spec, no environment variable, no secret is ever kept."""
from datetime import datetime, timezone
from typing import List, Optional

from rancher_prime_check import __version__
from rancher_prime_check.sources import SourceError, list_all

SNAPSHOT_FORMAT = 1
P_DEPLOY = "/apis/apps/v1/namespaces/cattle-system/deployments/rancher"
P_SETTING = "/apis/management.cattle.io/v3/settings/%s"
P_MGMT_CLUSTERS = "/apis/management.cattle.io/v3/clusters"
P_PROV_CLUSTERS = "/apis/provisioning.cattle.io/v1/clusters"
P_REGISTRATIONS = "/apis/scc.cattle.io/v1/registrations"
P_PODS = "/api/v1/pods"
P_NODES = "/api/v1/nodes"


def _try(errors: list, what: str, fn):
    try:
        return fn()
    except SourceError as err:
        errors.append({"what": what, "error": str(err)})
        return None


def _pod_images(pods: list) -> list:
    out = {}
    for pod in pods:
        ns = (pod.get("metadata") or {}).get("namespace", "")
        spec = pod.get("spec") or {}
        for c in (spec.get("initContainers") or []) + (spec.get("containers") or []):
            img = c.get("image")
            if img:
                key = (img, ns)
                out[key] = out.get(key, 0) + 1
    return [{"image": i, "namespace": ns, "count": n} for (i, ns), n in sorted(out.items())]


def _node_images(nodes: list) -> list:
    out = {}
    for node in nodes:
        for entry in (node.get("status") or {}).get("images") or []:
            names = [n for n in entry.get("names") or [] if "@sha256:" not in n] or entry.get("names") or []
            for n in names[:1]:
                out[n] = out.get(n, 0) + 1
    return [{"image": i, "nodes": n} for i, n in sorted(out.items())]


def _registration(items: Optional[list]) -> Optional[dict]:
    """None when the API does not exist (Rancher before 2.12)."""
    if items is None:
        return None
    regs = []
    for it in items:
        # fields of registrations.scc.cattle.io/v1 (Rancher 2.15): status.activationStatus.activated,
        # status.sccSystemID, status.registrationExpiresAt; nothing from subscriptionInfo is kept
        st = it.get("status") or {}
        sid = st.get("sccSystemID") or st.get("sccSystemId")
        activated = (st.get("activationStatus") or {}).get("activated")
        conds = {c.get("type"): c.get("status") for c in st.get("conditions") or [] if isinstance(c, dict)}
        active = activated if isinstance(activated, bool) else (
            bool(sid) or any(conds.get(t) == "True" for t in ("Activated", "Registered", "Active")))
        regs.append({"name": (it.get("metadata") or {}).get("name"), "mode": (it.get("spec") or {}).get("mode"),
                     "system_id": str(sid) if sid else None, "active": active,
                     "expires": st.get("registrationExpiresAt")})
    return {"registrations": regs}


def _prov_cluster(c: dict) -> dict:
    rke = (c.get("spec") or {}).get("rkeConfig") or {}
    regs = rke.get("registries") or {}
    return {
        "name": (c.get("metadata") or {}).get("name"),
        "namespace": (c.get("metadata") or {}).get("namespace"),
        "management_id": (c.get("status") or {}).get("clusterName"),
        "kubernetes_version": (c.get("spec") or {}).get("kubernetesVersion"),
        "rke": bool(rke),
        "system_default_registry": (rke.get("machineGlobalConfig") or {}).get("system-default-registry") or "",
        "mirrors": {k: list((v or {}).get("endpoint") or []) for k, v in (regs.get("mirrors") or {}).items()},
        # only whether credentials are referenced, never their content
        "registry_auth": sorted(k for k, v in (regs.get("configs") or {}).items()
                                if (v or {}).get("authConfigSecretName")),
    }


def collect_cluster(source, cluster_id: str, name: str) -> dict:
    errors: list = []
    pods = _try(errors, "pods", lambda: list_all(source, cluster_id, P_PODS))
    nodes = _try(errors, "nodes", lambda: list_all(source, cluster_id, P_NODES))
    versions = sorted({(n.get("status") or {}).get("nodeInfo", {}).get("kubeletVersion", "") for n in nodes or []} - {""})
    return {"id": cluster_id, "name": name, "pod_images": _pod_images(pods) if pods is not None else None,
            "node_images": _node_images(nodes) if nodes is not None else None,
            "nodes": len(nodes) if nodes is not None else None, "kubelet_versions": versions, "errors": errors}


def collect(source, mode: str, cluster_name: str = "local", only: Optional[List[str]] = None,
            local_id: str = "local") -> dict:
    """mode 'rancher': local + every downstream cluster through the Rancher proxy.
    mode 'kubectl': the single cluster behind the kubeconfig (Rancher checks if it runs Rancher)."""
    errors: list = []
    snap = {"format": SNAPSHOT_FORMAT, "tool_version": __version__, "mode": mode,
            "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "rancher": None, "clusters": [], "errors": errors}

    deploy = _try(errors, "rancher deployment", lambda: source.get(local_id, P_DEPLOY))
    setting = lambda n: (_try(errors, "setting " + n, lambda: source.get(local_id, P_SETTING % n)) or {})
    ver = setting("server-version")
    if deploy is not None or ver:
        # no deployment but Rancher settings: single-node Docker install, the image is not visible
        containers = (((deploy or {}).get("spec") or {}).get("template") or {}).get("spec", {}).get("containers") or []
        image = containers[0].get("image") if containers else None
        sdr = setting("system-default-registry")
        regs = _try(errors, "registrations", lambda: list_all(source, local_id, P_REGISTRATIONS))
        prov = _try(errors, "provisioning clusters", lambda: list_all(source, local_id, P_PROV_CLUSTERS)) or []
        snap["rancher"] = {
            "install": "helm" if deploy is not None else "docker",
            "image": image,
            "version": ver.get("value") or (image.rsplit(":", 1)[-1] if image and ":" in image else None),
            "system_default_registry": sdr.get("value", "") if sdr else None,
            "registration": _registration(regs),
            "provisioned_clusters": [_prov_cluster(c) for c in prov],
        }

    if mode == "rancher":
        mgmt = _try(errors, "cluster list", lambda: list_all(source, local_id, P_MGMT_CLUSTERS)) or []
        targets = [((c.get("metadata") or {}).get("name"), (c.get("spec") or {}).get("displayName")
                    or (c.get("metadata") or {}).get("name")) for c in mgmt]
        if not targets:
            targets = [(local_id, "local")]
    else:
        targets = [(local_id, cluster_name)]
    for cid, name in targets:
        if only and name not in only and cid not in only:
            continue
        snap["clusters"].append(collect_cluster(source, cid, name))
    return snap
