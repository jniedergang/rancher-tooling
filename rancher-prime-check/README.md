# rancher-prime-check

`rancher-prime-check` is a read-only command-line tool that tells you whether your Rancher
installations and the clusters they manage pull **SUSE Rancher Prime** builds, and whether they are
ready for the changes of Rancher 2.16.2 (patch builds only through SUSE Customer Center) and
Rancher 2.17 (registration with SUSE Customer Center, April 2027 target). It writes a
self-contained HTML report, plus JSON and CSV files for scripting.

Prime and Community images carry the same names (`rancher/rancher:v2.15.4`): only the registry
they come from tells them apart. The tool reads where every Rancher component, running pod and
cached node image comes from, compares the running version with the Prime chart repository, and
can prove that an air-gapped registry holds the Prime images and not Docker Hub copies.

![How it works: read-only collection, comparison with the Prime chart index and registry, report](docs/images/how-it-works.svg)

![Report summary: verdict, counters and the Rancher server](docs/images/report-summary.png)

*Screenshots from a real run on a fresh Rancher Prime v2.15.4: even with the Prime image, an empty
`system-default-registry` made CoreDNS come from Docker Hub.*

## Quickstart

1. **Download** `rancher-prime-check.pyz` from the
   [latest release](https://github.com/jniedergang/rancher-tooling/releases/latest). You only need
   Python 3.9 or later.
2. **Create a read-only API token.** In Rancher, use a user with the **Read-only** global role, open
   *Account & API Keys*, create a key, and save it to a file:
   ```bash
   echo -n 'token-xxxxx:yyyy' > token.txt
   ```
3. **Run the audit:**
   ```bash
   python3 rancher-prime-check.pyz audit --rancher-url https://rancher.example.com \
     --token-file token.txt --out report
   ```
4. **Open `report/report.html`** in a browser. Fix the findings, starting with the critical ones,
   then run the audit again. The exit code is `0` when there is no finding at all.

Air-gapped? Add `--offline --mirror <your registry>`; see [Air-gapped installations](#air-gapped-installations).

## What it does, and what it never does

It reads through the Kubernetes API only: every request is an HTTP `GET` (Rancher API mode) or a
`kubectl get --raw` (kubeconfig mode); any other verb is refused by the code. It never changes
anything, never reads secrets or configmaps, and keeps only image names and the few fields the
rules need: no pod specification, no environment variable, no credential.

## Requirements

**Python 3.9+**, nothing to install with pip. `kubectl` only for kubeconfig mode. Download the
single file `rancher-prime-check.pyz` and run it with `python3 rancher-prime-check.pyz ...`, or
`pip install .` to get the `rancher-prime-check` command.

## Audit through Rancher (recommended)

One API token of a Rancher user with the **Read-only** global role reaches the local cluster and
every downstream cluster through the Rancher proxy:

```bash
echo -n 'token-xxxxx:yyyy' > token.txt          # Rancher UI > Account & API Keys
python3 rancher-prime-check.pyz audit --rancher-url https://rancher.example.com \
  --token-file token.txt --label paris --out report-paris
```

Add `--ca-file ca.pem` for a private CA, `--cluster NAME` (repeatable) to limit the downstream
clusters, `--mirror registry.example.local:5000` (repeatable) to declare your approved mirror of
`registry.rancher.com`.

## Audit with a kubeconfig

```bash
kubectl apply -f examples/rbac-readonly.yaml    # optional: a dedicated read-only account
python3 rancher-prime-check.pyz audit --kubeconfig local.yaml --cluster-name local --label paris --out report-local
python3 rancher-prime-check.pyz audit --kubeconfig prod.yaml --cluster-name prod --label paris-prod --out report-prod
python3 rancher-prime-check.pyz merge report-local/report.json report-prod/report.json --out report-all
```

On the cluster running Rancher, the Rancher checks run as well; on other clusters, only the image
checks.

## Air-gapped installations

Collect inside the air gap, analyse anywhere:

```bash
# inside: no Internet needed
python3 rancher-prime-check.pyz audit --rancher-url https://rancher.internal --token-file token.txt \
  --offline --mirror registry.internal:5000 --save-snapshot snap.json --out report
# outside (or inside, with a copy of the Prime chart index: --prime-index index.yaml)
python3 rancher-prime-check.pyz audit --snapshot snap.json --mirror registry.internal:5000 --out report
```

The snapshot is a small JSON file of image names and settings, safe to carry across.

Prove that the private registry holds the Prime images, from the bastion that fills it:

```bash
docker login registry.rancher.com               # SCC credentials; read from ~/.docker/config.json
python3 rancher-prime-check.pyz audit --snapshot snap.json \
  --verify-mirror registry.internal:5000 --release v2.15.4 --out report
```

The Prime image list (`rancher-images.txt`) is downloaded from `prime.ribs.rancher.io` and checked
against the published `sha256sum.txt` (or given with `--image-list`). For each image the image ID
(configuration digest) in your registry is compared with `registry.rancher.com`; it survives a
re-push, so registries filled with `docker push` compare correctly. A differing image is also
compared with Docker Hub, to name a Community copy. Credentials are read from
`~/.docker/config.json` or `$XDG_RUNTIME_DIR/containers/auth.json` and never printed.

## Checks

| Id | Severity | Finding when |
|---|---|---|
| RANCHER-IMAGE | critical | the Rancher server image is not from `registry.rancher.com` or an approved mirror |
| SYSTEM-DEFAULT-REGISTRY | critical | the global `system-default-registry` is empty or not Prime / mirror |
| CLUSTER-REGISTRY | critical | a provisioned cluster overrides it with another registry |
| PODS-COMMUNITY | critical | running Rancher images (`rancher/...`) come from Docker Hub |
| MIRROR-CONTENT | critical | a Prime image is missing from the mirror or differs from Prime |
| RANCHER-VERSION-PRIME | warning | the running version is not published in the Prime chart repository |
| SCC-REGISTRATION | warning | Rancher is not registered with SUSE Customer Center |
| CLUSTER-SCC-CREDENTIALS | warning | a cluster pulls from `registry.rancher.com` without credentials (needed from 2.16.2) |
| NODES-COMMUNITY | warning | nodes hold Rancher images named `docker.io/rancher/...` |
| RANCHER-PATCH | info | a newer Prime patch exists for the running minor |

Each check is **pass**, **finding** or **not evaluable** (data missing: never counted as a pass).
An unknown registry is a finding until you declare it with `--mirror`.

Exit code: `0` no finding, `1` findings without critical, `2` at least one critical finding,
`3` usage error or no data readable.

## What the report looks like

Every check, sorted by status and severity, with why it matters and how to fix it:

![Checks: findings first, then not evaluable, then passed checks](docs/images/report-checks.png)

A finding lists the affected images:

![An expanded finding: Rancher images pulled from Docker Hub](docs/images/report-finding.png)

Mirror verification of the 199 images of Prime v2.15.4, here against Docker Hub used as a mirror
filled from the wrong source: 21 Prime-only images are missing and 23 are different builds.

![Mirror verification finding with missing and Community images](docs/images/report-mirror.png)

Every running and cached image with its registry and class:

![Image table by cluster, source, class and registry](docs/images/report-images.png)

## Outputs

`report.html` (one file, no external script, stylesheet, font or image), `report.json` (input of
`merge`), `findings.csv`, `images.csv` (cluster, pod or node, registry, class, image, count).

## Limits

- A single-node Docker install of Rancher has no deployment to read: check the container image
  with `docker ps`.
- `registries.yaml` of nodes that Rancher did not provision is out of reach of the Kubernetes API;
  run `check-node-registry.sh` from the customer guide on those nodes.
- Helm release secrets are never read: the chart repository of a release is inferred from the
  version, not read.

## Development

```bash
python3 -m unittest discover -s tests -t .     # deterministic, no cluster, no network
scripts/build-pyz.sh                            # dist/rancher-prime-check.pyz
```

Design: `docs/design/2026-12-01-design.md`.
