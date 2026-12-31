from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gameqa.core import (
    InputError, TestResult, build_report, duration, index_tests,
    parse_junit, parse_nunit, parse_roblox, parse_xml, read_bounded, read_reports, read_report,
    MAX_BYTES, MAX_FIELD,
)
from gameqa.report import render_html, write_reports

ROOT = Path(__file__).resolve().parents[1]


def nunit(xml: str):
    return index_tests(parse_nunit(parse_xml(xml.encode()), "unity"))


def junit(xml: str, engine="godot"):
    return index_tests(parse_junit(parse_xml(xml.encode()), engine))


def roblox(data):
    return index_tests(parse_roblox(json.dumps(data).encode()))


def rbx(tests):
    return {"schema": "gameqa.roblox.v1", "tests": tests}


def idx(*rows):
    return index_tests(TestResult(*row) for row in rows)


class DurationTests(unittest.TestCase):
    def test_absent(self):
        self.assertIsNone(duration(None))
        self.assertIsNone(duration(""))
    def test_valid(self):
        self.assertEqual(duration("1.25"), 1.25)
        self.assertEqual(duration(0), 0)
    def test_invalid(self):
        for value in (-1, "x", True, "NaN", float("inf"), {}, 10**500):
            with self.subTest(value=str(value)[:30]), self.assertRaises(InputError):
                duration(value)


class XMLTests(unittest.TestCase):
    def test_bad_xml(self):
        with self.assertRaises(InputError):
            parse_xml(b"<a>")
    def test_external_entity_not_read(self):
        with self.assertRaisesRegex(InputError, "DTDs"):
            parse_xml(b'<!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><a>&x;</a>')
    def test_utf16_dtd_not_read(self):
        with self.assertRaises(InputError):
            parse_xml('<!DOCTYPE a><a/>'.encode("utf-16"))
    def test_utf8_bom(self):
        self.assertEqual(parse_xml(b"\xef\xbb\xbf<a/>").tag, "a")
    def test_schema_roots_rejected(self):
        with self.assertRaisesRegex(InputError, "NUnit"):
            nunit("<testsuite/>")
        with self.assertRaisesRegex(InputError, "JUnit"):
            junit("<test-run/>")
    def test_case_count_from_cases_not_declared(self):
        result = nunit('<test-run testcasecount="999"><test-case fullname="x" result="Passed"/></test-run>')
        self.assertEqual(len(result), 1)
    def test_nunit_all_statuses(self):
        for input_status, status in [("Passed", "passed"), ("Failed", "failed"), ("Skipped", "skipped"),
                                     ("Inconclusive", "skipped"), ("Warning", "skipped")]:
            with self.subTest(input_status=input_status):
                x = nunit(f'<test-run><test-case fullname="x" result="{input_status}" duration="1.5"/></test-run>')
                self.assertEqual(x[("unity", "x")].status, status)
                self.assertEqual(x[("unity", "x")].duration_s, 1.5)
    def test_nunit_error_and_failure_message(self):
        r = nunit('<test-run><test-case fullname="x" result="Failed" label="Error"><failure><message>oops</message><stack-trace>private</stack-trace></failure></test-case></test-run>')[("unity", "x")]
        self.assertEqual((r.status, r.message), ("error", "oops"))
    def test_nunit_missing_id(self):
        with self.assertRaises(InputError):
            nunit('<test-run><test-case name="x" result="Passed"/></test-run>')
    def test_nunit_unknown_result(self):
        with self.assertRaises(InputError):
            nunit('<test-run><test-case fullname="x" result="Unknown"/></test-run>')
    def test_nunit_duplicate(self):
        with self.assertRaisesRegex(InputError, "duplicate"):
            nunit('<test-run><test-case fullname="x" result="Passed"/><test-case fullname="x" result="Passed"/></test-run>')
    def test_junit_markers_and_message(self):
        xml = """<testsuite name="s">
          <testcase name="a" classname="c" time=".1"/>
          <testcase name="b" classname="c"><failure message="oops"/></testcase>
          <testcase name="c" classname="c"><error>runtime</error></testcase>
          <testcase name="d" classname="c"><skipped/></testcase>
          </testsuite>"""
        result = junit(xml)
        self.assertEqual([(v.status, v.message) for v in result.values()],
                         [("passed", ""), ("failed", "oops"), ("error", "runtime"), ("skipped", "")])
        self.assertEqual(result[("godot", "c::a")].duration_s, 0.1)
    def test_junit_nested_and_namespace(self):
        result = junit('<testsuites xmlns="urn:test"><testsuite name="outer"><testsuite name="inner"><testcase name="x"/></testsuite></testsuite></testsuites>')
        self.assertIn(("godot", "outer/inner::x"), result)
    def test_junit_no_scope(self):
        with self.assertRaisesRegex(InputError, "neither"):
            junit('<testsuite><testcase name="x"/></testsuite>')
    def test_junit_ambiguous(self):
        with self.assertRaisesRegex(InputError, "ambiguous"):
            junit('<testsuite name="s"><testcase name="x"><error/><failure/></testcase></testsuite>')
    def test_zero_tests_error(self):
        for f, inp in [(nunit, "<test-run/>"), (junit, "<testsuite/>")]:
            with self.subTest(f=f), self.assertRaisesRegex(InputError, "zero"):
                f(inp)
    def test_junit_duplicate(self):
        with self.assertRaisesRegex(InputError, "duplicate"):
            junit('<testsuite name="s"><testcase name="x"/><testcase name="x"/></testsuite>')
    def test_message_limit(self):
        with self.assertRaisesRegex(InputError, "exceeds"):
            nunit('<test-run><test-case fullname="x" result="Failed"><failure><message>' + 'x'*(MAX_FIELD+1) + '</message></failure></test-case></test-run>')


