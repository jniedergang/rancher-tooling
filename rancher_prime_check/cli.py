"""Command line: audit (rancher API, kubeconfig or snapshot), merge."""
import argparse
import json
import os
import sys

from rancher_prime_check import __version__, indexes
from rancher_prime_check.collect import SNAPSHOT_FORMAT, collect
from rancher_prime_check.registry import RegistryClient
from rancher_prime_check.report import build_result, merge, write_all
from rancher_prime_check.rules import evaluate, verify_mirror
from rancher_prime_check.sources import KubectlSource, RancherApiSource, SourceError

EPILOG = """examples:
  rancher-prime-check audit --rancher-url https://rancher.example.com --token-file token.txt --out report
  rancher-prime-check audit --kubeconfig local.yaml --cluster-name local --out report-local
  rancher-prime-check audit --rancher-url ... --token-file ... --save-snapshot snap.json --offline --out r
  rancher-prime-check audit --snapshot snap.json --mirror harbor.example:5000 --out report
  rancher-prime-check audit --snapshot snap.json --verify-mirror harbor.example:5000 --release v2.15.4 --out r
  rancher-prime-check merge report-a/report.json report-b/report.json --out report-all
exit code: 0 no finding, 1 findings (no critical), 2 at least one critical finding, 3 usage or collection error
"""


def _token(args):
    if args.token_file:
        with open(args.token_file) as f:
            return f.read().strip()
    tok = os.environ.get("RANCHER_TOKEN")
    if not tok:
        raise SystemExit("a Rancher API token is required: --token-file FILE or RANCHER_TOKEN")
    return tok


def _versions(url_or_file, quiet):
    try:
        return indexes.versions(indexes.fetch(url_or_file).decode())
    except (OSError, ValueError) as err:
        if not quiet:
            print("warning: cannot read %s (%s)" % (url_or_file, type(err).__name__), file=sys.stderr)
        return None


def cmd_audit(args) -> int:
    if args.snapshot:
        with open(args.snapshot) as f:
            snap = json.load(f)
        if snap.get("format") != SNAPSHOT_FORMAT:
            raise SystemExit("unsupported snapshot format")
    else:
        if args.rancher_url:
            src, mode = RancherApiSource(args.rancher_url, _token(args), args.ca_file, args.insecure), "rancher"
        elif args.kubeconfig or args.context or os.environ.get("KUBECONFIG"):
            src, mode = KubectlSource(args.kubeconfig, args.context), "kubectl"
        else:
            raise SystemExit("choose a source: --rancher-url, --kubeconfig or --snapshot")
        print("collecting (%s mode)..." % mode, file=sys.stderr)
        snap = collect(src, mode, cluster_name=args.cluster_name, only=args.cluster or None)
        if args.save_snapshot:
            with open(args.save_snapshot, "w") as f:
                json.dump(snap, f, indent=1, sort_keys=True)
            print("snapshot written to %s" % args.save_snapshot, file=sys.stderr)

    prime = community = None
    if args.prime_index:
        prime = _versions(args.prime_index, False)
    elif not args.offline:
        prime = _versions(indexes.PRIME_INDEX, False)
        community = set()
        for u in indexes.COMMUNITY_INDEXES:
            community |= _versions(u, True) or set()

    mirror_results = None
    if args.verify_mirror:
        if args.image_list:
            with open(args.image_list) as f:
                images = indexes.parse_image_list(f.read())
        else:
            ver = args.release or (snap.get("rancher") or {}).get("version")
            if not ver:
                raise SystemExit("--verify-mirror needs --image-list or --release")
            images = indexes.prime_image_list(ver)
        if args.limit:
            images = images[:args.limit]
        print("verifying %d images in %s..." % (len(images), args.verify_mirror), file=sys.stderr)
        mirror_results = verify_mirror(RegistryClient(), args.verify_mirror, images, args.platform, args.jobs)

    reached = snap.get("rancher") or any(c.get("pod_images") is not None or c.get("node_images") is not None
                                         for c in snap.get("clusters", []))
    mirrors = list(args.mirror or []) + ([args.verify_mirror] if args.verify_mirror else [])
    results = evaluate(snap, mirrors, prime, community, mirror_results)
    result = build_result(snap, results, mirrors, args.label)
    write_all(result, args.out)
    rc = summarize(results, args.out)
    if snap.get("clusters") and not reached:
        print("error: no cluster data could be read (see 'Data that could not be collected' in the report)", file=sys.stderr)
        return 3
    return rc


def summarize(results, out) -> int:
    f = [r for r in results if r["status"] == "finding"]
    crit = [r for r in f if r["severity"] == "critical"]
    ne = sum(r["status"] == "not_evaluable" for r in results)
    print("%d checks: %d pass, %d findings (%d critical), %d not evaluable. Report: %s"
          % (len(results), sum(r["status"] == "pass" for r in results), len(f), len(crit), ne,
             os.path.join(out, "report.html")))
    return 2 if crit else (1 if f else 0)


def cmd_merge(args) -> int:
    loaded = []
    for p in args.reports:
        with open(p) as f:
            loaded.append(json.load(f))
    result = merge(loaded)
    write_all(result, args.out)
    return summarize(result["results"], args.out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="rancher-prime-check", epilog=EPILOG,
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 description="Read-only report: do your Rancher installations use SUSE Rancher Prime sources?")
    ap.add_argument("--version", action="version", version="rancher-prime-check " + __version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("audit", help="collect and evaluate")
    g = a.add_argument_group("source (one of)")
    g.add_argument("--rancher-url", help="Rancher URL; every cluster is read through the Rancher proxy")
    g.add_argument("--kubeconfig", help="kubeconfig of one cluster (kubectl get --raw)")
    g.add_argument("--snapshot", help="replay a snapshot written by --save-snapshot")
    a.add_argument("--token-file", help="file holding a Rancher API token (or env RANCHER_TOKEN)")
    a.add_argument("--ca-file", help="CA bundle for the Rancher URL")
    a.add_argument("--insecure", action="store_true", help="do not verify the Rancher certificate")
    a.add_argument("--context", help="kubeconfig context")
    a.add_argument("--cluster-name", default="local", help="name of the cluster in kubeconfig mode")
    a.add_argument("--cluster", action="append", help="only these downstream clusters (name or id, repeatable)")
    a.add_argument("--label", help="name of this Rancher installation in merged reports")
    a.add_argument("--mirror", action="append", help="approved private registry mirroring registry.rancher.com (repeatable)")
    a.add_argument("--offline", action="store_true", help="do not query the public chart indexes")
    a.add_argument("--prime-index", help="local copy (or URL) of the Prime chart index.yaml")
    a.add_argument("--save-snapshot", help="also write the collected data to this JSON file")
    a.add_argument("--verify-mirror", metavar="REGISTRY", help="compare this registry with registry.rancher.com")
    a.add_argument("--release", help="Prime release whose image list to verify, e.g. v2.15.4 (default: the running version)")
    a.add_argument("--image-list", help="image list to verify instead of downloading rancher-images.txt")
    a.add_argument("--platform", default="linux/amd64")
    a.add_argument("--limit", type=int, default=0, help="verify only the first N images")
    a.add_argument("--jobs", type=int, default=8, help="parallel registry requests for --verify-mirror")
    a.add_argument("--out", required=True, help="output directory")
    m = sub.add_parser("merge", help="combine several report.json")
    m.add_argument("reports", nargs="+")
    m.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    try:
        return cmd_audit(args) if args.cmd == "audit" else cmd_merge(args)
    except (SourceError, OSError, ValueError) as err:
        print("error: %s" % err, file=sys.stderr)
        return 3
