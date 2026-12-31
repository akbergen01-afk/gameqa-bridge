# GameQA Bridge — 0.1.1

An offline CLI utility to consolidate cross-engine game test reports. It normalizes named cases, compares a candidate build with a previous build, and produces a human-readable HTML report plus machine-readable JSON. No network services, accounts, telemetry, external JavaScript or runtime dependencies. **It does not run games or tests.**

Status: early open-source version validated locally on synthetic reports. Native game-engine integration and external adoption are not yet validated. Released under MIT; see LICENSE.

## Quick start

Requires Python 3.10+ (tested on Python 3.12.16; other versions/OS not yet tested). Unzip and use the source directory containing `gameqa/`; no installation required.

```bash
python -m gameqa --version
python -m unittest discover -s tests -v
python -m gameqa --current unity=fixtures/current/unity.xml --out run-single
```

Run the cross-engine synthetic demo in Bash or PowerShell, one line:

```bash
python -m gameqa --current unity=fixtures/current/unity.xml --current godot=fixtures/current/godot.xml --current roblox=fixtures/current/roblox.json --baseline unity=fixtures/baseline/unity.xml --baseline godot=fixtures/baseline/godot.xml --baseline roblox=fixtures/baseline/roblox.json --out run-demo
```

The demo intentionally fails with exit 1: 13 current tests, 8 pass, 2 fail, 1 error, 2 skipped; 3 regressions, 1 new failure, 1 missing, 2 improved. Open `run-demo/report.html`; use `run-demo/report.json` in CI. A pre-generated copy is in `demo/`.

Optional local package install with existing build tools: `python -m pip install --no-build-isolation --no-deps .`. Direct `python -m gameqa` is the verified entry point. Repeated inputs support multiple reports per engine; duplicate test identities are rejected, not overwritten. Output files are atomically replaced individually, and only when `--force` is explicit if files exist. Pick a distinct output directory per run.

## Input contract

| Flag | Report file | Stable identity | Status |
| --- | --- | --- | --- |
| unity | NUnit 3-style UTF-8 XML, root test-run/test-suite; test-case fullname and result required | fullname | Passed, Failed, Skipped, Inconclusive, Warning. Failed label Error/Invalid/Cancelled maps to error; warning/inconclusive map to skipped. |
| godot / junit | Generic JUnit UTF-8 XML, root testsuite/testsuites. Use godot for a runner configured to export this structure. | classname::name or nested suite path::name | failure/error/skipped child, otherwise passed |
| roblox | Adapter JSON, **not a native Roblox export** | id | passed / failed / error / skipped |

Duration is optional, finite and nonnegative; seconds. Ids are unique per engine and trimmed; parameterized tests need distinct stable names. JUnit schema varies among runners; confirm your actual exporter before relying on the gate. Unknown result tokens, malformed or empty reports and ambiguous/duplicate test cases fail closed. XML has no executable imports; DTD/entity declarations, invalid UTF-8 and malformed XML are rejected. Input limit 10 MiB per file, 50,000 combined test cases per side, text fields ≤32,768 characters, XML nesting ≤128 levels.

Roblox adapter example: your existing runner serializes its own measured results; this utility does not execute Luau or read model files. The export mechanism remains the harness integrator's responsibility.

```json
{"schema":"gameqa.roblox.v1","tests":[
  {"id":"checkpoint/respawn","status":"passed","duration_s":0.21},
  {"id":"race/two_clients","status":"skipped","message":"Not run on this build"}
]}
```

Required fields: id, status. Optional: number/null duration_s, string/null message. Unknown properties, duplicate JSON keys, invalid duration and repeated test ids are rejected. Contract: schema/roblox.v1.schema.json (runtime validation is built-in Python, not a dependency).

### Strict XML evidence and aggregate counters (0.1.1)

GameQA is a **leaf-test comparator**, not a full model of every engine event. It blocks a quality gate when it cannot account for XML outcome evidence, rather than reporting a false pass:

