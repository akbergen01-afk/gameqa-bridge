from __future__ import annotations
import argparse
import sys
from pathlib import Path

from . import __version__
from .core import InputError, build_report, read_reports
from .report import write_reports


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="gameqa", description="Normalize test reports and detect release regressions, offline.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--current", action="append", required=True, metavar="ENGINE=FILE", help="repeatable: unity, godot, junit or roblox")
    parser.add_argument("--baseline", action="append", metavar="ENGINE=FILE", help="optional previous passing/known build reports; use same engine labels")
    parser.add_argument("--out", type=Path, required=True, help="directory for report.html and report.json")
    parser.add_argument("--force", action="store_true", help="explicitly permit replacement of existing report files")
    args = parser.parse_args(argv)
    try:
        current = read_reports(args.current)
        baseline = read_reports(args.baseline) if args.baseline is not None else None
        report = build_report(current, baseline)
        write_reports(report, args.out, args.force)
    except (InputError, OSError, UnicodeError) as exc:
        print(f"gameqa: {exc}", file=sys.stderr)
        return 2
    c, d = report["current_counts"], report["change_counts"]
    result = "PASS" if report["gate"]["passed"] else "FAIL"
    print(f"Gate {result} | {c['total']} tests | {c['passed']} passed, {c['failed']} failed, {c['error']} errors, {c['skipped']} skipped")
    if baseline is not None:
        print(f"Baseline: {d['regression']} regressions, {d['new_failure']} new failures, {d['missing']} missing, {d['improved']} improved")
    print(f"Reports: {args.out / 'report.html'} / {args.out / 'report.json'}")
    return 0 if report["gate"]["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
