"""Deterministic tests: fake sources, fake registry, no network, no cluster."""
import hashlib
import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
from email.message import Message

from rancher_prime_check import cli, indexes, registry
from rancher_prime_check.collect import collect
from rancher_prime_check.report import merge, render_html, write_all, build_result
from rancher_prime_check.rules import evaluate, verify_mirror
from rancher_prime_check.sources import KubectlSource, RancherApiSource, SourceError, list_all


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


def pod(ns, *images, init=()):
    return {"metadata": {"namespace": ns},
            "spec": {"initContainers": [{"image": i} for i in init],
                     "containers": [{"image": i, "env": [{"name": "PASSWORD", "value": "s3cret"}]} for i in images]}}


def node(*names, kubelet="v1.33.5+rke2r1"):
    return {"status": {"images": [{"names": [n + "@sha256:abc", n]} for n in names],
                       "nodeInfo": {"kubeletVersion": kubelet}}}


PRIME_ESTATE = {
    ("local", "/apis/apps/v1/namespaces/cattle-system/deployments/rancher"):
        {"spec": {"template": {"spec": {"containers": [{"image": "registry.rancher.com/rancher/rancher:v2.15.3"}]}}}},
    ("local", "/apis/management.cattle.io/v3/settings/system-default-registry"): {"value": "registry.rancher.com"},
    ("local", "/apis/management.cattle.io/v3/settings/server-version"): {"value": "v2.15.3"},
    ("local", "/apis/scc.cattle.io/v1/registrations"):
        {"items": [{"metadata": {"name": "r1"}, "spec": {"mode": "online"}, "status": {"sccSystemID": 4242, "activationStatus": {"activated": True}, "subscriptionInfo": {"regCodeHash": "HASHSECRET"}}}]},
    ("local", "/apis/provisioning.cattle.io/v1/clusters"): {"items": [
        {"metadata": {"name": "prod", "namespace": "fleet-default"}, "status": {"clusterName": "c-m-1"},
         "spec": {"kubernetesVersion": "v1.33.5+rke2r1", "rkeConfig": {
             "registries": {"configs": {"registry.rancher.com": {"authConfigSecretName": "scc-pull"}}}}}}]},
    ("local", "/apis/management.cattle.io/v3/clusters"): {"items": [
        {"metadata": {"name": "local"}, "spec": {"displayName": "local"}},
        {"metadata": {"name": "c-m-1"}, "spec": {"displayName": "prod"}}]},
    ("local", "/api/v1/pods"): {"items": [pod("cattle-system", "registry.rancher.com/rancher/rancher:v2.15.3")],
                                "metadata": {"continue": "tok/1"}},
    ("local", "/api/v1/pods#2"): {"items": [pod("kube-system", "registry.rancher.com/rancher/hardened-coredns:v1",
                                                init=["registry.rancher.com/rancher/fleet:v0.16"])]},
    ("local", "/api/v1/nodes"): {"items": [node("registry.rancher.com/rancher/rancher:v2.15.3")]},
    ("c-m-1", "/api/v1/pods"): {"items": [pod("app", "quay.io/acme/shop:1", "registry.rancher.com/rancher/rancher-agent:v2.15.3")]},
    ("c-m-1", "/api/v1/nodes"): {"items": [node("registry.rancher.com/rancher/rke2-runtime:v1.33.5-rke2r1")]},
}


class FakeSource:
    def __init__(self, data, fail=()):
        self.data, self.fail, self.calls = data, set(fail), []

    def get(self, cluster, path):
        self.calls.append((cluster, path))
        base = path.split("?", 1)[0]
        if (cluster, base) in self.fail:
            raise SourceError("HTTP 403 on %s %s" % (cluster, base))
        if "continue=" in path:
            base += "#2"
        return self.data.get((cluster, base))