class RobloxTests(unittest.TestCase):
    def test_supported_statuses(self):
        statuses = ["passed", "failed", "error", "skipped"]
        result = roblox(rbx([{"id": s, "status": s, "duration_s": 0.5} for s in statuses]))
        self.assertEqual([r.status for r in result.values()], statuses)
    def test_bad_json(self):
        with self.assertRaises(InputError):
            list(parse_roblox(b"{"))
    def test_schema(self):
        with self.assertRaisesRegex(InputError, "schema"):
            roblox({"schema":"unknown", "tests":[]})
    def test_wrong_root(self):
        with self.assertRaises(InputError):
            roblox([])
    def test_unknown_keys(self):
        with self.assertRaises(InputError):
            roblox({"schema":"gameqa.roblox.v1", "tests":[], "unknown": True})
    def test_wrong_test_shape(self):
        for shape in (4, {}, {"id":"x"}, {"id":"x","status":"passed","extra":1}):
            with self.subTest(shape=shape), self.assertRaises(InputError):
                roblox(rbx([shape]))
    def test_invalid_duration(self):
        for value in (-1, True, "1", {}):
            with self.subTest(value=value), self.assertRaises(InputError):
                roblox(rbx([{"id":"x","status":"passed","duration_s":value}]))
    def test_nan(self):
        with self.assertRaisesRegex(InputError, "non-finite"):
            list(parse_roblox(b'{"schema":"gameqa.roblox.v1","tests":[{"id":"x","status":"passed","duration_s":NaN}]}'))
    def test_duplicate_json_keys(self):
        with self.assertRaisesRegex(InputError, "duplicate JSON"):
            list(parse_roblox(b'{"schema":"gameqa.roblox.v1","schema":"gameqa.roblox.v1","tests":[]}'))
    def test_duplicate_ids(self):
        with self.assertRaisesRegex(InputError, "duplicate test"):
            roblox(rbx([{"id":"x","status":"passed"},{"id":" x ","status":"failed"}]))
    def test_empty_tests(self):
        with self.assertRaisesRegex(InputError, "zero"):
            roblox(rbx([]))
    def test_invalid_status(self):
        for status in ("unknown", [], {}, 4):
            with self.subTest(status=status), self.assertRaises(InputError):
                roblox(rbx([{"id":"x","status":status}]))
    def test_unicode(self):
        result = roblox(rbx([{"id":"ходьба/тест","status":"passed","message":"тест"}]))
        self.assertIn(("roblox","ходьба/тест"),result)
    def test_surrogate(self):
        with self.assertRaises(InputError):
            roblox(rbx([{"id":"x","status":"passed","message":"\ud800"}]))
    def test_non_finite_overflow(self):
        with self.assertRaises(InputError):
            list(parse_roblox(b'{"schema":"gameqa.roblox.v1","tests":[{"id":"x","status":"passed","duration_s":1e500}]}'))
    def test_duration_null(self):
        result = roblox(rbx([{"id":"x","status":"passed","duration_s":None}]))
        self.assertIsNone(result[("roblox","x")].duration_s)


