#!/bin/sh
# Build dist/rancher-prime-check.pyz (standard library zipapp). Needs only Python 3.9+ at run
# time, plus kubectl for --kubeconfig mode.
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
stage=$(mktemp -d); trap 'rm -rf "$stage"' EXIT
cp -r "$root/rancher_prime_check" "$stage/rancher_prime_check"
find "$stage" -name '__pycache__' -type d -exec rm -rf {} +
printf 'from rancher_prime_check.cli import main\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n' > "$stage/__main__.py"
mkdir -p "$root/dist"
python3 -m zipapp "$stage" -o "$root/dist/rancher-prime-check.pyz" -p "/usr/bin/env python3"
echo "built $root/dist/rancher-prime-check.pyz"