def community_estate():
    d = dict(PRIME_ESTATE)
    d[("local", "/apis/apps/v1/namespaces/cattle-system/deployments/rancher")] = {
        "spec": {"template": {"spec": {"containers": [{"image": "rancher/rancher:v2.16.0"}]}}}}
    d[("local", "/apis/management.cattle.io/v3/settings/system-default-registry")] = {"value": ""}
    d[("local", "/apis/management.cattle.io/v3/settings/server-version")] = {"value": "v2.16.0"}
    d[("local", "/apis/scc.cattle.io/v1/registrations")] = {"items": []}
    d[("local", "/apis/provisioning.cattle.io/v1/clusters")] = {"items": [
        {"metadata": {"name": "prod", "namespace": "fleet-default"}, "status": {"clusterName": "c-m-1"},
         "spec": {"rkeConfig": {"machineGlobalConfig": {"system-default-registry": "docker.io"}}}},
        {"metadata": {"name": "edge", "namespace": "fleet-default"},
         "spec": {"rkeConfig": {"machineGlobalConfig": {"system-default-registry": "registry.rancher.com"}}}}]}
    d[("local", "/api/v1/pods")] = {"items": [pod("cattle-system", "rancher/rancher:v2.16.0", "docker.io/rancher/fleet:v0.17")]}
    d[("c-m-1", "/api/v1/nodes")] = {"items": [node("docker.io/rancher/rke2-runtime:v1.34.1-rke2r1")]}
    return d


PRIME_VERSIONS = {"2.15.3", "2.15.4", "2.14.9"}
COMMUNITY_VERSIONS = {"2.15.3", "2.16.0"}


def by(results, rule, cluster=None):
    return [r for r in results if r["rule"] == rule and (cluster is None or r["cluster"] == cluster)]


class RegistryNames(unittest.TestCase):
    def test_registry_and_class(self):
        self.assertEqual(registry.registry_of("rancher/rancher:v1"), "docker.io")
        self.assertEqual(registry.registry_of("nginx"), "docker.io")
        self.assertEqual(registry.registry_of("harbor.local:5000/rancher/x:1"), "harbor.local:5000")
        self.assertEqual(registry.classify("harbor.local:5000", ["harbor.local:5000/prefix"]), "mirror")
        self.assertEqual(registry.classify("registry.rancher.com"), "prime")
        self.assertEqual(registry.classify("quay.io"), "other")
        self.assertTrue(registry.is_rancher_community("docker.io/rancher/fleet:1"))
        self.assertTrue(registry.is_rancher_community("rancher/fleet:1"))
        self.assertFalse(registry.is_rancher_community("library/nginx:1"))
        self.assertFalse(registry.is_rancher_community("registry.rancher.com/rancher/fleet:1"))

    def test_split_ref(self):
        self.assertEqual(registry.split_ref("rancher/rancher:v2.15.4"), ("registry-1.docker.io", "rancher/rancher", "v2.15.4"))
        self.assertEqual(registry.split_ref("nginx"), ("registry-1.docker.io", "library/nginx", "latest"))
        self.assertEqual(registry.split_ref("h:5000/a/b@sha256:1"), ("h:5000", "a/b", "sha256:1"))


class Collect(unittest.TestCase):
    def test_rancher_mode_reads_every_cluster_get_only_and_keeps_no_pod_spec(self):
        src = FakeSource(PRIME_ESTATE)
        snap = collect(src, "rancher")
        self.assertEqual([c["name"] for c in snap["clusters"]], ["local", "prod"])
        local = snap["clusters"][0]
        self.assertIn({"image": "registry.rancher.com/rancher/fleet:v0.16", "namespace": "kube-system", "count": 1},
                      local["pod_images"])  # second page and init containers
        self.assertTrue(any("continue=tok%2F1" in p for _, p in src.calls))
        self.assertEqual(snap["rancher"]["registration"]["registrations"][0]["system_id"], "4242")
        self.assertEqual(snap["rancher"]["provisioned_clusters"][0]["registry_auth"], ["registry.rancher.com"])
        self.assertNotIn("s3cret", json.dumps(snap))
        self.assertNotIn("scc-pull", json.dumps(snap))
        self.assertNotIn("HASHSECRET", json.dumps(snap))
        self.assertEqual(local["node_images"], [{"image": "registry.rancher.com/rancher/rancher:v2.15.3", "nodes": 1}])

    def test_unreadable_data_is_recorded(self):
        snap = collect(FakeSource(PRIME_ESTATE, fail=[("c-m-1", "/api/v1/pods")]), "rancher")
        prod = snap["clusters"][1]
        self.assertIsNone(prod["pod_images"])
        self.assertIn("403", prod["errors"][0]["error"])
        r = evaluate(snap, [], PRIME_VERSIONS, COMMUNITY_VERSIONS)
        self.assertEqual(by(r, "PODS-COMMUNITY", "prod")[0]["status"], "not_evaluable")

    def test_kubectl_mode_single_cluster_without_rancher(self):
        data = {("local", "/api/v1/pods"): {"items": [pod("x", "registry.rancher.com/rancher/a:1")]},
                ("local", "/api/v1/nodes"): {"items": []}}
        snap = collect(FakeSource(data), "kubectl", cluster_name="edge-1")
        self.assertIsNone(snap["rancher"])
        self.assertEqual([c["name"] for c in snap["clusters"]], ["edge-1"])