class ComparisonTests(unittest.TestCase):
    def test_demo_expected_counts(self):
        baseline = read_reports([f"{e}={ROOT/'fixtures/baseline'/f}" for e,f in [("unity","unity.xml"),("godot","godot.xml"),("roblox","roblox.json")]])
        current = read_reports([f"{e}={ROOT/'fixtures/current'/f}" for e,f in [("unity","unity.xml"),("godot","godot.xml"),("roblox","roblox.json")]])
        r = build_report(current, baseline)
        self.assertEqual(r['current_counts'], {'total':13,'error':1,'failed':2,'passed':8,'skipped':2})
        self.assertEqual({k:r['change_counts'][k] for k in ('regression','new_failure','missing','improved','added')},
                         {'regression':3,'new_failure':1,'missing':1,'improved':2,'added':1})
        self.assertFalse(r["gate"]["passed"])
    def test_missing_gates(self):
        old = idx(("unity","x","passed"),("unity","y","passed"))
        now = idx(("unity","x","passed"))
        self.assertEqual(build_report(now,old)["gate"]["reasons"], ["missing_tests"])
    def test_skip_regression_gates(self):
        old = idx(("unity","x","passed"),("unity","y","passed"))
        now = idx(("unity","x","skipped"),("unity","y","passed"))
        self.assertEqual(build_report(now,old)["gate"]["reasons"], ["regressions"])
    def test_all_skip_gates(self):
        self.assertEqual(build_report(idx(("unity","x","skipped")),None)["gate"]["reasons"], ["all_current_tests_skipped"])
    def test_all_pass(self):
        r = build_report(idx(("unity","x","passed")),None)
        self.assertTrue(r["gate"]["passed"])
        self.assertIsNone(r["baseline_counts"])
        self.assertEqual(r["change_counts"]["not_compared"], 1)
    def test_skipped_to_fail_is_regression(self):
        old = idx(("unity","x","skipped"))
        now = idx(("unity","x","failed"))
        self.assertEqual(build_report(now,old)["tests"][0]["change"], "regression")
    def test_engine_namespaces(self):
        x=idx(("unity","same","passed"),("godot","same","passed"))
        self.assertEqual(len(x),2)
    def test_baseline_equal(self):
        now = idx(("unity","x","passed"))
        self.assertEqual(build_report(now,now)["change_counts"]["unchanged"],1)
    def test_existing_failed_gate_even_no_regression(self):
        now = idx(("unity","x","failed"))
        self.assertEqual(build_report(now,now)["gate"]["reasons"],["current_failures"])
    def test_changed_error_to_failure(self):
        old = idx(("unity","x","error"))
        now = idx(("unity","x","failed"))
        self.assertEqual(build_report(now,old)["change_counts"]["changed"],1)


