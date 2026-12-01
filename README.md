# rancher-tooling

Read-only tools for SUSE Rancher Prime customers.

## rancher-prime-check

From Rancher 2.16.2, the patch builds of a Rancher minor version are delivered only to SUSE Rancher
Prime subscribers, through SUSE Customer Center; registration with SUSE Customer Center is planned
to become mandatory with Rancher 2.17. Prime and Community images carry the same names: only the
registry tells them apart.

[`rancher-prime-check`](rancher-prime-check/) is a single Python file (3.9+, no dependency) that
reads your Rancher and every cluster it manages, connected or air-gapped, and writes a report
proving that they pull SUSE Rancher Prime builds, and that they are ready for 2.16.2 and 2.17.

![How it works](rancher-prime-check/docs/images/how-it-works.svg)

![Report summary](rancher-prime-check/docs/images/report-summary.png)

```bash
python3 rancher-prime-check.pyz audit --rancher-url https://rancher.example.com \
  --token-file token.txt --label paris --out report-paris
```

See [rancher-prime-check/README.md](rancher-prime-check/README.md) for kubeconfig and air-gapped
use, mirror verification and the list of checks. Download the `.pyz` from the
[releases](https://github.com/jniedergang/rancher-tooling/releases).

License: Apache-2.0.
