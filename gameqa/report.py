from __future__ import annotations

import html
import json
import os
import tempfile
from pathlib import Path


def escape(value: object) -> str:
    return html.escape(str(value), quote=True)


def render_html(report: dict) -> str:
    counts = report["current_counts"]
    changes = report["change_counts"]
    gate = report["gate"]
    cards = "".join(f'<div class="card"><span>{escape(k.title())}</span><strong>{v}</strong></div>'
                    for k, v in counts.items())
    labels = {"new_failure": "New failures", "regression": "Regressions", "missing": "Missing",
              "improved": "Improved", "added": "Added", "unchanged": "Unchanged",
              "changed": "Other changes", "not_compared": "Not compared"}
    change_cards = "".join(f'<div class="card"><span>{escape(labels[k])}</span><strong>{v}</strong></div>'
                           for k, v in changes.items() if k != "not_compared")
    rows = []
    priority = {"regression": 0, "new_failure": 1, "missing": 2, "changed": 4,
                "improved": 5, "added": 6, "unchanged": 7, "not_compared": 7}
    def order(row: dict):
        new = row["current"]
        rank = priority[row["change"]]
        if new and new["status"] in {"failed", "error"}:
            rank = min(rank, 3)
        return rank, row["engine"], row["test_id"]
    for row in sorted(report["tests"], key=order):
        current, old = row["current"], row["baseline"]
        status = current["status"] if current else "missing"
        prior = old["status"] if old else "—"
        dur = current["duration_s"] if current else None
        dur_text = "—" if dur is None else f"{dur:.3f} s"
        detail = (current or old or {}).get("message", "")
        rows.append(f'<tr><td>{escape(row["engine"].title())}</td><td class="ident">{escape(row["test_id"])}</td>'
                    f'<td><span class="badge {escape(status)}">{escape(status)}</span></td><td>{escape(prior)}</td>'
                    f'<td class="change">{escape(labels[row["change"]])}</td><td class="duration">{escape(dur_text)}</td>'
                    f'<td class="detail">{escape(detail)}</td></tr>')
    reasons = ", ".join(x.replace("_", " ") for x in gate["reasons"]) or "All configured checks passed"
    compare = ('<section><h2>Baseline comparison</h2><div class="cards">' + change_cards + '</div></section>'
               if report["baseline_counts"] is not None else '<section><p>No baseline supplied; change comparison omitted.</p></section>')
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>GameQA report</title><style>
:root{color-scheme:dark;font:16px/1.5 system-ui,-apple-system,sans-serif;background:#101726;color:#e4eaf6}
*{box-sizing:border-box}body{margin:0}.wrap{max-width:1440px;margin:auto;padding:36px clamp(16px,4vw,52px)}
h1{font-size:clamp(30px,5vw,46px);letter-spacing:-.04em;line-height:1.02;margin:6px 0 12px}h2{font-size:20px;margin:0 0 16px}
.eyebrow{font-size:12px;letter-spacing:.14em;color:#8fc9ff;font-weight:700}p{color:#aab6ca;margin:0 0 14px}
header{display:flex;flex-wrap:wrap;gap:18px;align-items:center;justify-content:space-between;border-bottom:1px solid #334159;padding-bottom:25px}
.gate{border:1px solid;padding:15px 22px;border-radius:12px;max-width:420px}.gate strong{font-size:17px;display:block}.gate p{margin:3px 0 0;font-size:13px}
.gate.pass{background:#16362d;border-color:#60ba8e}.gate.fail{background:#3a222b;border-color:#ef9198}
section{margin:28px 0}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(125px,1fr));gap:10px}
.card{background:#1a263a;border:1px solid #334159;border-radius:10px;padding:12px;min-height:92px}
.card span{color:#c2cde0;display:block;font-size:12px}.card strong{display:block;font-size:31px;line-height:1.35;font-variant-numeric:tabular-nums}
.table-wrap{overflow:auto;border:1px solid #334159;border-radius:10px}table{width:100%;border-collapse:collapse;text-align:left;font-size:13px;min-width:840px}
th{background:#243249;color:#c9d8ef;position:sticky;top:0;font-weight:650}th,td{border-bottom:1px solid #334159;padding:10px 12px;vertical-align:top}
tbody tr:nth-child(even){background:#172234}tbody tr:hover{background:#21314b}.ident,.detail{overflow-wrap:anywhere;white-space:pre-wrap}.ident{max-width:310px}.detail{max-width:300px;color:#c5ccda}
.badge{font-size:12px;border-radius:5px;border:1px solid;padding:3px 7px;white-space:nowrap}.passed{color:#84ebaf}.failed,.error,.missing{color:#ffaaaa}.skipped{color:#efcc7b}
.duration{white-space:nowrap;font-variant-numeric:tabular-nums}.foot{font-size:12px;color:#aab6ca}
</style></head><body><main class="wrap">
<header><div><div class="eyebrow">GAME QA / LOCAL FIRST</div><h1>Release test report</h1><p>Cross-engine test evidence · no telemetry · no executable imports</p></div>""" + (
        '<div class="gate pass"><strong>Gate: PASS</strong><p>' if gate["passed"] else '<div class="gate fail"><strong>Gate: FAIL</strong><p>'
    ) + escape(reasons) + "</p></div></header><section><h2>Current test results</h2><div class=\"cards\">" + cards + (
        "</div></section>" + compare + '<section><h2>Test details</h2><div class="table-wrap"><table><thead><tr>'
        '<th>Engine</th><th>Test ID</th><th>Current</th><th>Baseline</th><th>Change</th><th>Duration</th><th>Message</th>'
        '</tr></thead><tbody>' + "".join(rows) + '</tbody></table></div></section>'
        '<p class="foot">Generated from supplied report data, not a gameplay recording. Imported messages may contain private details; review before sharing.</p>'
        "</main></body></html>\n"
    )


def atomic_write(path: Path, content: str) -> None:
    # Same-directory temporary file means os.replace is atomic on the target volume.
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(content)
        os.replace(tmp, path)
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()


def write_reports(report: dict, out: Path, force: bool) -> None:
    out.mkdir(parents=True, exist_ok=True)
    targets = [out / "report.json", out / "report.html"]
    # Refuse default overwrite; symlinks are never accepted as output file paths.
    if any(p.is_symlink() for p in targets):
        raise OSError("refusing to replace a symbolic-link output")
    if not force and any(p.exists() for p in targets):
        raise OSError("report already exists; use another --out directory or --force")
    payloads = [json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False) + "\n", render_html(report)]
    for path, content in zip(targets, payloads):
        atomic_write(path, content)