class FileAndReportTests(unittest.TestCase):
    def test_input_spec(self):
        with self.assertRaisesRegex(InputError, "ENGINE=FILE"):
            read_reports(["wrong"])
    def test_unknown_engine(self):
        with self.assertRaisesRegex(InputError, "unknown engine"):
            read_report("something", ROOT/"fixtures/baseline/unity.xml")
    def test_duplicate_across_reports(self):
        s=f"unity={ROOT/'fixtures/baseline/unity.xml'}"
        with self.assertRaisesRegex(InputError, "duplicate"):
            read_reports([s,s])
    def test_input_size_limit(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"big"; p.write_bytes(b"x"*(MAX_BYTES+1))
            with self.assertRaisesRegex(InputError, "exceeds"):
                read_bounded(p)
    def test_missing_file(self):
        with self.assertRaisesRegex(InputError, "cannot read"):
            read_bounded(ROOT/"missing-nonexistent")
    def test_empty_file(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"empty"; p.write_bytes(b" \n")
            with self.assertRaisesRegex(InputError, "empty"):
                read_bounded(p)
    def test_report_xss_escape(self):
        payload='<img src=x onerror="alert(1)"><script>alert(1)</script>'
        report=build_report(idx(("unity",payload,"failed",1.0,payload)),None)
        html=render_html(report)
        self.assertNotIn("<script>",html)
        self.assertNotIn("<img src=x",html)
        self.assertIn("&lt;script&gt;",html)
        self.assertIn("Content-Security-Policy",html)
    def test_overwrite_requires_force(self):
        report=build_report(idx(("unity","x","passed")),None)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"sub"
            write_reports(report,p,False)
            old=(p/"report.json").read_bytes()
            with self.assertRaises(OSError):
                write_reports(report,p,False)
            self.assertEqual((p/"report.json").read_bytes(),old)
            write_reports(report,p,True)
            self.assertEqual((p/"report.json").read_bytes(),old)
    def test_symlink_output_rejected(self):
        report=build_report(idx(("unity","x","passed")),None)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d); victim=p/"victim";victim.write_text("keep")
            try:
                (p/"report.json").symlink_to(victim)
            except (OSError, NotImplementedError):
                self.skipTest("symlinks not available")
            with self.assertRaises(OSError):
                write_reports(report,p,True)
            self.assertEqual(victim.read_text(),"keep")


class CLITests(unittest.TestCase):
    def runcli(self,*args):
        return subprocess.run([sys.executable,"-m","gameqa",*args],cwd=ROOT,capture_output=True,text=True)
    def test_version(self):
        r=self.runcli("--version")
        self.assertEqual(r.returncode,0)
        self.assertIn("0.1.1",r.stdout)
    def test_gate_fail(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"out"
            r=self.runcli("--current","unity=fixtures/current/unity.xml","--out",str(p))
            self.assertEqual(r.returncode,1,r.stderr)
            self.assertIn("Gate FAIL",r.stdout)
            self.assertEqual(json.loads((p/"report.json").read_text())["current_counts"]["failed"],2)
            self.assertTrue((p/"report.html").stat().st_size>1000)
    def test_gate_pass(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"out"
            r=self.runcli("--current","roblox=fixtures/baseline/roblox.json","--out",str(p))
            self.assertEqual(r.returncode,0,r.stderr)
            self.assertIn("Gate PASS",r.stdout)
    def test_invalid_input_exit2(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"out"
            r=self.runcli("--current","godot=does-not-exist","--out",str(p))
            self.assertEqual(r.returncode,2,r.stderr)
            self.assertIn("cannot read",r.stderr)
            self.assertFalse(p.exists())
    def test_argument_error_exit2(self):
        r=self.runcli("--out","demo")
        self.assertEqual(r.returncode,2)
    def test_overwrite_error_exit2(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"out"
            args=("--current","roblox=fixtures/baseline/roblox.json","--out",str(p))
            self.assertEqual(self.runcli(*args).returncode,0)
            self.assertEqual(self.runcli(*args).returncode,2)
            self.assertEqual(self.runcli(*args,"--force").returncode,0)




class StrictXMLTests(unittest.TestCase):
    def test_exact_nunit_teardown_fail_open(self):
        xml = '<test-run result="Failed" total="1" passed="1" failed="0"><test-suite result="Failed" label="Error"><failure><message>TearDown exception</message></failure><test-case fullname="Suite.Test" result="Passed"/></test-suite></test-run>'
        with self.assertRaisesRegex(InputError, "suite/run-level failure"):
            nunit(xml)
    def test_exact_junit_declared_missing_failure(self):
        xml = '<testsuite name="Suite" tests="2" failures="1" errors="0"><testcase classname="Suite" name="only-present-pass"/></testsuite>'
        with self.assertRaisesRegex(InputError, "aggregate tests"):
            junit(xml)
    def test_exact_nunit_passed_with_failure(self):
        xml = '<test-run result="Passed"><test-case fullname="Suite.Test" result="Passed"><failure><message>failed in tear down</message></failure></test-case></test-run>'
        with self.assertRaisesRegex(InputError, "contradictory"):
            nunit(xml)
    def test_exact_junit_unknown_wrapper(self):
        xml = '<testsuites><testsuite name="Suite"><testcase name="ok"/><wrapper><testcase name="bad"><failure/></testcase></wrapper></testsuite></testsuites>'
        with self.assertRaisesRegex(InputError, "unsupported JUnit child"):
            junit(xml)
    def test_nunit_root_failed_only_pass(self):
        with self.assertRaisesRegex(InputError, "failed NUnit aggregate"):
            nunit('<test-run result="Failed"><test-case fullname="x" result="Passed"/></test-run>')
    def test_nunit_passed_aggregate_contains_failure(self):
        with self.assertRaisesRegex(InputError, "contains failed"):
            nunit('<test-run result="Passed"><test-case fullname="x" result="Failed"/></test-run>')
    def test_nunit_suite_declared_failed_mismatch(self):
        with self.assertRaisesRegex(InputError, "aggregate failed"):
            nunit('<test-run><test-suite total="1" failed="1"><test-case fullname="x" result="Passed"/></test-suite></test-run>')
    def test_nunit_suite_discovered_smaller(self):
        with self.assertRaisesRegex(InputError, "testcasecount"):
            nunit('<test-run testcasecount="0"><test-case fullname="x" result="Passed"/></test-run>')
    def test_nunit_valid_child_aggregate_failure(self):
        xml = '<test-run result="Failed" total="1" failed="1" passed="0"><test-suite result="Failed" site="Child" total="1" failed="1"><failure><message>One or more child tests had errors</message></failure><test-case fullname="x" result="Failed" label="Error"><failure><message>runtime</message></failure></test-case></test-suite></test-run>'
        x=nunit(xml)
        self.assertEqual(len(x),1)
        self.assertEqual(x[("unity","x")].status,"error")
        self.assertFalse(build_report(x,None)["gate"]["passed"])
    def test_nunit_own_teardown_with_child_failure_blocked(self):
        xml = '<test-suite result="Failed" site="TearDown"><failure><message>teardown</message></failure><test-case fullname="x" result="Failed"/></test-suite>'
        with self.assertRaisesRegex(InputError, "independent"):
            nunit(xml)
    def test_nunit_valid_skipped_suite_and_passed_sibling(self):
        xml = '<test-run result="Passed" testcasecount="3" total="2" passed="1" skipped="1" failed="0" inconclusive="0"><test-suite result="Skipped" total="1" skipped="1"><reason><message>ignored fixture</message></reason><test-case fullname="ignored.x" result="Skipped" label="Ignored"><reason><message>ignored</message></reason></test-case></test-suite><test-suite result="Passed" total="1" passed="1"><test-case fullname="ok.x" result="Passed"/></test-suite></test-run>'
        result=nunit(xml)
        self.assertEqual(set(t.status for t in result.values()),{"passed","skipped"})
        self.assertTrue(build_report(result,None)["gate"]["passed"])
    def test_nunit_all_skipped_valid_format_fails_gate(self):
        x=nunit('<test-suite result="Skipped" total="1" skipped="1"><reason><message>not run</message></reason><test-case fullname="x" result="Skipped" label="Explicit"/></test-suite>')
        self.assertEqual(list(x.values())[0].status,"skipped")
        self.assertEqual(build_report(x,None)["gate"]["reasons"],["all_current_tests_skipped"])
    def test_nunit_standard_metadata(self):
        xml='<test-run total="1" passed="1" result="Passed"><command-line>runner</command-line><filter><test>selected</test></filter><test-suite result="Passed"><properties><property name="foo" value="bar"/></properties><test-case fullname="x" result="Passed"><output>log</output><assertions><assertion result="Passed"><message>ok</message></assertion></assertions></test-case></test-suite></test-run>'
        self.assertEqual(len(nunit(xml)),1)
    def test_nunit_hidden_failure_in_metadata(self):
        with self.assertRaisesRegex(InputError, "unaccounted"):
            nunit('<test-run><test-case fullname="x" result="Passed"><output><failure/></output></test-case></test-run>')
    def test_nunit_bad_assertion_on_pass(self):
        with self.assertRaisesRegex(InputError, "failed assertion"):
            nunit('<test-run><test-case fullname="x" result="Passed"><assertions><assertion result="Failed"/></assertions></test-case></test-run>')
    def test_nunit_bad_error_label_on_pass(self):
        with self.assertRaisesRegex(InputError, "error label"):
            nunit('<test-run><test-case fullname="x" result="Passed" label="Error"/></test-run>')
    def test_nunit_unknown_wrapper(self):
        with self.assertRaisesRegex(InputError, "unsupported NUnit child"):
            nunit('<test-run><wrapper><test-case fullname="x" result="Passed"/></wrapper></test-run>')
    def test_junit_declared_failure_mismatch_with_correct_total(self):
        with self.assertRaisesRegex(InputError, "aggregate failures"):
            junit('<testsuite name="s" tests="1" failures="1"><testcase name="x"/></testsuite>')
    def test_junit_nested_aggregate_count_checked(self):
        with self.assertRaisesRegex(InputError, "aggregate errors"):
            junit('<testsuites tests="1" errors="0"><testsuite name="s" tests="1" errors="1"><testcase name="x"><error/></testcase></testsuite></testsuites>')
    def test_junit_suite_error_blocked(self):
        with self.assertRaisesRegex(InputError, "suite-level"):
            junit('<testsuite name="s"><testcase name="x"/><error message="setup"/></testsuite>')
    def test_junit_unknown_case_child_blocked(self):
        with self.assertRaisesRegex(InputError, "unsupported JUnit child"):
            junit('<testsuite name="s"><testcase name="x"><wrapper><failure/></wrapper></testcase></testsuite>')
    def test_junit_hidden_case_in_known_metadata(self):
        with self.assertRaisesRegex(InputError, "unaccounted"):
            junit('<testsuite name="s"><testcase name="x"/><system-out><testcase name="bad"><failure/></testcase></system-out></testsuite>')
    def test_junit_result_attr_without_marker_blocked(self):
        with self.assertRaisesRegex(InputError, "conflicts"):
            junit('<testsuite name="s"><testcase name="x" status="notrun"/></testsuite>')
    def test_junit_known_failed_attr_empty_blocked(self):
        with self.assertRaisesRegex(InputError, "conflicts"):
            junit('<testsuite name="s"><testcase name="x" result="failed"/></testsuite>')
    def test_junit_valid_skipped_suite_and_passed_sibling(self):
        xml='<testsuites tests="2" failures="0" errors="0" skipped="1" disabled="0"><testsuite name="ignored" tests="1" failures="0" errors="0" skipped="1" disabled="0"><testcase name="skip" status="notrun"><skipped message="disabled"/></testcase></testsuite><testsuite name="active" tests="1" failures="0" errors="0" skipped="0"><properties><property name="key" value="value"/></properties><testcase name="ok" status="run" result="completed"><system-out>ok</system-out></testcase></testsuite></testsuites>'
        x=junit(xml)
        self.assertEqual(len(x),2)
        self.assertEqual(x[("godot","ignored::skip")].status,"skipped")
        self.assertTrue(build_report(x,None)["gate"]["passed"])
    def test_junit_disabled_cases_cannot_be_omitted(self):
        with self.assertRaisesRegex(InputError, "disabled cases"):
            junit('<testsuite name="s" tests="1" disabled="1"><testcase name="x"/></testsuite>')
    def test_junit_hidden_metadata_marker(self):
        with self.assertRaisesRegex(InputError, "unaccounted"):
            junit('<testsuite name="s"><testcase name="x"><system-out><error/></system-out></testcase></testsuite>')
    def test_junit_aggregate_bad_result_without_cases(self):
        with self.assertRaisesRegex(InputError, "no explicit failing"):
            junit('<testsuite name="s" result="failed"><testcase name="x"/></testsuite>')
    def test_invalid_aggregate_count(self):
        for count in ("-1","NaN","", "99999999999999"):
            with self.subTest(count=count), self.assertRaisesRegex(InputError,"invalid aggregate"):
                junit(f'<testsuite name="s" tests="{count}"><testcase name="x"/></testsuite>')
    def test_depth_limit(self):
        xml=("<testsuite>"*129 + "<testcase name='x' classname='s'/>" + "</testsuite>"*129)
        with self.assertRaisesRegex(InputError, "nesting exceeds"):
            junit(xml)
    def test_full_depth_valid(self):
        xml=("<testsuite>"*127 + "<testcase name='x' classname='s'/>" + "</testsuite>"*127)
        self.assertEqual(len(junit(xml)),1)
    def test_prior_failed_now_skipped_is_regression(self):
        old=idx(("unity","known-bad","failed"),("unity","ok","passed"))
        now=idx(("unity","known-bad","skipped"),("unity","ok","passed"))
        report=build_report(now,old)
        self.assertEqual(report["change_counts"]["regression"],1)
        self.assertEqual(report["gate"]["reasons"],["regressions"])


class StrictXMLCLI(unittest.TestCase):
    def test_exact_four_repros_exit2_no_report(self):
        repros=[
            ("unity",'<test-run result="Failed" total="1" passed="1" failed="0"><test-suite result="Failed" label="Error"><failure><message>TearDown exception</message></failure><test-case fullname="Suite.Test" result="Passed"/></test-suite></test-run>'),
            ("junit",'<testsuite name="Suite" tests="2" failures="1" errors="0"><testcase classname="Suite" name="only-present-pass"/></testsuite>'),
            ("unity",'<test-run result="Passed"><test-case fullname="Suite.Test" result="Passed"><failure><message>failed in tear down</message></failure></test-case></test-run>'),
            ("junit",'<testsuites><testsuite name="Suite"><testcase name="ok"/><wrapper><testcase name="bad"><failure/></testcase></wrapper></testsuite></testsuites>'),
        ]
        for name, xml in repros:
            with self.subTest(engine=name, xml=xml[:80]), tempfile.TemporaryDirectory() as d:
                p=Path(d);inp=p/"repro.xml";out=p/"out";inp.write_text(xml)
                r=subprocess.run([sys.executable,"-m","gameqa","--current",f"{name}={inp}","--out",str(out)],cwd=ROOT,capture_output=True,text=True)
                self.assertEqual(r.returncode,2,(r.stdout,r.stderr))
                self.assertNotIn("Gate PASS",r.stdout)
                self.assertIn("gameqa:",r.stderr)
                self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