- NUnit: import explicit test-case results within test-run/test-suite. Direct result children and recognized metadata only (command-line, filter, environment, settings, properties, output, assertions, attachments; failure/reason markers as appropriate). Any nested result evidence inside metadata or unknown child is rejected. Aggregate total and present passed/failed/skipped/inconclusive/warnings counts must match explicit descendant raw cases; testcasecount is discovery count and can be greater due to filtering, not smaller. A Failed suite/run is accepted as child-derived only when explicit failed leaves account for it; an explicit suite failure marker requires site=Child. Valid OneTimeSetUp/TearDown or other independent suite/run failure is intentionally **unsupported by the leaf-only model and blocks with exit 2**, even if child tests passed; it is never ignored. A passed leaf with a failure marker or failed assertion is contradictory. Standard skipped/ignored suites with explicit skipped leaves are supported.
- JUnit subset: testsuites contains testsuite/testsuites; testsuite contains nested suites or testcase; testcase outcome is a direct failure/error/skipped marker or no marker for pass. Only known properties/system-out/system-err metadata is accepted, and it cannot contain nested outcome tags. Suite-level outcome markers and unknown wrappers are rejected. Present tests/failures/errors/skipped counters must match explicit descendant testcase markers; disabled <= explicit skipped (disabled may be a subset). At present, status/result attributes are accepted only for known outcomes matching markers, or neutral run/completed. Exporters encoding notrun/suppressed without a skipped marker are not supported and block with exit 2.
- The tool does not infer, synthesize, or erase missing results. A contradictory or unsupported input produces exit 2, no new report. Use a compatible exporter and preserve native test-run exit codes, or verify the unsupported engine-level failure separately before using this gate. Aggregate metadata is optional; absent metadata cannot prove report completeness.

Reference for NUnit count/filter semantics and failure sites: https://docs.nunit.org/articles/nunit/technical-notes/usage/Test-Result-XML-Format.html

## Baseline comparison

Tuple (engine, test_id) retains identity across releases:

- regression: passed → nonpass, skipped → failure/error, or previous failure/error → skipped (skipping is not recovery).
- new_failure: failure/error absent from baseline.
- missing: previously known test absent from current version.
- improved: previous nonpass → passed.
- added: newly discovered nonfailing case.
- unchanged: same status; changed duration/message retained in JSON.
- changed: other status change.
- not_compared: no baseline supplied.

Exit **0**: no current failure/error, no missing cases/regressions; at least one non-skipped test. Exit **1**: reports produced, quality gate fails. Existing failures also fail even when unchanged. All skipped fails. Exit **2**: invalid arguments/input/output, gate cannot be trusted. In CI treat both 1 and 2 as unsuccessful; retain report artifacts even on exit 1.

The standalone HTML escapes imported text and uses no script or external assets. Imported messages might contain sensitive paths or credentials; review before sharing. JSON schema is versioned gameqa.report.v1. No report field is interpreted as code.

## Limitations and next real validation

- This consolidates **existing test results**; it does not launch engines or perform human gameplay, FPS, networking, visual, mobile or audio tests.
- NUnit 2 not supported. Generic JUnit subset not all vendor extensions. Roblox native logs are not parsed.
- Exact IDs/status compare only; renamed tests appear missing/new. Duration is retained but no timing threshold. Duplicates/retries must be resolved by runner. Unsupported independent suite/run failures deliberately cause exit 2.
- Warning/inconclusive map to skipped. Review skipped tests rather than treating them as pass.
- Demo is synthetic. Next contribution: sanitize real test output from one runner of each engine, compare counts and identities against engine reports, test Windows/macOS, then improve interoperability based on genuine feedback.
- Candidate report checked structurally (HTML parser, escaping, zero script/external references). Pixel-level browser visualization and screen-reader evaluation not performed.

Contribution guidelines: CONTRIBUTING.md. License: MIT (LICENSE). No project adoption or eligibility for any grant is asserted.
