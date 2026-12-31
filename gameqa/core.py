from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable
from xml.etree import ElementTree as ET

MAX_BYTES = 10 * 1024 * 1024
MAX_TESTS = 50_000
MAX_FIELD = 32_768
MAX_XML_DEPTH = 128
ENGINE_SET = frozenset({"unity", "godot", "roblox", "junit"})
STATUSES = frozenset({"passed", "failed", "error", "skipped"})
BAD = frozenset({"failed", "error"})


class InputError(ValueError):
    """Report cannot be safely normalized."""


@dataclass(frozen=True)
class TestResult:
    engine: str
    test_id: str
    status: str
    duration_s: float | None = None
    message: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return self.engine, self.test_id

    def to_dict(self) -> dict:
        return asdict(self)


def field(value: object, name: str, *, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise InputError(f"{name} must be text")
    if required:
        value = value.strip()
        if not value:
            raise InputError(f"{name} must not be empty")
    if len(value) > MAX_FIELD:
        raise InputError(f"{name} exceeds {MAX_FIELD} characters")
    if any((ord(c) < 32 and c not in "\t\r\n") or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise InputError(f"{name} contains forbidden Unicode characters")
    return value


def duration(value: object) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise InputError("duration_s must be a finite non-negative number")
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise InputError("duration_s must be a finite non-negative number") from exc
    if not math.isfinite(number) or number < 0:
        raise InputError("duration_s must be a finite non-negative number")
    return number


def read_bounded(path: Path) -> bytes:
    try:
        with path.open("rb") as file:
            raw = file.read(MAX_BYTES + 1)
    except OSError as exc:
        raise InputError(f"cannot read {path.name}: {exc.strerror or type(exc).__name__}") from exc
    if len(raw) > MAX_BYTES:
        raise InputError(f"input exceeds {MAX_BYTES} bytes")
    if not raw.strip():
        raise InputError("input is empty")
    return raw


def parse_xml(raw: bytes) -> ET.Element:
    # Decode first so UTF-16/32 cannot hide a DTD behind interleaved NULs.
    # Deliberately accept UTF-8 only, matching fixtures and common CI exporters.
    try:
        decoded = raw.decode("utf-8-sig")
    except UnicodeError as exc:
        raise InputError("XML must be UTF-8") from exc
    if "\0" in decoded or re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", decoded, re.I):
        raise InputError("DTDs, entities and NUL bytes are not supported")
    try:
        root = ET.fromstring(decoded)
    except ET.ParseError as exc:
        raise InputError(f"invalid XML: {exc}") from exc
    pending = [(root, 1)]
    while pending:
        element, depth = pending.pop()
        if depth > MAX_XML_DEPTH:
            raise InputError(f"XML nesting exceeds {MAX_XML_DEPTH} levels")
        pending.extend((ch, depth + 1) for ch in element)
    return root


def tag(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1]


def child(el: ET.Element, name: str) -> ET.Element | None:
    return next((n for n in el if tag(n) == name), None)


def text_of(el: ET.Element | None) -> str:
    if el is None:
        return ""
    return "".join(el.itertext()).strip()


NUNIT_STATUS = {
    "Passed": "passed", "Failed": "failed", "Inconclusive": "skipped",
    "Skipped": "skipped", "Warning": "skipped",
}
# Explicit result elements are never silently ignored inside metadata or markers.
RESULT_TAGS = frozenset({"test-run", "test-suite", "test-case", "testsuites", "testsuite",
                         "testcase", "failure", "error", "skipped", "reason"})
NUNIT_METADATA = frozenset({"command-line", "filter", "environment", "settings", "properties",
                            "output", "assertions", "attachments"})
JUNIT_METADATA = frozenset({"properties", "system-out", "system-err"})


def validate_metadata(el: ET.Element, context: str, *, failed_assertions_accounted: bool = False) -> None:
    """Validate that ignored metadata does not hide a test or outcome."""
    for item in el.iter():
        if item is not el and tag(item) in RESULT_TAGS:
            raise InputError(f"{context}: unaccounted <{tag(item)}> inside <{tag(el)}>")
        if (tag(item) == "assertion"
                and item.get("result", "").lower() in {"failed", "failure", "error"}
                and not failed_assertions_accounted):
            raise InputError(f"{context}: unaccounted failed assertion")


def declared_count(el: ET.Element, name: str, context: str) -> int | None:
    raw = el.get(name)
    if raw is None:
        return None
    if not re.fullmatch(r"[0-9]{1,12}", raw):
        raise InputError(f"{context}: invalid aggregate {name}={raw!r}")
    return int(raw)


def check_count(el: ET.Element, name: str, actual: int, context: str) -> None:
    claimed = declared_count(el, name, context)
    if claimed is not None and claimed != actual:
        raise InputError(f"{context}: aggregate {name}={claimed} conflicts with {actual} explicit test cases")


def context_name(el: ET.Element) -> str:
    return f"<{tag(el)}> " + (el.get("fullname") or el.get("name") or el.get("id") or "(unnamed)")[:200]


def validate_nunit_aggregate(el: ET.Element, counts: Counter[str], context: str, failures: list[ET.Element], reasons: list[ET.Element]) -> None:
    count = sum(counts.values())
    for field_name, raw_status in (("passed", "Passed"), ("failed", "Failed"),
                                   ("skipped", "Skipped"), ("inconclusive", "Inconclusive"),
                                   ("warnings", "Warning")):
        check_count(el, field_name, counts[raw_status], context)
    check_count(el, "total", count, context)
    discovered = declared_count(el, "testcasecount", context)
    if discovered is not None and discovered < count:
        raise InputError(f"{context}: testcasecount={discovered} smaller than {count} explicit test cases")
    raw_result = el.get("result")
    if raw_result is not None and raw_result not in NUNIT_STATUS:
        raise InputError(f"{context}: unknown NUnit aggregate result {raw_result!r}")
    if el.get("label") in {"Error", "Invalid", "Cancelled"} and raw_result != "Failed":
        raise InputError(f"{context}: unaccounted NUnit aggregate error label")
    if len(failures) > 1 or len(reasons) > 1:
        raise InputError(f"{context}: ambiguous NUnit aggregate marker")
    if raw_result == "Failed":
        # A site's Child aggregate failure reflects failed children. Own suite/run
        # setup/teardown failures are not extra leaf tests and cannot be silently
        # discarded by this leaf-only report format. Block rather than fabricate.
        if not counts["Failed"]:
            raise InputError(f"{context}: failed NUnit aggregate without a failed test-case (suite/run-level failure)")
        site = el.get("site")
        if (site is not None and site != "Child") or (failures and site != "Child"):
            raise InputError(f"{context}: independent/ambiguous NUnit suite/run failure; leaf-only comparison unsupported")
    elif failures:
        raise InputError(f"{context}: NUnit aggregate failure marker without Failed result")
    elif counts["Failed"] and raw_result is not None:
        raise InputError(f"{context}: NUnit aggregate {raw_result} contains failed test cases")
    if raw_result in {"Skipped", "Inconclusive"} and counts["Passed"]:
        raise InputError(f"{context}: NUnit aggregate {raw_result} contains passed test cases")
    if raw_result == "Skipped" and (counts["Inconclusive"] or counts["Warning"]):
        raise InputError(f"{context}: skipped NUnit aggregate has non-skipped test cases")
    if raw_result == "Passed" and reasons:
        raise InputError(f"{context}: passed NUnit aggregate carries a skip reason")
    if reasons and raw_result not in {"Skipped", "Inconclusive", "Warning", "Failed"}:
        raise InputError(f"{context}: unaccounted NUnit aggregate reason")


def parse_nunit(root: ET.Element, engine: str) -> Iterable[TestResult]:
    if tag(root) not in {"test-run", "test-suite"}:
        raise InputError("Unity expects NUnit 3 XML with test-run/test-suite root")
    results: list[TestResult] = []

    def visit(el: ET.Element) -> Counter[str]:
        kind = tag(el)
        context = context_name(el)
        failures: list[ET.Element] = []
        reasons: list[ET.Element] = []
        counts: Counter[str] = Counter()
        raw = el.get("result")
        for ch in el:
            ch_tag = tag(ch)
            if kind in {"test-run", "test-suite"} and ch_tag in {"test-suite", "test-case"}:
                counts.update(visit(ch))
            elif ch_tag == "failure":
                validate_metadata(ch, context, failed_assertions_accounted=(kind == "test-case" and raw == "Failed"))
                failures.append(ch)
            elif ch_tag == "reason":
                validate_metadata(ch, context)
                reasons.append(ch)
            elif ch_tag in NUNIT_METADATA:
                validate_metadata(ch, context, failed_assertions_accounted=(kind == "test-case" and raw == "Failed"))
            else:
                raise InputError(f"{context}: unsupported NUnit child <{ch_tag}>; result evidence cannot be ignored")
        if kind == "test-case":
            ident = field(el.get("fullname"), "NUnit test-case fullname", required=True)
            status = NUNIT_STATUS.get(raw or "")
            if status is None:
                raise InputError(f"unknown NUnit result for {ident}")
            if len(failures) > 1 or len(reasons) > 1:
                raise InputError(f"{context}: ambiguous NUnit test-case marker")
            if failures and raw != "Failed":
                raise InputError(f"{context}: contradictory NUnit {raw} result with failure marker")
            if el.get("label") in {"Error", "Invalid", "Cancelled"} and raw != "Failed":
                raise InputError(f"{context}: contradictory NUnit result with error label")
            if raw == "Passed" and (reasons or el.get("site") not in {None, "Test"}):
                raise InputError(f"{context}: passed NUnit test-case carries skip/failure evidence")
            if status == "failed" and el.get("label") in {"Error", "Invalid", "Cancelled"}:
                status = "error"
            failure = failures[0] if failures else None
            reason = reasons[0] if reasons else None
            message = text_of(child(failure, "message")) if failure is not None else ""
            if failure is not None and not message:
                message = text_of(failure)
            if not message and reason is not None:
                message = text_of(reason)
            results.append(TestResult(engine, ident, status, duration(el.get("duration")), field(message, "message")))
            if len(results) > MAX_TESTS:
                raise InputError(f"input exceeds {MAX_TESTS} tests")
            return Counter({raw: 1})
        validate_nunit_aggregate(el, counts, context, failures, reasons)
        return counts

    visit(root)
    return results


JUNIT_RESULT_ATTRIBUTE = {
    "passed": "passed", "pass": "passed", "success": "passed",
    "failed": "failed", "fail": "failed", "failure": "failed", "error": "error",
    "skipped": "skipped", "skip": "skipped", "ignored": "skipped",
    "disabled": "skipped", "suppressed": "skipped", "notrun": "skipped",
    "run": None, "completed": None,
}


def check_junit_case_attributes(el: ET.Element, status: str, context: str) -> None:
    for name in ("status", "result"):
        raw = el.get(name)
        if raw is None:
            continue
        key = raw.lower()
        if key not in JUNIT_RESULT_ATTRIBUTE:
            raise InputError(f"{context}: unsupported JUnit {name}={raw!r}")
        explicit = JUNIT_RESULT_ATTRIBUTE[key]
        if explicit is not None and explicit != status:
            raise InputError(f"{context}: JUnit {name}={raw!r} conflicts with explicit outcome marker")
    if any(name in el.attrib for name in ("tests", "failures", "errors", "skipped", "disabled")):
        raise InputError(f"{context}: aggregate counters on a JUnit testcase are unsupported")


def validate_junit_aggregate(el: ET.Element, counts: Counter[str], context: str) -> None:
    for name, actual in (("tests", sum(counts.values())), ("failures", counts["failed"]),
                         ("errors", counts["error"]), ("skipped", counts["skipped"])):
        check_count(el, name, actual, context)
    disabled = declared_count(el, "disabled", context)
    # Some exporters use disabled as a subset of skipped. Never let it
    # account for omitted nonpassing cases; explicit skipped markers required.
    if disabled is not None and disabled > counts["skipped"]:
        raise InputError(f"{context}: unaccounted JUnit disabled cases: {disabled} declared, {counts['skipped']} skipped")
    for name in ("status", "result"):
        raw = el.get(name)
        if raw is None:
            continue
        key = raw.lower()
        if key not in JUNIT_RESULT_ATTRIBUTE:
            raise InputError(f"{context}: unsupported JUnit aggregate {name}={raw!r}")
        explicit = JUNIT_RESULT_ATTRIBUTE[key]
        bad = counts["failed"] + counts["error"]
        if explicit in BAD and not bad:
            raise InputError(f"{context}: JUnit aggregate {name}={raw!r} has no explicit failing testcase")
        if explicit in {"passed", "skipped"} and bad:
            raise InputError(f"{context}: JUnit aggregate {name}={raw!r} contradicts failures")
        if explicit == "skipped" and counts["passed"]:
            raise InputError(f"{context}: JUnit skipped aggregate contains passed cases")


def parse_junit(root: ET.Element, engine: str) -> Iterable[TestResult]:
    if tag(root) not in {"testsuites", "testsuite"}:
        raise InputError(f"{engine} expects JUnit XML with testsuite/testsuites root")
    results: list[TestResult] = []

    def visit(el: ET.Element, suite: tuple[str, ...]) -> Counter[str]:
        kind = tag(el)
        context = context_name(el)
        counts: Counter[str] = Counter()
        markers: list[ET.Element] = []
        if kind == "testsuite":
            name = field(el.get("name"), "suite name")
            suite = (*suite, name) if name else suite
        for ch in el:
            ch_tag = tag(ch)
            allowed_children = {"testsuite", "testsuites"} if kind == "testsuites" else {"testsuite", "testsuites", "testcase"} if kind == "testsuite" else set()
            if ch_tag in allowed_children:
                counts.update(visit(ch, suite))
            elif ch_tag in {"failure", "error", "skipped"}:
                if kind != "testcase":
                    raise InputError(f"{context}: JUnit suite-level <{ch_tag}> cannot be represented as a testcase")
                validate_metadata(ch, context)
                markers.append(ch)
            elif ch_tag in JUNIT_METADATA:
                validate_metadata(ch, context)
            else:
                raise InputError(f"{context}: unsupported JUnit child <{ch_tag}>; result evidence cannot be ignored")
        if kind == "testcase":
            name = field(el.get("name"), "JUnit testcase name", required=True)
            cls = field(el.get("classname"), "classname")
            scope = cls or "/".join(suite)
            if not scope:
                raise InputError(f"JUnit testcase {name!r} has neither classname nor suite name")
            ident = field(f"{scope}::{name}", "test_id", required=True)
            if len(markers) > 1:
                raise InputError(f"ambiguous JUnit result for {ident}")
            status = "passed"
            message = ""
            if markers:
                marker = markers[0]
                status = {"failure": "failed", "error": "error", "skipped": "skipped"}[tag(marker)]
                message = field(marker.get("message") or text_of(marker), "message")
            check_junit_case_attributes(el, status, context)
            results.append(TestResult(engine, ident, status, duration(el.get("time")), message))
            if len(results) > MAX_TESTS:
                raise InputError(f"input exceeds {MAX_TESTS} tests")
            return Counter({status: 1})
        validate_junit_aggregate(el, counts, context)
        return counts

    visit(root, ())
    return results

def unique_pairs(pairs: list[tuple[str, object]]) -> dict:
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise InputError(f"duplicate JSON object key: {key}")
        obj[key] = value
    return obj


def reject_constant(value: str):
    raise InputError(f"non-finite JSON constant: {value}")


def parse_roblox(raw: bytes) -> Iterable[TestResult]:
    try:
        root = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_pairs, parse_constant=reject_constant)
    except InputError:
        raise
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise InputError("invalid Roblox adapter JSON") from exc
    if not isinstance(root, dict) or root.get("schema") != "gameqa.roblox.v1":
        raise InputError("Roblox adapter requires schema gameqa.roblox.v1")
    if set(root) != {"schema", "tests"}:
        raise InputError("Roblox adapter root accepts only schema and tests")
    tests = root["tests"]
    if not isinstance(tests, list):
        raise InputError("Roblox adapter tests must be a list")
    if len(tests) > MAX_TESTS:
        raise InputError(f"input exceeds {MAX_TESTS} tests")
    for obj in tests:
        if not isinstance(obj, dict) or not {"id", "status"} <= set(obj) or set(obj) - {"id", "status", "duration_s", "message"}:
            raise InputError("Roblox test requires id/status; optional duration_s/message")
        ident = field(obj["id"], "Roblox test id", required=True)
        status = obj["status"]
        if not isinstance(status, str) or status not in STATUSES:
            raise InputError(f"unknown Roblox adapter result for {ident}")
        raw_duration = obj.get("duration_s")
        if raw_duration is not None and (isinstance(raw_duration, bool) or not isinstance(raw_duration, (int, float))):
            raise InputError("Roblox duration_s must be a number or null")
        yield TestResult("roblox", ident, status, duration(raw_duration), field(obj.get("message"), "message"))


def index_tests(results: Iterable[TestResult]) -> dict[tuple[str, str], TestResult]:
    index: dict[tuple[str, str], TestResult] = {}
    for test in results:
        if test.key in index:
            raise InputError(f"duplicate test ID: {test.engine}:{test.test_id}")
        index[test.key] = test
        if len(index) > MAX_TESTS:
            raise InputError(f"input exceeds {MAX_TESTS} tests")
    if not index:
        raise InputError("report has zero supported test cases")
    return index


def read_report(engine: str, path: Path) -> dict[tuple[str, str], TestResult]:
    if engine not in ENGINE_SET:
        raise InputError(f"unknown engine: {engine}; use {', '.join(sorted(ENGINE_SET))}")
    try:
        raw = read_bounded(path)
        if engine == "roblox":
            results = parse_roblox(raw)
        else:
            root = parse_xml(raw)
            results = parse_nunit(root, engine) if engine == "unity" else parse_junit(root, engine)
        return index_tests(results)
    except InputError as exc:
        raise InputError(f"{engine} ({path.name}): {exc}") from exc


def read_reports(specs: list[str]) -> dict[tuple[str, str], TestResult]:
    combined = {}
    for spec in specs:
        engine, sep, filename = spec.partition("=")
        if not sep or not engine or not filename:
            raise InputError("input must be ENGINE=FILE")
        index = read_report(engine, Path(filename))
        dup = combined.keys() & index.keys()
        if dup:
            key = sorted(dup)[0]
            raise InputError(f"duplicate test ID across input files: {key[0]}:{key[1]}")
        combined.update(index)
        if len(combined) > MAX_TESTS:
            raise InputError(f"combined report exceeds {MAX_TESTS} tests")
    if not combined:
        raise InputError("at least one nonempty report is required")
    return combined


def count_status(index: dict) -> dict:
    return {"total": len(index), **{status: sum(t.status == status for t in index.values()) for status in sorted(STATUSES)}}


def build_report(current: dict, baseline: dict | None) -> dict:
    items = []
    for key in sorted(current.keys() | (baseline or {}).keys()):
        old = baseline.get(key) if baseline is not None else None
        now = current.get(key)
        if baseline is None:
            change = "not_compared"
        elif now is None:
            change = "missing"
        elif old is None:
            change = "new_failure" if now.status in BAD else "added"
        elif old.status == now.status:
            change = "unchanged"
        elif old.status == "passed" and now.status != "passed":
            change = "regression"
        elif old.status == "skipped" and now.status in BAD:
            change = "regression"
        elif old.status in BAD and now.status == "skipped":
            # Not running a known failed case cannot establish recovery.
            change = "regression"
        elif old.status != "passed" and now.status == "passed":
            change = "improved"
        else:
            change = "changed"
        items.append({"engine": key[0], "test_id": key[1], "change": change,
                      "baseline": old.to_dict() if old else None, "current": now.to_dict() if now else None})
    changes = {k: sum(row["change"] == k for row in items) for k in
               ("new_failure", "regression", "missing", "improved", "added", "unchanged", "changed", "not_compared")}
    counts = count_status(current)
    reasons = []
    if counts["failed"] + counts["error"]:
        reasons.append("current_failures")
    if changes["missing"]:
        reasons.append("missing_tests")
    if changes["regression"]:
        reasons.append("regressions")
    if counts["total"] == counts["skipped"]:
        reasons.append("all_current_tests_skipped")
    return {"schema": "gameqa.report.v1", "current_counts": counts,
            "baseline_counts": count_status(baseline) if baseline is not None else None,
            "change_counts": changes, "gate": {"passed": not reasons, "reasons": reasons},
            "tests": items}