class Rules(unittest.TestCase):
    def test_prime_estate_passes(self):
        r = evaluate(collect(FakeSource(PRIME_ESTATE), "rancher"), [], PRIME_VERSIONS, COMMUNITY_VERSIONS)
        self.assertEqual([x for x in r if x["status"] == "finding"], by(r, "RANCHER-PATCH"))
        self.assertIn("v2.15.4", by(r, "RANCHER-PATCH")[0]["detail"])
        self.assertEqual(by(r, "SCC-REGISTRATION")[0]["status"], "pass")
        self.assertEqual(by(r, "CLUSTER-SCC-CREDENTIALS")[0]["status"], "pass")

    def test_community_estate_findings(self):
        r = evaluate(collect(FakeSource(community_estate()), "rancher"), [], PRIME_VERSIONS, COMMUNITY_VERSIONS)
        st = {(x["rule"], x["cluster"]): x for x in r}
        self.assertEqual(st[("RANCHER-IMAGE", "local")]["status"], "finding")
        self.assertIn("empty", st[("SYSTEM-DEFAULT-REGISTRY", "local")]["detail"])
        self.assertIn("Community release", st[("RANCHER-VERSION-PRIME", "local")]["detail"])
        self.assertIn("not registered", st[("SCC-REGISTRATION", "local")]["detail"])
        self.assertEqual(st[("CLUSTER-REGISTRY", "fleet-default/prod")]["status"], "finding")
        self.assertEqual(st[("CLUSTER-REGISTRY", "fleet-default/edge")]["status"], "pass")
        self.assertEqual(st[("CLUSTER-SCC-CREDENTIALS", "fleet-default/edge")]["status"], "finding")
        self.assertEqual(st[("PODS-COMMUNITY", "local")]["items"], ["docker.io/rancher/fleet:v0.17", "rancher/rancher:v2.16.0"])
        self.assertEqual(st[("NODES-COMMUNITY", "prod")]["status"], "finding")

    def test_offline_and_unknown_registry(self):
        snap = collect(FakeSource(PRIME_ESTATE), "rancher")
        snap["rancher"]["image"] = "harbor.local:5000/rancher/rancher:v2.15.3"
        r = evaluate(snap, [], None, None)
        self.assertEqual(by(r, "RANCHER-VERSION-PRIME")[0]["status"], "not_evaluable")
        self.assertEqual(by(r, "RANCHER-IMAGE")[0]["status"], "finding")  # unknown registry never passes
        r = evaluate(snap, ["harbor.local:5000"], None, None)
        self.assertEqual(by(r, "RANCHER-IMAGE")[0]["status"], "pass")

    def test_registration_present_but_not_activated(self):
        d = dict(PRIME_ESTATE)
        d[("local", "/apis/scc.cattle.io/v1/registrations")] = {"items": [
            {"metadata": {"name": "r"}, "spec": {"mode": "offline"}, "status": {"sccSystemID": 7, "activationStatus": {"activated": False}}}]}
        r = evaluate(collect(FakeSource(d), "rancher"), [], PRIME_VERSIONS, None)
        self.assertIn("not active", by(r, "SCC-REGISTRATION")[0]["detail"])

    def test_registration_api_absent(self):
        d = dict(PRIME_ESTATE)
        del d[("local", "/apis/scc.cattle.io/v1/registrations")]
        r = evaluate(collect(FakeSource(d), "rancher"), [], PRIME_VERSIONS, None)
        self.assertEqual(by(r, "SCC-REGISTRATION")[0]["status"], "not_evaluable")


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(url, code, auth=None):
    h = Message()
    if auth:
        h["WWW-Authenticate"] = auth
    return urllib.error.HTTPError(url, code, "x", h, io.BytesIO(b""))


