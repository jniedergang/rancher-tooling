"""Report files: report.json (input of merge), findings.csv, images.csv, and a self-contained
report.html (no external script, stylesheet, font or image; readable with scripts disabled)."""
import csv
import html
import json
import os
import re
from collections import Counter

from rancher_prime_check import __version__
from rancher_prime_check.registry import classify, registry_of
from rancher_prime_check.rules import RULES

ORDER = {"critical": 0, "warning": 1, "info": 2}
STATUS_ORDER = {"finding": 0, "not_evaluable": 1, "pass": 2}
CODE_RE = re.compile(r"`([^`]+)`")

CSS = """
:root{--pine:#0c322c;--jungle:#30ba78;--jdark:#2a7e5a;--persimmon:#fe7c3f;--fog:#efefef;--mint:#90ebcd;--line:#dcdfdd;--ink:#1d2422}
*{box-sizing:border-box}
body{font-family:"SUSE",system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;color:var(--ink);background:#fff;line-height:1.5}
header{background:var(--pine);color:#fff;padding:1.6rem 2rem 1.2rem;border-bottom:6px solid var(--jungle)}
header h1{margin:0 0 .3rem;font-weight:600;font-size:1.7rem} header .meta{color:var(--mint);font-size:.9rem}
main{padding:1rem 2rem 2.5rem;max-width:1200px}
h2{color:var(--pine);border-left:6px solid var(--jungle);padding-left:.6rem;margin-top:2rem}
.kpis{display:flex;gap:1rem;margin:1rem 0;flex-wrap:wrap}
.kpi{background:var(--fog);padding:.8rem 1.2rem;border-radius:8px;min-width:9rem}
.kpi b{display:block;font-size:1.9rem;color:var(--pine);line-height:1.1}
.kpi.bad b{color:#c2410c} .kpi.ok b{color:var(--jdark)}
.verdict{border-radius:10px;padding:1rem 1.2rem;margin:1rem 0;font-size:1.05rem}
.verdict.ok{background:#eaf8f1;border-left:6px solid var(--jungle)} .verdict.bad{background:#fff2ea;border-left:6px solid var(--persimmon)}
table{border-collapse:collapse;width:100%;margin:.5rem 0 1.5rem;font-size:.88rem}
th,td{border-bottom:1px solid var(--line);padding:.4rem .55rem;text-align:left;vertical-align:top}
th{background:var(--pine);color:#fff;font-weight:600}
tr:nth-child(even) td{background:#f7f8f8}
.sev,.st{display:inline-block;padding:0 .45rem;border-radius:3px;font-size:.78rem;font-weight:600;white-space:nowrap}
.critical{color:#fff;background:#c2410c}.warning{color:var(--pine);background:#ffd8c2}.info{color:#fff;background:#2453ff}
.finding{color:#fff;background:#c2410c}.pass{color:#fff;background:var(--jdark)}.not_evaluable{color:var(--pine);background:#e2e6e4}
details{margin:.5rem 0;border:1px solid var(--line);border-left:4px solid var(--jungle);border-radius:5px;padding:.5rem .9rem}
details.has-finding{border-left-color:var(--persimmon)}
summary{cursor:pointer;font-weight:600} code{background:var(--fog);padding:0 .25rem;border-radius:3px;font-size:.88em}
ul.items{max-height:16rem;overflow:auto;margin:.3rem 0;font-family:ui-monospace,monospace;font-size:.82rem}
.scroll{overflow-x:auto} .muted{color:#5d6b66;font-size:.88rem}
input{padding:.4rem;width:22rem;max-width:100%;margin:.5rem 0;border:1px solid var(--pine);border-radius:4px}
footer{color:#5d6b66;font-size:.8rem;padding:1rem 2rem;border-top:1px solid var(--line)}
"""
FILTER_JS = """
(function(){var t=document.getElementById('images');if(!t){return;}
var q=document.createElement('input');q.placeholder='Filter images';q.setAttribute('aria-label','Filter images');
var w=t.parentNode;w.parentNode.insertBefore(q,w);
q.addEventListener('input',function(){var v=q.value.toLowerCase();
t.querySelectorAll('tbody tr').forEach(function(r){r.style.display=r.textContent.toLowerCase().indexOf(v)>=0?'':'none';});});})();
"""


def e(x) -> str:
    return html.escape(str(x))


def md(text) -> str:
    return CODE_RE.sub(lambda m: "<code>%s</code>" % m.group(1), e(text))


def link(u) -> str:
    t = str(u)
    return "<a href='%s'>%s</a>" % (e(t), e(t)) if t.startswith(("https://", "http://")) else e(t)


def image_rows(snaps, mirrors):
    rows = []
    for snap in snaps:
        for c in snap.get("clusters", []):
            for src, key, cnt in (("pod", "pod_images", "count"), ("node", "node_images", "nodes")):
                agg = Counter()
                for it in c.get(key) or []:
                    agg[it["image"]] += it.get(cnt, 1)
                for img, n in sorted(agg.items()):
                    reg = registry_of(img)
                    rows.append({"rancher": snap.get("label", ""), "cluster": c["name"], "source": src,
                                 "registry": reg, "class": classify(reg, mirrors), "image": img, "count": n})
    return rows