class Registry(unittest.TestCase):
    def setUp(self):
        self.seen = []
        prime_index = {"manifests": [
            {"digest": "sha256:arm", "platform": {"os": "linux", "architecture": "arm64"}},
            {"digest": "sha256:amd", "platform": {"os": "linux", "architecture": "amd64"}}]}
        self.store = {
            "https://registry.rancher.com/v2/rancher/a/manifests/1": prime_index,
            "https://registry.rancher.com/v2/rancher/a/manifests/sha256:amd": {"config": {"digest": "sha256:ID-A"}},
            "https://harbor.local/v2/rancher/a/manifests/1": {"config": {"digest": "sha256:ID-A"}},
            "https://registry.rancher.com/v2/rancher/b/manifests/1": {"config": {"digest": "sha256:ID-B"}},
            "https://harbor.local/v2/rancher/b/manifests/1": {"config": {"digest": "sha256:HUB-B"}},
            "https://registry-1.docker.io/v2/rancher/b/manifests/1": {"config": {"digest": "sha256:HUB-B"}},
            "https://registry.rancher.com/v2/rancher/c/manifests/1": {"config": {"digest": "sha256:ID-C"}},
            "https://harbor.local/v2/rancher/d/manifests/1": {"config": {"digest": "sha256:X"}},
        }

        def opener(req, timeout=0):
            url = req.full_url if hasattr(req, "full_url") else req
            auth = req.get_header("Authorization") if hasattr(req, "get_header") else None
            self.seen.append((url, auth))
            if url.startswith("https://auth.example/token"):
                return FakeResp(json.dumps({"token": "T"}).encode())
            if url.startswith("https://registry.rancher.com/") and auth != "Bearer T":
                raise http_error(url, 401, 'Bearer realm="https://auth.example/token",service="reg",scope="repository:rancher/a:pull"')
            if url not in self.store:
                raise http_error(url, 404)
            return FakeResp(json.dumps(self.store[url]).encode())
        self.client = registry.RegistryClient(credentials={"registry.rancher.com": "dXNlcjpwYXNz"}, opener=opener)

    def test_token_flow_and_platform(self):
        self.assertEqual(self.client.image_id("registry.rancher.com/rancher/a:1"), "sha256:ID-A")
        tok = [a for u, a in self.seen if u.startswith("https://auth.example")]
        self.assertEqual(tok, ["Basic dXNlcjpwYXNz"])
        self.assertIsNone(self.client.image_id("registry.rancher.com/rancher/a:1", "linux/s390x"))

    def test_verify_mirror_statuses(self):
        res = verify_mirror(self.client, "harbor.local", ["rancher/a:1", "rancher/b:1", "rancher/c:1", "rancher/z:1"])
        self.assertEqual([r["status"] for r in res], ["same", "community", "missing", "unreadable"])
        r = evaluate({"clusters": []}, [], None, None, res)
        m = by(r, "MIRROR-CONTENT")[0]
        self.assertEqual(m["status"], "finding")
        self.assertEqual(m["items"], ["rancher/b:1: community", "rancher/c:1: missing"])


class Sources(unittest.TestCase):
    def test_kubectl_only_get_raw(self):
        calls = []

        def run(args, **kw):
            calls.append(args)
            if "missing" in args[-1]:
                return subprocess.CompletedProcess(args, 1, "", 'Error from server (NotFound): the server could not find')
            return subprocess.CompletedProcess(args, 0, '{"ok": 1}', "")
        s = KubectlSource("k.yaml", "ctx", run=run)
        self.assertEqual(s.get("local", "/api/v1/nodes"), {"ok": 1})
        self.assertEqual(calls[0], ["kubectl", "--kubeconfig", "k.yaml", "--context", "ctx", "get", "--raw", "/api/v1/nodes"])
        self.assertIsNone(s.get("local", "/apis/missing"))
        with self.assertRaises(SourceError):
            s.get("local", "/api; rm -rf /")

    def test_rancher_api_get_with_bearer(self):
        seen = []

        def opener(req, timeout=0):
            seen.append(req)
            if req.full_url.endswith("/gone"):
                raise http_error(req.full_url, 404)
            if req.full_url.endswith("/denied"):
                raise http_error(req.full_url, 403)
            return FakeResp(b'{"items": [1], "metadata": {}}')
        s = RancherApiSource("https://r.example/", "tok", opener=opener)
        self.assertEqual(list_all(s, "c-1", "/api/v1/pods"), [1])
        self.assertEqual(seen[0].get_method(), "GET")
        self.assertEqual(seen[0].full_url, "https://r.example/k8s/clusters/c-1/api/v1/pods?limit=500")
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer tok")
        self.assertIsNone(s.get("c-1", "/gone"))
        with self.assertRaises(SourceError):
            s.get("c-1", "/denied")