def build_result(snap, results, mirrors, label=None):
    return {"tool": "rancher-prime-check", "tool_version": __version__, "label": label or "",
            "mirrors": list(mirrors), "snapshot": snap, "results": results}


def write_all(result: dict, out: str) -> None:
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "report.json"), "w") as f:
        json.dump(result, f, indent=1, sort_keys=True)
    results = result["results"]
    with open(os.path.join(out, "findings.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rancher", "rule", "severity", "status", "cluster", "detail", "items"])
        for r in sorted(results, key=lambda r: (STATUS_ORDER[r["status"]], ORDER[r["severity"]], r["rule"])):
            w.writerow([r.get("rancher", result.get("label", "")), r["rule"], r["severity"], r["status"],
                        r["cluster"], r["detail"], " ".join(r["items"])])
    snaps = result.get("snapshots") or [dict(result["snapshot"], label=result.get("label", ""))]
    with open(os.path.join(out, "images.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rancher", "cluster", "source", "registry", "class", "image", "count"])
        for row in image_rows(snaps, result.get("mirrors", [])):
            w.writerow([row[k] for k in ("rancher", "cluster", "source", "registry", "class", "image", "count")])
    with open(os.path.join(out, "report.html"), "w") as f:
        f.write(render_html(result))


def render_html(result: dict) -> str:
    results = result["results"]
    snaps = result.get("snapshots") or [dict(result["snapshot"], label=result.get("label", ""))]
    mirrors = result.get("mirrors", [])
    findings = [r for r in results if r["status"] == "finding"]
    crit = [r for r in findings if r["severity"] == "critical"]
    clusters = sum(len(s.get("clusters", [])) for s in snaps)
    rows = image_rows(snaps, mirrors)
    pod_rows = [r for r in rows if r["source"] == "pod"]
    cls = Counter(r["class"] for r in pod_rows)
    title = "Rancher Prime source report"
    meta = "Generated by rancher-prime-check %s. Collected %s." % (
        e(result.get("tool_version")), ", ".join(e("%s %s" % (s.get("label") or "", s.get("collected_at", ""))).strip() for s in snaps))
    p = ["<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>",
         "<title>%s</title><style>%s</style></head><body>" % (title, CSS),
         "<header><h1>%s</h1><div class='meta'>%s</div></header><main>" % (title, meta)]
    if crit:
        p.append("<div class='verdict bad'><b>%d critical finding(s).</b> Part of this estate does not pull SUSE Rancher Prime builds, "
                 "or cannot be proven to. See the findings below.</div>" % len(crit))
    elif findings:
        p.append("<div class='verdict bad'><b>No critical finding, %d to review.</b> The sources look right; some readiness items remain.</div>" % len(findings))
    else:
        p.append("<div class='verdict ok'><b>Every evaluated check passes.</b> Checks marked not evaluable could not be run with the data available.</div>")
    p.append("<div class='kpis'>")
    for label, val, kind in (("Rancher servers", sum(1 for s in snaps if s.get("rancher")), ""), ("Clusters", clusters, ""),
                             ("Critical findings", len(crit), "bad" if crit else "ok"),
                             ("All findings", len(findings), "bad" if findings else "ok"),
                             ("Running images from Prime or mirror", cls["prime"] + cls["mirror"], ""),
                             ("Running images from Docker Hub", cls["community"], "bad" if cls["community"] else "ok")):
        p.append("<div class='kpi %s'><b>%s</b>%s</div>" % (kind, val, e(label)))
    p.append("</div>")

    for s in snaps:
        rch = s.get("rancher")
        if not rch:
            continue
        reg = rch.get("registration")
        p.append("<h2>Rancher server%s</h2><table><tbody>" % (" " + e(s["label"]) if s.get("label") else ""))
        for k, v in (("Image", rch.get("image") or ("not visible: single-node Docker install" if rch.get("install") == "docker" else None)), ("Version", rch.get("version")),
                     ("system-default-registry", rch.get("system_default_registry") if rch.get("system_default_registry") is not None else "not readable"),
                     ("SCC registration", "API absent" if reg is None else (", ".join("%s%s" % ("active" if r["active"] else "inactive", " (%s)" % r["mode"] if r.get("mode") else "") for r in reg["registrations"]) or "none")),
                     ("Provisioned clusters", len(rch.get("provisioned_clusters") or []))):
            p.append("<tr><th style='width:14rem'>%s</th><td>%s</td></tr>" % (e(k), e(v if v not in (None, "") else "empty")))
        p.append("</tbody></table>")

    p.append("<h2>Checks</h2><p class='muted'>Each check lands in one of three states: <span class='st pass'>pass</span>, "
             "<span class='st finding'>finding</span> or <span class='st not_evaluable'>not evaluable</span> (data missing: never counted as a pass).</p>")
    by_rule = {}
    for r in results:
        by_rule.setdefault(r["rule"], []).append(r)
    for rule in sorted(by_rule, key=lambda k: (min(STATUS_ORDER[r["status"]] for r in by_rule[k]), ORDER[RULES[k]["severity"]], k)):
        rs = sorted(by_rule[rule], key=lambda r: (STATUS_ORDER[r["status"]], r.get("rancher", ""), r["cluster"]))
        meta_r = RULES[rule]
        n_find = sum(r["status"] == "finding" for r in rs)
        n_ne = sum(r["status"] == "not_evaluable" for r in rs)
        state = "%d finding(s)" % n_find if n_find else ("not evaluable" if n_ne == len(rs) else "no finding")
        p.append("<details%s%s><summary><span class='sev %s'>%s</span> %s <span class='muted'>(%s: %s)</span></summary>" % (
            " open" if n_find else "", " class='has-finding'" if n_find else "", meta_r["severity"], meta_r["severity"],
            e(meta_r["title"]), e(rule), state))
        p.append("<p><b>Why it matters.</b> %s</p><p><b>How to fix.</b> %s</p>" % (md(meta_r["why"]), md(meta_r["fix"])))
        p.append("<div class='scroll'><table><thead><tr><th>Status</th><th>Scope</th><th>Detail</th></tr></thead><tbody>")
        for r in rs:
            scope = (r.get("rancher") + " / " if r.get("rancher") else "") + r["cluster"]
            items = ""
            if r["items"]:
                items = "<ul class='items'>%s</ul>" % "".join("<li>%s</li>" % e(i) for i in r["items"][:300])
                if len(r["items"]) > 300:
                    items += "<p class='muted'>... %d more in findings.csv</p>" % (len(r["items"]) - 300)
            p.append("<tr><td><span class='st %s'>%s</span></td><td>%s</td><td>%s%s</td></tr>" % (
                r["status"], r["status"].replace("_", " "), e(scope), e(r["detail"]), items))
        p.append("</tbody></table></div><p class='muted'>References: %s</p></details>" % ", ".join(link(u) for u in meta_r["refs"]))

    errs = [(s.get("label", ""), c["name"], x) for s in snaps for c in s.get("clusters", []) for x in c.get("errors", [])]
    errs += [(s.get("label", ""), "rancher", x) for s in snaps for x in s.get("errors", [])]
    if errs:
        p.append("<h2>Data that could not be collected</h2><table><thead><tr><th>Scope</th><th>What</th><th>Error</th></tr></thead><tbody>")
        for lab, cl, x in errs:
            p.append("<tr><td>%s</td><td>%s</td><td>%s</td></tr>" % (e((lab + " / " if lab else "") + cl), e(x["what"]), e(x["error"])))
        p.append("</tbody></table>")

    p.append("<h2>Images</h2><p class='muted'>Running images (pods) and images cached on nodes, by registry. "
             "Class <b>prime</b> = registry.rancher.com, <b>mirror</b> = declared with --mirror, <b>community</b> = Docker Hub, "
             "<b>other</b> = third-party registries (not judged).</p>")
    p.append("<div class='scroll'><table id='images'><thead><tr><th>Cluster</th><th>Source</th><th>Class</th><th>Registry</th><th>Image</th><th>Count</th></tr></thead><tbody>")
    for r in sorted(rows, key=lambda r: ({"community": 0, "other": 1, "mirror": 2, "prime": 3}[r["class"]], r["cluster"], r["image"])):
        p.append("<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td><code>%s</code></td><td>%d</td></tr>" % (
            e((r["rancher"] + " / " if r["rancher"] else "") + r["cluster"]), r["source"], r["class"], e(r["registry"]), e(r["image"]), r["count"]))
    p.append("</tbody></table></div></main>")
    p.append("<footer>rancher-prime-check is read-only: it changed nothing on your clusters and read no secret. "
             "Product announcements from SUSE take precedence over this report.</footer>")
    p.append("<script>%s</script></body></html>" % FILTER_JS)
    return "".join(p)


def merge(results: list) -> dict:
    labels = [r.get("label") or r["snapshot"].get("clusters", [{}])[0].get("name", "rancher") for r in results]
    if len(set(labels)) != len(labels):
        raise ValueError("labels must be unique across merged reports (use --label at audit time): %s" % labels)
    merged = {"tool": "rancher-prime-check", "tool_version": __version__, "label": "",
              "mirrors": sorted({m for r in results for m in r.get("mirrors", [])}),
              "snapshots": [], "results": [], "snapshot": {"clusters": []}}
    for lab, r in zip(labels, results):
        merged["snapshots"].append(dict(r["snapshot"], label=lab))
        merged["results"] += [dict(x, rancher=lab) for x in r["results"]]
    return merged