class Indexes(unittest.TestCase):
    def test_versions_and_patch(self):
        v = indexes.versions("entries:\n  rancher:\n  - version: 2.15.3\n    appVersion: v2.15.3\n  - apiVersion: v2\n    version: \"2.15.4\"\n  - version: 2.16.0-rc1\n")
        self.assertEqual(v, {"2.15.3", "2.15.4", "2.16.0-rc1"})
        self.assertEqual(indexes.latest_patch(v, "v2.15.1"), "2.15.4")
        self.assertIsNone(indexes.latest_patch(v, "2.16.0"))

    def test_prime_image_list_checksum(self):
        files = {"rancher-images.txt": b"rancher/a:1\n# c\n\nrancher/b:2\n"}
        files["sha256sum.txt"] = ("%s rancher-images.txt\n" % hashlib.sha256(files["rancher-images.txt"]).hexdigest()).encode()
        op = lambda url, timeout=0: FakeResp(files[url.rsplit("/", 1)[-1]])
        self.assertEqual(indexes.prime_image_list("2.15.4", op), ["rancher/a:1", "rancher/b:2"])
        files["rancher-images.txt"] += b"evil/x:1\n"
        with self.assertRaises(ValueError):
            indexes.prime_image_list("v2.15.4", op)


class Reports(unittest.TestCase):
    def test_files_html_self_contained_and_merge(self):
        out = tempfile.mkdtemp()
        snap = collect(FakeSource(community_estate()), "rancher")
        res = build_result(snap, evaluate(snap, [], PRIME_VERSIONS, COMMUNITY_VERSIONS), [], "paris")
        write_all(res, out)
        self.assertEqual(sorted(os.listdir(out)), ["findings.csv", "images.csv", "report.html", "report.json"])
        page = read(os.path.join(out, "report.html"))
        self.assertNotIn("<link", page)
        self.assertNotIn(" src=", page)
        self.assertIn("critical finding", page)
        snap2 = collect(FakeSource(PRIME_ESTATE), "rancher")
        res2 = build_result(snap2, evaluate(snap2, [], PRIME_VERSIONS, None), [], "lyon")
        m = merge([res, res2])
        self.assertEqual({r["rancher"] for r in m["results"]}, {"paris", "lyon"})
        self.assertIn("paris / local", render_html(m))
        with self.assertRaises(ValueError):
            merge([res, res])

    def test_html_escapes_cluster_data(self):
        snap = collect(FakeSource(PRIME_ESTATE), "rancher")
        snap["clusters"][1]["name"] = "<script>alert(1)</script>"
        page = render_html(build_result(snap, evaluate(snap, [], None, None), [], ""))
        self.assertNotIn("<script>alert", page)


class Cli(unittest.TestCase):
    def test_snapshot_round_trip_and_exit_codes(self):
        d = tempfile.mkdtemp()
        snap = collect(FakeSource(community_estate()), "rancher")
        sp, idx = os.path.join(d, "snap.json"), os.path.join(d, "index.yaml")
        write(sp, json.dumps(snap))
        write(idx, "entries:\n  rancher:\n  - version: 2.15.3\n")
        rc = cli.main(["audit", "--snapshot", sp, "--prime-index", idx, "--out", os.path.join(d, "r")])
        self.assertEqual(rc, 2)
        snap = collect(FakeSource(PRIME_ESTATE), "rancher")
        write(sp, json.dumps(snap))
        write(idx, "entries:\n  rancher:\n  - version: 2.15.3\n")
        self.assertEqual(cli.main(["audit", "--snapshot", sp, "--prime-index", idx, "--out", os.path.join(d, "r2")]), 0)
        self.assertEqual(cli.main(["merge", os.path.join(d, "r", "report.json"), os.path.join(d, "r", "report.json"),
                                   "--out", os.path.join(d, "m")]), 3)


if __name__ == "__main__":
    unittest.main()
